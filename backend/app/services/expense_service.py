from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.core.exceptions import DomainError
from app.repositories import expense_repo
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


def record_expense(payload: ExpenseCreate) -> dict[str, Any]:
    member_ids = expense_repo.list_trip_member_ids(payload.trip_id)
    if not member_ids:
        raise DomainError("Trip has no members")
    if payload.payer_id not in member_ids:
        raise DomainError("Payer must be a verified member of the trip")

    total_inr = (Decimal(str(payload.amount)) * Decimal(str(payload.fx_to_inr))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    entries: dict[int, Decimal] = {uid: Decimal("0.00") for uid in member_ids}
    entries[payload.payer_id] += total_inr

    if payload.rule in ("EXACT", "SHARES", "PERCENTAGE"):
        if not payload.exact_shares:
            raise DomainError(f"exact_shares is required for the '{payload.rule}' split rule.")
        member_set = set(member_ids)
        parsed_shares: list[tuple[int, Decimal]] = []
        for raw_uid, raw_val in payload.exact_shares.items():
            uid = int(raw_uid)
            if uid not in member_set:
                raise DomainError(f"User {uid} is not a member of trip {payload.trip_id}.")
            val = Decimal(str(raw_val))
            if val < 0:
                raise DomainError("Split shares cannot be negative.")
            parsed_shares.append((uid, val))

        if payload.rule == "EXACT":
            for uid, share in parsed_shares:
                entries[uid] -= share.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            weight_sum = sum((v for _, v in parsed_shares), Decimal("0"))
            if weight_sum <= 0:
                raise DomainError(f"Total weight for '{payload.rule}' split must be positive.")
            if payload.rule == "PERCENTAGE" and abs(weight_sum - Decimal("100")) > Decimal("0.05"):
                raise DomainError("PERCENTAGE shares must sum to 100.")
            allocated = Decimal("0.00")
            for idx, (uid, weight) in enumerate(parsed_shares):
                if idx == len(parsed_shares) - 1:
                    share = total_inr - allocated
                else:
                    share = (total_inr * (weight / weight_sum)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    allocated += share
                entries[uid] -= share
    else:
        n = len(member_ids)
        base_share = (total_inr / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        remainder = total_inr - (base_share * n)
        for idx, uid in enumerate(member_ids):
            share = base_share + (remainder if idx == 0 else Decimal("0.00"))
            entries[uid] -= share

    if payload.test_unbalanced_ledger:
        entries[payload.payer_id] += Decimal("1.00")

    return expense_repo.create_expense_with_ledger(
        trip_id=payload.trip_id,
        payer_id=payload.payer_id,
        leg_id=payload.leg_id,
        description=payload.description.strip(),
        amount=payload.amount,
        currency=payload.currency.upper(),
        fx_to_inr=payload.fx_to_inr,
        rule=payload.rule,
        ledger_map=entries,
    )
