import uuid
from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.db import get_pg_conn
from app.core.exceptions import ConflictError, DomainError
from app.core.security import create_access_token
from app.main import app
from app.repositories import chat_repo, expense_repo, inventory_repo, trip_repo
from app.schemas.expense import ExpenseCreate
from app.schemas.trip import ConstraintAdd, MemberAdd
from app.services import ai_planner, expense_service, payment_service, trip_service


def _pg_ready() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=1):
            return True
    except Exception:
        return False


def test_parse_prompt_budget_ignores_calendar_year():
    assert ai_planner.parse_prompt_budget("Plan trip to Jaipur in December 2026") is None
    assert ai_planner.parse_prompt_budget("Goa 2027 holiday by train") is None
    assert ai_planner.parse_prompt_budget("Trip to Jaipur in 2026 budget 18000") == 18000.0
    assert ai_planner.parse_prompt_budget("Trip to Hampi under 15k") == 15000.0


def test_expense_service_supports_shares_and_percentage_and_validates_members(monkeypatch):
    captured = {}
    monkeypatch.setattr(expense_repo, "list_trip_member_ids", lambda _tid: [1, 2, 3])

    def fake_create(**kwargs):
        captured.update(kwargs)
        return {"expense_id": 99, **kwargs}

    monkeypatch.setattr(expense_repo, "create_expense_with_ledger", fake_create)

    # SHARES: 1:2:1 across 400 INR -> 100, 200, 100 (payer=1 gets +400 - 100 = +300)
    expense_service.record_expense(
        ExpenseCreate(
            trip_id=1,
            payer_id=1,
            description="Dinner shares",
            amount=400,
            rule="SHARES",
            exact_shares={1: 1, 2: 2, 3: 1},
        )
    )
    assert captured["ledger_map"] == {
        1: Decimal("300.00"),
        2: Decimal("-200.00"),
        3: Decimal("-100.00"),
    }
    assert sum(captured["ledger_map"].values()) == Decimal("0.00")

    # PERCENTAGE: 50 / 30 / 20 across 1000 INR
    expense_service.record_expense(
        ExpenseCreate(
            trip_id=1,
            payer_id=2,
            description="Cab percentage",
            amount=1000,
            rule="PERCENTAGE",
            exact_shares={1: 50, 2: 30, 3: 20},
        )
    )
    assert captured["ledger_map"] == {
        1: Decimal("-500.00"),
        2: Decimal("700.00"),
        3: Decimal("-200.00"),
    }

    # Reject non-member user_id in exact_shares
    with pytest.raises(DomainError, match="must be a member"):
        expense_service.record_expense(
            ExpenseCreate(
                trip_id=1,
                payer_id=1,
                description="Invalid member",
                amount=100,
                rule="EXACT",
                exact_shares={999: 100},
            )
        )

    # Reject percentage not summing to 100
    with pytest.raises(DomainError, match="not 100"):
        expense_service.record_expense(
            ExpenseCreate(
                trip_id=1,
                payer_id=1,
                description="Bad pct",
                amount=100,
                rule="PERCENTAGE",
                exact_shares={1: 50, 2: 10},
            )
        )


def test_payment_summary_excludes_settlements_from_booking_outstanding(monkeypatch):
    from app.repositories import itinerary_repo, payment_repo

    monkeypatch.setattr(
        trip_repo,
        "get_trip_detail",
        lambda _tid: {
            "trip": {"trip_id": 1, "organizer_id": 1},
            "members": [
                {"user_id": 1, "full_name": "Dilraj"},
                {"user_id": 2, "full_name": "Arya"},
            ],
        },
    )
    monkeypatch.setattr(
        itinerary_repo,
        "list_trip_itineraries",
        lambda _tid: [{"itinerary_id": 1, "status": "APPROVED", "legs": [{"est_cost_inr": 10000.0}]}],
    )
    monkeypatch.setattr(
        payment_repo,
        "list_trip_payments",
        lambda _tid: [
            {"payment_id": 1, "user_id": 2, "amount_inr": 2500.0, "status": "CAPTURED", "purpose": "EXPENSE_SETTLEMENT", "itinerary_id": None},
            {"payment_id": 2, "user_id": 1, "amount_inr": 5000.0, "status": "CAPTURED", "purpose": "PER_MEMBER_SHARE", "itinerary_id": 1},
        ],
    )
    summary = payment_service.get_trip_payment_summary(1)
    assert summary["total_captured_inr"] == 7500.0
    assert summary["outstanding_inr"] == 5000.0
    breakdown = {m["user_id"]: m["paid_inr"] for m in summary["member_breakdown"]}
    assert breakdown == {1: 5000.0, 2: 0.0}


def test_webhook_marks_authorized_payment_failed(monkeypatch):
    from app.repositories import payment_repo

    marked = []
    monkeypatch.setattr(payment_service, "verify_razorpay_webhook_signature", lambda *_a: True)
    monkeypatch.setattr(
        payment_repo,
        "get_payment_by_order_id",
        lambda _oid: {"payment_id": 42, "status": "AUTHORIZED"},
    )
    monkeypatch.setattr(
        payment_repo,
        "mark_payment_failed",
        lambda pid, reason: marked.append((pid, reason)),
    )

    res = payment_service.handle_razorpay_webhook(
        b"{}",
        "sig",
        {
            "event": "payment.failed",
            "payload": {"payment": {"entity": {"order_id": "order_1", "error_description": "Bank declined"}}},
        },
    )
    assert res["status"] == "marked_failed"
    assert marked == [(42, "Bank declined")]


def test_trip_authorization_guards(monkeypatch):
    monkeypatch.setattr(trip_repo, "is_trip_member", lambda _tid, _uid: True)
    monkeypatch.setattr(
        trip_repo,
        "get_trip_detail",
        lambda _tid: {
            "trip": {"trip_id": 1, "organizer_id": 1},
            "members": [{"user_id": 1, "role": "ORGANIZER"}, {"user_id": 2, "role": "MEMBER"}],
        },
    )

    # Non-organizer cannot add another ORGANIZER
    with pytest.raises(DomainError, match="organizer"):
        trip_service.add_member(
            1,
            MemberAdd(user_id=3, role="ORGANIZER", budget_ceiling=10000, joining_city="Delhi"),
            actor_user_id=2,
        )

    # Non-organizer cannot set constraints on behalf of another user
    with pytest.raises(DomainError, match="your own"):
        trip_service.add_constraint(
            1,
            ConstraintAdd(user_id=1, kind="DIET", value={"pref": "vegan"}, is_hard=True),
            actor_user_id=2,
        )


def test_audit_and_auth_users_require_authentication(monkeypatch):
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    client = TestClient(app)
    assert client.get("/api/audit/postgres-log").status_code == 401
    assert client.get("/api/audit/nosql-documents").status_code == 401
    assert client.get("/api/audit/system-status").status_code == 401
    assert client.get("/api/auth/users").status_code == 401


@pytest.mark.skipif(not _pg_ready(), reason="PostgreSQL is offline")
def test_db_regressions_grouped_overview_invite_accept_and_invariants():
    from app.core.security import hash_password
    from app.repositories import user_repo

    suffix = uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        u1 = user_repo.create_user(f"reg_org_{suffix}@yatra.local", "Org Reg", "Bengaluru", hash_password("pass123"))
        u2 = user_repo.create_user(f"reg_mem_{suffix}@yatra.local", "Mem Reg", "Jaipur", hash_password("pass123"))
        h1 = {"Authorization": f"Bearer {create_access_token(u1['user_id'], u1['email'], u1['full_name'])}"}
        h2 = {"Authorization": f"Bearer {create_access_token(u2['user_id'], u2['email'], u2['full_name'])}"}

        trip = client.post(
            "/api/trips",
            headers=h1,
            json={
                "title": f"Regression Trip {suffix}",
                "start_date": str(date.today() + timedelta(days=30)),
                "end_date": str(date.today() + timedelta(days=33)),
                "quorum_pct": 80,
                "organizer_budget_ceiling": 20000,
                "organizer_joining_city": "Bengaluru",
            },
        ).json()
        trip_id = int(trip["trip_id"])

        # Add u2 via trip group chat invitation accept -> must not fail NOT NULL on trip_member
        conv = chat_repo.get_trip_conversation(trip_id)
        inv = client.post(
            f"/api/chat/conversations/{conv['conversation_id']}/invitations",
            headers=h1,
            json={"invited_user_id": u2["user_id"], "role": "MEMBER"},
        ).json()["invitation"]
        acc = client.post(
            f"/api/chat/invitations/{inv['invitation_id']}/respond",
            headers=h2,
            json={"action": "ACCEPT"},
        )
        assert acc.status_code == 200, acc.text
        assert trip_repo.is_trip_member(trip_id, u2["user_id"]) is True

        # Create itinerary + proposal (0 votes -> quorum not met)
        itin = client.post("/api/itineraries", headers=h1, json={"trip_id": trip_id, "summary": "Test Plan"}).json()
        propose = {"trip_id": trip_id, "itinerary_id": itin["itinerary_id"]}
        # An empty plan cannot go to a vote
        assert client.post("/api/voting/proposals", headers=h1, json=propose).status_code == 400
        day = date.today() + timedelta(days=30)
        leg = client.post(f"/api/itineraries/{itin['itinerary_id']}/legs", headers=h1, json={
            "kind": "ACTIVITY", "title": "City walk", "span_start": f"{day}T10:00:00+05:30", "span_end": f"{day}T11:00:00+05:30",
            "est_cost_inr": 0, "participant_ids": [u1["user_id"], u2["user_id"]],
        })
        assert leg.status_code == 201, leg.text
        prop = client.post(
            "/api/voting/proposals",
            headers=h1,
            json={"trip_id": trip_id, "itinerary_id": itin["itinerary_id"]},
        )
        assert prop.status_code == 201

        # Approving without quorum MUST fail with 409 P0001 (not be swallowed by except Exception)
        app_res = client.post(f"/api/voting/itineraries/{itin['itinerary_id']}/approve", headers=h1)
        assert app_res.status_code == 409, app_res.text
        assert app_res.json()["detail"]["sqlstate"] == "P0001"

        # Unbalanced ledger MUST fail with 422 P0002 (not be swallowed by except Exception)
        exp_res = client.post(
            "/api/expenses",
            headers=h1,
            json={
                "trip_id": trip_id,
                "payer_id": u1["user_id"],
                "description": "Unbalanced check",
                "amount": 500,
                "test_unbalanced_ledger": True,
            },
        )
        assert exp_res.status_code == 422, exp_res.text
        assert exp_res.json()["detail"]["sqlstate"] == "P0002"

        # Valid expense + grouped overview MUST include proposals & expense_total_inr (p.closed fix)
        ok_exp = client.post(
            "/api/expenses",
            headers=h1,
            json={
                "trip_id": trip_id,
                "payer_id": u1["user_id"],
                "description": "Cab share",
                "amount": 600,
            },
        )
        assert ok_exp.status_code == 201, ok_exp.text

        overview = client.get("/api/trips/grouped-overview", headers=h1)
        assert overview.status_code == 200
        bucket = next(g for g in overview.json() if int(g["trip_id"]) == trip_id)
        assert len(bucket["proposals"]) == 1
        assert bucket["expense_count"] == 1
        assert bucket["expense_total_inr"] == 600.0

        # Cleanup test rows (expense references trip_member with ON DELETE RESTRICT)
        with get_pg_conn() as conn:
            conn.execute("DELETE FROM expense WHERE trip_id = %s", (trip_id,))
            conn.execute("DELETE FROM trip WHERE trip_id = %s", (trip_id,))
            conn.execute("DELETE FROM app_user WHERE user_id IN (%s, %s)", (u1["user_id"], u2["user_id"]))
            conn.commit()


@pytest.mark.skipif(not _pg_ready(), reason="PostgreSQL is offline")
def test_outsiders_cannot_link_a_chat_and_a_failed_hold_leaves_no_stop(monkeypatch):
    from app.core.security import hash_password
    from app.repositories import user_repo
    from app.services import chat_plan_agent

    suffix = uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        users = [user_repo.create_user(f"{n}_{suffix}@yatra.local", n, "Delhi", hash_password("pass123")) for n in ("Owner", "Outsider")]
        owner, outsider = ({"Authorization": f"Bearer {create_access_token(u['user_id'], u['email'], u['full_name'])}"} for u in users)
        trip = client.post("/api/trips", headers=owner, json={
            "title": f"Agra {suffix}", "start_date": str(date.today() + timedelta(days=30)), "end_date": str(date.today() + timedelta(days=33)),
            "quorum_pct": 60, "organizer_budget_ceiling": 20000, "organizer_joining_city": "Delhi",
        })
        assert trip.status_code == 201, trip.text
        trip_id = int(trip.json()["trip_id"])
        try:
            linked = client.post("/api/chat/conversations", headers=outsider, json={"kind": "GROUP", "title": "Sneaky", "trip_id": trip_id})
            assert linked.status_code == 404

            conv_id = int(chat_repo.get_trip_conversation(trip_id)["conversation_id"])

            def ask(body):
                res = client.post(f"/api/chat/conversations/{conv_id}/messages", headers=owner, json={"body": body})
                assert res.status_code == 201, res.text
                return res.json()

            ask("@copilot plan a 4 day Agra trip by train")
            plan = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=owner).json()["active_itinerary"]
            for leg in plan["legs"]:
                if leg["slot_id"]:
                    client.delete(f"/api/itineraries/legs/{leg['leg_id']}", headers=owner)
            card = ask("@copilot add Agra Fort")["plan_action"]
            assert card and card["slot_id"]

            def stops():
                return len(client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=owner).json()["active_itinerary"]["legs"])

            before = stops()

            def sold_out(*_args, **_kwargs):
                raise ConflictError("There are not enough seats left for that.")

            monkeypatch.setattr(inventory_repo, "create_hold", sold_out)
            assert chat_plan_agent.inventory_repo is inventory_repo
            res = client.post(f"/api/chat/plan-actions/{card['action_id']}/respond", headers=owner, json={"action": "CONFIRM"})
            assert res.status_code == 409, res.text
            assert stops() == before
        finally:
            with get_pg_conn() as conn:
                conn.execute("DELETE FROM chat_conversation WHERE trip_id = %s", (trip_id,))
                conn.execute("DELETE FROM trip WHERE trip_id = %s", (trip_id,))
                conn.commit()
