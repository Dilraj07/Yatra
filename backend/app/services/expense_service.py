from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any

from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.repositories import expense_repo, trip_repo
from app.schemas.expense import ExpenseCreate


def compute_settlements(balances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    debtors = []
    creditors = []
    for b in balances:
        amt = Decimal(str(b["net_balance_inr"])).quantize(Decimal("0.01"))
        if amt < 0:
            debtors.append({"user_id": b["user_id"], "full_name": b["full_name"], "amount": -amt})
        elif amt > 0:
            creditors.append({"user_id": b["user_id"], "full_name": b["full_name"], "amount": amt})

    debtors.sort(key=lambda x: x["amount"], reverse=True)
    creditors.sort(key=lambda x: x["amount"], reverse=True)

    transfers = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        d = debtors[i]
        c = creditors[j]
        transfer = min(d["amount"], c["amount"])
        if transfer > Decimal("0.00"):
            transfers.append(
                {
                    "from_user_id": d["user_id"],
                    "from_name": d["full_name"],
                    "to_user_id": c["user_id"],
                    "to_name": c["full_name"],
                    "amount_inr": float(transfer),
                }
            )
        d["amount"] -= transfer
        c["amount"] -= transfer
        if d["amount"] == Decimal("0.00"):
            i += 1
        if c["amount"] == Decimal("0.00"):
            j += 1
    return transfers


def get_trip_finances(trip_id: int) -> dict[str, Any]:
    expenses, balances = expense_repo.list_trip_expenses_and_balances(trip_id)
    return {
        "expenses": expenses,
        "balances": balances,
        "settlements": compute_settlements(balances),
    }


CENT = Decimal("0.01")


def _split_weighted(total: Decimal, weights: dict[int, Decimal]) -> dict[int, Decimal]:
    """Split by weight; leftover paise go to the first person so the parts always add up."""
    weight_sum = sum(weights.values())
    if weight_sum <= 0:
        raise DomainError("The split must give at least one person a share.")
    shares = {uid: (total * w / weight_sum).quantize(CENT, rounding=ROUND_DOWN) for uid, w in weights.items()}
    first = next(uid for uid, w in weights.items() if w > 0)
    shares[first] += total - sum(shares.values())
    return shares


def compute_shares(payload: ExpenseCreate, total: Decimal, member_ids: list[int]) -> dict[int, Decimal]:
    if payload.rule == "EQUAL":
        return _split_weighted(total, {uid: Decimal(1) for uid in member_ids})
    given = {int(uid): Decimal(str(v)) for uid, v in (payload.exact_shares or {}).items()}
    if not given:
        raise DomainError("Enter each person's share for this kind of split.")
    if set(given) - set(member_ids):
        raise DomainError("Everyone in the split must be a member of the trip.")
    if any(v < 0 for v in given.values()):
        raise DomainError("Shares cannot be negative.")
    if payload.rule == "EXACT":
        shares = {uid: v.quantize(CENT, rounding=ROUND_HALF_UP) for uid, v in given.items()}
        if sum(shares.values()) != total:
            raise DomainError(f"The shares add up to INR {sum(shares.values()):,.2f}, not INR {total:,.2f}.")
        return shares
    if payload.rule == "PERCENTAGE" and sum(given.values()) != 100:
        raise DomainError(f"The percentages add up to {sum(given.values())}, not 100.")
    return _split_weighted(total, given)


def _prepare_expense(payload: ExpenseCreate) -> dict[str, Any]:
    member_ids = expense_repo.list_trip_member_ids(payload.trip_id)
    if not member_ids:
        raise DomainError("Trip has no members")
    if payload.payer_id not in member_ids:
        raise DomainError("Payer must be a verified member of the trip")

    total_inr = (Decimal(str(payload.amount)) * Decimal(str(payload.fx_to_inr))).quantize(CENT, rounding=ROUND_HALF_UP)
    entries: dict[int, Decimal] = {uid: Decimal("0.00") for uid in member_ids}
    entries[payload.payer_id] += total_inr
    for uid, share in compute_shares(payload, total_inr, member_ids).items():
        entries[uid] -= share

    if payload.test_unbalanced_ledger:
        entries[payload.payer_id] += Decimal("1.00")
    return {
        "payer_id": payload.payer_id,
        "leg_id": payload.leg_id,
        "description": payload.description.strip(),
        "amount": payload.amount,
        "currency": payload.currency.upper(),
        "fx_to_inr": payload.fx_to_inr,
        "rule": payload.rule,
        "ledger_map": entries,
    }


def record_expense(payload: ExpenseCreate) -> dict[str, Any]:
    return expense_repo.create_expense_with_ledger(trip_id=payload.trip_id, **_prepare_expense(payload))


def _require_editable(expense_id: int, actor_user_id: int) -> dict[str, Any]:
    expense = expense_repo.get_expense(expense_id)
    if not expense or not trip_repo.is_trip_member(expense["trip_id"], actor_user_id):
        raise NotFoundError("Expense not found in your trips.")
    if any(expense["description"].startswith(f"{label} (") for label in _PAYMENT_LABELS.values()):
        raise ConflictError("This entry comes from a payment. Refund the payment instead.")
    trip = trip_repo.get_trip(expense["trip_id"]) or {}
    if actor_user_id not in (int(expense["payer_id"]), int(trip.get("organizer_id") or 0)):
        raise DomainError("Only the person who paid, or the organizer, can change this expense.", status_code=403)
    return expense


def update_expense(expense_id: int, payload: ExpenseCreate, actor_user_id: int) -> dict[str, Any]:
    expense = _require_editable(expense_id, actor_user_id)
    if int(payload.trip_id) != int(expense["trip_id"]):
        raise DomainError("An expense cannot move to another trip.")
    return expense_repo.replace_expense(expense_id, trip_id=payload.trip_id, **_prepare_expense(payload))


def delete_expense(expense_id: int, actor_user_id: int) -> None:
    _require_editable(expense_id, actor_user_id)
    expense_repo.delete_expense(expense_id)


_PAYMENT_LABELS = {
    "ITINERARY_BOOKING": "Group booking payment",
    "PER_MEMBER_SHARE": "Own share payment",
    "EXPENSE_SETTLEMENT": "Settlement payment",
}


def _payment_description(payment: dict[str, Any], purpose: str) -> str:
    reference = payment.get("razorpay_payment_id") or payment["razorpay_order_id"]
    return f"{_PAYMENT_LABELS[purpose]} ({reference})"


def record_payment_expense(
    payment: dict[str, Any], purpose: str, due_by_member: dict[int, Decimal] | None = None
) -> dict[str, Any]:
    """Paying your own share leaves nobody owing. Paying for the group charges each member what they still owed."""
    payer_id = int(payment["user_id"])
    amount = float(payment["amount_inr"])
    shares: dict[int, float] | None = None
    if purpose == "PER_MEMBER_SHARE":
        shares = {payer_id: amount}
    elif due_by_member and sum(due_by_member.values()) == Decimal(str(payment["amount_inr"])):
        shares = {uid: float(v) for uid, v in due_by_member.items()}
    return record_expense(
        ExpenseCreate(
            trip_id=int(payment["trip_id"]),
            payer_id=payer_id,
            description=_payment_description(payment, purpose),
            amount=amount,
            rule="EXACT" if shares else "EQUAL",
            exact_shares=shares,
        )
    )


def remove_payment_expense(payment: dict[str, Any]) -> None:
    """Refunded money must not stay in the ledger."""
    expense_repo.delete_expenses_by_description(
        int(payment["trip_id"]), [_payment_description(payment, p) for p in _PAYMENT_LABELS]
    )
