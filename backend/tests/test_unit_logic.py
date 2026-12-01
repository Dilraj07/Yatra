from fastapi import HTTPException
import pytest

from app.core.config import settings
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.services.expense_service import compute_settlements


def test_dev_bypass_blocked_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    with pytest.raises(HTTPException) as exc:
        decode_access_token("demo_token")
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as exc_clerk:
        decode_access_token("clerk_tok_fake123")
    assert exc_clerk.value.status_code == 401


def test_password_hashing_and_verification():
    pw_hash = hash_password("secure_pass_2026")
    assert verify_password("secure_pass_2026", pw_hash) is True
    assert verify_password("wrong_password", pw_hash) is False


def test_jwt_roundtrip():
    token = create_access_token(42, "dilraj@yatra.local", "Dilraj Singh")
    payload = decode_access_token(token)
    assert payload["sub"] == 42
    assert payload["email"] == "dilraj@yatra.local"


def test_greedy_settlement_balances_to_zero():
    balances = [
        {"user_id": 1, "full_name": "Dilraj", "net_balance_inr": 2000.00},
        {"user_id": 2, "full_name": "Arya", "net_balance_inr": -1200.00},
        {"user_id": 3, "full_name": "Aarush", "net_balance_inr": -800.00},
    ]
    transfers = compute_settlements(balances)
    assert len(transfers) == 2
    assert sum(t["amount_inr"] for t in transfers) == 2000.00
    assert all(t["to_name"] == "Dilraj" for t in transfers)


def test_production_sandbox_fallback_fail_closed(monkeypatch):
    from app.core.exceptions import UnauthorizedError
    from app.schemas.auth import ClerkSyncRequest
    from app.services import auth_service, payment_service

    monkeypatch.setattr(settings, "allow_sandbox_fallback", False)
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    monkeypatch.setattr(settings, "clerk_secret_key", "")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")

    assert payment_service.verify_razorpay_webhook_signature(b"{}", "anything") is False

    with pytest.raises(UnauthorizedError):
        auth_service.sync_clerk_user(
            ClerkSyncRequest(email="user@example.com", full_name="Test", clerk_id="user_1")
        )


def test_trips_mutations_reject_bogus_bearer_token(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    client = TestClient(app)
    res = client.post(
        "/api/trips/1/members",
        headers={"Authorization": "Bearer not_a_real_jwt"},
        json={"user_id": 2, "role": "MEMBER", "budget_ceiling": 10000, "joining_city": "Delhi"},
    )
    assert res.status_code == 401


def test_health_ready_probe(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main_mod

    with TestClient(main_mod.app) as client:
        ok = client.get("/api/health/ready")
        assert ok.status_code == 200
        assert ok.json()["postgres"] is True

        monkeypatch.setattr(main_mod, "_draining", True)
        draining = client.get("/api/health/ready")
        assert draining.status_code == 503
        assert draining.json()["status"] == "draining"


def test_placeholder_keys_stripped():
    from app.core.config import Settings

    s = Settings(_env_file=None, OPEN_AI_API="sk-proj-placeholder", clerk_secret_key="pk_test_placeholder")
    assert s.openai_api_key == ""
    assert s.clerk_secret_key == ""


def test_radar_hotel_prices_unconfigured(monkeypatch):
    from fastapi.testclient import TestClient
    import app.routers.radar as radar_mod
    from app.main import app

    monkeypatch.setattr(radar_mod.settings, "serpapi_api_key", "")
    radar_mod._CACHE.clear()
    res = TestClient(app).get("/api/radar/hotel-prices?city=Goa&check_in_date=2026-12-18&check_out_date=2026-12-20")
    assert res.status_code == 200
    body = res.json()
    assert body["configured"] is False
    assert body["hotels"] == []
