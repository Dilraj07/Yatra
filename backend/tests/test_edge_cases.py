from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.exceptions import DomainError, UnauthorizedError
from app.main import app


def test_radar_flight_prices_unconfigured_and_parsed_with_cache(monkeypatch):
    import app.routers.radar as radar_mod

    radar_mod._CACHE.clear()
    monkeypatch.setattr(radar_mod.settings, "serpapi_api_key", "")
    client = TestClient(app)

    unconf = client.get("/api/radar/flight-prices?origin=del&destination=goi&outbound_date=2026-12-18")
    assert unconf.status_code == 200
    assert unconf.json()["configured"] is False
    assert unconf.json()["origin"] == "DEL"

    calls = {"n": 0}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "best_flights": [
                    {
                        "total_duration": 150,
                        "price": 8450,
                        "flights": [
                            {
                                "airline": "IndiGo",
                                "flight_number": "6E 357",
                                "departure_airport": {"id": "DEL", "time": "2026-12-18 19:20"},
                                "arrival_airport": {"id": "GOI", "time": "2026-12-18 21:50"},
                            }
                        ],
                    }
                ],
                "other_flights": [],
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            calls["n"] += 1
            return FakeResp()

    radar_mod._CACHE.clear()
    monkeypatch.setattr(radar_mod.settings, "serpapi_api_key", "serp_test_key")
    monkeypatch.setattr(radar_mod.httpx, "Client", FakeClient)

    r1 = client.get("/api/radar/flight-prices?origin=del&destination=goi&outbound_date=2026-12-18")
    r2 = client.get("/api/radar/flight-prices?origin=DEL&destination=GOI&outbound_date=2026-12-18")
    assert r1.status_code == 200 and r2.status_code == 200
    assert calls["n"] == 1
    body = r1.json()
    assert body["configured"] is True
    assert body["flights"][0]["airline"] == "IndiGo"
    assert body["flights"][0]["price_inr"] == 8450
    assert body["flights"][0]["stops"] == 0


def test_radar_hotel_prices_parsed_and_error_fallback(monkeypatch):
    import app.routers.radar as radar_mod

    class FakeHotelResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "properties": [
                    {
                        "name": "Taj Holiday Village",
                        "hotel_class": "5-star hotel",
                        "overall_rating": 4.8,
                        "reviews": 4120,
                        "rate_per_night": {"extracted_lowest": 14500},
                        "total_rate": {"extracted_lowest": 29000},
                        "gps_coordinates": {"latitude": 15.5, "longitude": 73.76},
                        "link": "https://example.com/taj",
                    }
                ]
            }

    class OkClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            return FakeHotelResp()

    class FailingClient(OkClient):
        def get(self, url, params=None):
            raise RuntimeError("upstream timeout")

    client = TestClient(app)
    radar_mod._CACHE.clear()
    monkeypatch.setattr(radar_mod.settings, "serpapi_api_key", "serp_test_key")
    monkeypatch.setattr(radar_mod.httpx, "Client", OkClient)

    ok = client.get("/api/radar/hotel-prices?city=goa&check_in_date=2026-12-18&check_out_date=2026-12-20")
    assert ok.status_code == 200
    assert ok.json()["hotels"][0]["price_per_night_inr"] == 14500

    radar_mod._CACHE.clear()
    monkeypatch.setattr(radar_mod.httpx, "Client", FailingClient)
    err = client.get("/api/radar/hotel-prices?city=goa&check_in_date=2026-12-18&check_out_date=2026-12-20")
    assert err.status_code == 200
    assert err.json()["source"] == "serpapi_error"
    assert err.json()["hotels"] == []


def test_trip_service_rbac_and_date_validation(monkeypatch):
    from app.core.exceptions import NotFoundError
    from app.schemas.trip import ConstraintAdd, MemberAdd, TripCreate
    from app.services import trip_service
    from app.repositories import trip_repo

    with pytest.raises(DomainError):
        trip_service.create_trip(
            1,
            TripCreate(title="Bad Dates Trip", start_date=date(2027, 1, 10), end_date=date(2027, 1, 5)),
        )

    fake_detail = {
        "trip": {"trip_id": 1, "organizer_id": 1},
        "members": [{"user_id": 1}, {"user_id": 2}, {"user_id": 3}],
    }
    monkeypatch.setattr(trip_repo, "get_trip_detail", lambda _tid: fake_detail)
    monkeypatch.setattr(trip_repo, "is_trip_member", lambda _tid, uid: int(uid) in (1, 2, 3))

    # Outsider (user 99) cannot add members or constraints
    with pytest.raises((DomainError, NotFoundError)):
        trip_service.add_member(
            1,
            MemberAdd(user_id=4, role="MEMBER", budget_ceiling=10000, joining_city="Delhi"),
            actor_user_id=99,
        )
    with pytest.raises((DomainError, NotFoundError)):
        trip_service.add_constraint(
            1,
            ConstraintAdd(user_id=99, kind="BUDGET", value={"max_inr": 9000}),
            actor_user_id=99,
        )

    # Member (user 2) cannot remove another member (user 3); organizer cannot be removed
    with pytest.raises(DomainError):
        trip_service.remove_member(1, 3, actor_user_id=2)
    with pytest.raises(DomainError):
        trip_service.remove_member(1, 1, actor_user_id=1)


def test_expense_fractional_three_way_split_sums_to_zero(monkeypatch):
    from app.schemas.expense import ExpenseCreate
    from app.services import expense_service
    from app.repositories import expense_repo

    captured = {}
    monkeypatch.setattr(expense_repo, "list_trip_member_ids", lambda _tid: [1, 2, 3])

    def fake_create(**kwargs):
        captured.update(kwargs)
        return {"expense_id": 10, "ledger_map": kwargs["ledger_map"]}

    monkeypatch.setattr(expense_repo, "create_expense_with_ledger", fake_create)

    expense_service.record_expense(
        ExpenseCreate(trip_id=1, payer_id=1, description="Dinner", amount=100.0, rule="EQUAL")
    )
    ledger = captured["ledger_map"]
    assert len(ledger) == 3
    assert sum(ledger.values()) == Decimal("0.00")


def test_clerk_sync_verifies_remote_email_match(monkeypatch):
    from app.schemas.auth import ClerkSyncRequest
    from app.services import auth_service
    from app.repositories import user_repo

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                import httpx
                raise httpx.HTTPStatusError("err", request=None, response=None)
            return self

        def json(self):
            return self._payload

    def make_client(status_code, emails, verified=True):
        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, headers=None):
                if url == "/jwks":
                    return FakeResp(200, {"keys": [{"kid": "kid_1"}]})
                return FakeResp(
                    status_code,
                    {
                        "email_addresses": [
                            {"email_address": e, "verification": {"status": "verified" if verified else "unverified"}}
                            for e in emails
                        ]
                    },
                )

        return _Client

    monkeypatch.setattr(auth_service.settings, "clerk_secret_key", "sk_test_mock")
    monkeypatch.setattr(auth_service.settings, "cors_origins", "http://localhost:5173")
    monkeypatch.setattr(user_repo, "get_user_by_email", lambda e: {"user_id": 7, "email": e, "full_name": "Arya"})
    monkeypatch.setattr(auth_service.jwt, "get_unverified_header", lambda _t: {"kid": "kid_1"})
    monkeypatch.setattr(auth_service.jwt.PyJWK, "from_dict", classmethod(lambda cls, d: type("K", (), {"key": "k"})()))
    monkeypatch.setattr(
        auth_service.jwt,
        "decode",
        lambda token, key, **kw: {"sub": token, "azp": "http://localhost:5173"},
    )

    monkeypatch.setattr(auth_service.httpx, "Client", make_client(404, []))
    with pytest.raises(UnauthorizedError):
        auth_service.sync_clerk_user(ClerkSyncRequest(email="arya@yatra.local", clerk_id="user_bad"), session_token="user_bad")

    monkeypatch.setattr(auth_service.httpx, "Client", make_client(200, ["other@yatra.local"]))
    with pytest.raises(UnauthorizedError):
        auth_service.sync_clerk_user(ClerkSyncRequest(email="arya@yatra.local", clerk_id="user_1"), session_token="user_1")

    monkeypatch.setattr(auth_service.httpx, "Client", make_client(200, ["arya@yatra.local"], verified=True))
    res = auth_service.sync_clerk_user(ClerkSyncRequest(email="arya@yatra.local", clerk_id="user_1"), session_token="user_1")
    assert "access_token" in res and res["user"]["user_id"] == 7


def test_mutation_routes_reject_unauthenticated_requests(monkeypatch):
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    client = TestClient(app)

    protected_posts = [
        ("/api/expenses", {"trip_id": 1, "payer_id": 1, "description": "Cab", "amount": 500}),
        ("/api/itineraries", {"trip_id": 1, "summary": "Test"}),
        ("/api/voting/proposals", {"trip_id": 1, "itinerary_id": 1}),
        ("/api/saga/execute", {"itinerary_id": 1}),
        ("/api/inventory/holds", {"slot_id": 1, "seats": 1}),
    ]
    for path, body in protected_posts:
        r = client.post(path, json=body)
        assert r.status_code == 401, f"{path} returned {r.status_code}"


def test_ensure_chat_schema_bootstraps_empty_db_only_when_needed(monkeypatch):
    import app.core.db as db_mod

    executed: list[str] = []
    state = {"has_base": False}

    class FakeResult:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql):
            executed.append(sql)
            if "to_regclass('public.app_user')" in sql:
                return FakeResult({"tbl": "app_user" if state["has_base"] else None})
            return FakeResult(None)

        def commit(self):
            return None

    class FakePool:
        def connection(self, timeout=2.0):
            return FakeConn()

    monkeypatch.setattr(db_mod, "pg_pool", FakePool())

    # Empty database triggers schema.sql + seed.sql + migrations
    db_mod.ensure_chat_schema()
    assert any("CREATE TABLE app_user" in s for s in executed)
    assert any("INSERT INTO app_user" in s or "SEED" in s.upper() for s in executed)
    assert any("chat_conversation" in s for s in executed)

    # Populated database skips schema.sql
    executed.clear()
    state["has_base"] = True
    db_mod.ensure_chat_schema()
    assert not any("CREATE TABLE app_user" in s for s in executed)
    assert any("chat_conversation" in s for s in executed)


def test_init_db_skips_mongo_when_url_blank(monkeypatch):
    import app.core.db as db_mod

    monkeypatch.setattr(db_mod, "ConnectionPool", lambda **kwargs: "fake-pool")
    monkeypatch.setattr(db_mod, "ensure_chat_schema", lambda: None)
    monkeypatch.setattr(db_mod.settings, "mongo_url", "   ")

    db_mod.init_db()
    try:
        assert db_mod.pg_pool == "fake-pool"
        assert db_mod.mongo_client is None
    finally:
        db_mod.pg_pool = None
        db_mod.mongo_client = None


def test_radar_resolves_jaipur_and_unknown_city_via_geocoding(monkeypatch):
    import app.routers.radar as radar_mod

    radar_mod._CACHE.clear()
    assert radar_mod._resolve_destination("jaipur")["name"] == "Jaipur"
    assert radar_mod._resolve_destination("Agra Expedition")["name"] == "Agra"

    class FakeResp:
        status_code = 200

        def json(self):
            return {"results": [{"name": "Rishikesh", "latitude": 30.0869, "longitude": 78.2676}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(radar_mod.httpx, "Client", FakeClient)
    rishikesh = radar_mod._resolve_destination("Rishikesh")
    assert rishikesh["name"] == "Rishikesh"
    assert abs(rishikesh["lat"] - 30.0869) < 0.01


def test_trips_grouped_overview_scopes_data_per_trip():
    with TestClient(app) as client:
        r_anon = client.get("/api/trips/grouped-overview")
        assert r_anon.status_code == 401

        from app.repositories import user_repo, trip_repo
        from app.core.security import create_access_token

        users = user_repo.list_users()
        user_id = int(users[0]["user_id"])
        tok = create_access_token(user_id, users[0]["email"], users[0]["full_name"])
        expected_trips = trip_repo.list_trips(user_id)

        r_auth = client.get(
            "/api/trips/grouped-overview",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_auth.status_code == 200
        groups_auth = r_auth.json()
        assert len(groups_auth) == len(expected_trips)
        for g in groups_auth:
            tid = int(g["trip_id"])
            assert all(int(it["trip_id"]) == tid for it in g["itineraries"])
            assert all(int(p["trip_id"]) == tid for p in g["payments"])
            assert all(int(h["trip_id"]) == tid for h in g["holds"])


def test_mount_frontend_spa_serves_assets_and_preserves_api_404(tmp_path):
    from fastapi import FastAPI
    from app.main import _mount_frontend_spa

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><body>YATRA_SPA</body></html>")
    (dist / "sw.js").write_text("self.addEventListener('fetch', () => {});")
    (dist / "assets" / "app.js").write_text("console.log('yatra');")

    test_app = FastAPI()

    @test_app.get("/api/ping")
    def ping():
        return {"ok": True}

    assert _mount_frontend_spa(test_app, dist) is True
    client = TestClient(test_app)

    assert "YATRA_SPA" in client.get("/").text
    assert "YATRA_SPA" in client.get("/trips/123").text
    assert "addEventListener" in client.get("/sw.js").text
    assert "console.log" in client.get("/assets/app.js").text
    assert client.get("/api/ping").json() == {"ok": True}
    assert client.get("/api/does-not-exist").status_code == 404
    assert "YATRA_SPA" in client.get("/../../etc/passwd").text


def test_clerk_sync_accepts_forwarded_render_origin(monkeypatch):
    from app.services import auth_service
    from app.repositories import user_repo

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return self

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            if url == "/jwks":
                return FakeResp({"keys": [{"kid": "kid_r"}]})
            return FakeResp({
                "email_addresses": [
                    {"email_address": "arya@yatra.local", "verification": {"status": "verified"}}
                ]
            })

    monkeypatch.setattr(settings, "cors_origins", "http://localhost:5173")
    monkeypatch.setattr(settings, "render_external_url", "https://example.onrender.com")
    assert "https://example.onrender.com" in settings.get_allowed_origins()
    assert settings.pg_pool_timeout_secs >= 5.0

    monkeypatch.setattr(auth_service.settings, "clerk_secret_key", "sk_test_mock")
    monkeypatch.setattr(auth_service.httpx, "Client", FakeClient)
    monkeypatch.setattr(auth_service.jwt, "get_unverified_header", lambda _t: {"kid": "kid_r"})
    monkeypatch.setattr(auth_service.jwt.PyJWK, "from_dict", classmethod(lambda cls, d: type("K", (), {"key": "k"})()))
    monkeypatch.setattr(
        auth_service.jwt,
        "decode",
        lambda token, key, **kw: {"sub": "user_r", "azp": "https://yatra-yozh.onrender.com"},
    )
    monkeypatch.setattr(user_repo, "get_user_by_email", lambda e: {"user_id": 2, "email": e, "full_name": "Arya"})

    client = TestClient(app)
    r = client.post(
        "/api/auth/clerk-sync",
        headers={
            "Authorization": "Bearer fake.jwt.token",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "yatra-yozh.onrender.com",
        },
        json={"email": "arya@yatra.local", "full_name": "Arya", "clerk_id": "user_r"},
    )
    assert r.status_code == 200
    assert "access_token" in r.json()


def test_chat_invite_base_url_uses_render_external_url_by_default(monkeypatch):
    monkeypatch.setattr(settings, "chat_invite_base_url", "http://localhost:5173")
    monkeypatch.setattr(settings, "render_external_url", "https://yatra-yozh.onrender.com/")
    assert settings.get_chat_invite_base_url() == "https://yatra-yozh.onrender.com"

    monkeypatch.setattr(settings, "chat_invite_base_url", "https://custom.yatra.app/")
    assert settings.get_chat_invite_base_url() == "https://custom.yatra.app"


def test_clerk_sync_handles_multihop_forwarded_headers_and_optional_azp(monkeypatch):
    from app.services import auth_service
    from app.repositories import user_repo

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return self

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            if url == "/jwks":
                return FakeResp({"keys": [{"kid": "kid_m"}]})
            return FakeResp({
                "email_addresses": [
                    {"email_address": "arya@yatra.local", "verification": {"status": "verified"}}
                ]
            })

    seen_require = []

    def fake_decode(token, key, **kw):
        seen_require.append(kw.get("options", {}).get("require"))
        if token == "no-azp":
            return {"sub": "user_m"}
        if token == "bad-azp":
            return {"sub": "user_m", "azp": "https://evil.example"}
        return {"sub": "user_m", "azp": "https://yatra-yozh.onrender.com"}

    monkeypatch.setattr(settings, "cors_origins", "http://localhost:5173")
    monkeypatch.setattr(settings, "render_external_url", "")
    monkeypatch.setattr(auth_service.settings, "clerk_secret_key", "sk_test_mock")
    monkeypatch.setattr(auth_service.httpx, "Client", FakeClient)
    monkeypatch.setattr(auth_service.jwt, "get_unverified_header", lambda _t: {"kid": "kid_m"})
    monkeypatch.setattr(auth_service.jwt.PyJWK, "from_dict", classmethod(lambda cls, d: type("K", (), {"key": "k"})()))
    monkeypatch.setattr(auth_service.jwt, "decode", fake_decode)
    monkeypatch.setattr(user_repo, "get_user_by_email", lambda e: {"user_id": 2, "email": e, "full_name": "Arya"})

    client = TestClient(app)

    r_ok = client.post(
        "/api/auth/clerk-sync",
        headers={
            "Authorization": "Bearer good-tok",
            "X-Forwarded-Proto": "https, http",
            "X-Forwarded-Host": "yatra-yozh.onrender.com, internal.proxy",
        },
        json={"email": "arya@yatra.local", "full_name": "Arya", "clerk_id": "user_m"},
    )
    assert r_ok.status_code == 200
    assert seen_require[-1] == ["sub", "exp", "nbf", "iat"]

    r_no_azp = client.post(
        "/api/auth/clerk-sync",
        headers={"Authorization": "Bearer no-azp"},
        json={"email": "arya@yatra.local", "full_name": "Arya", "clerk_id": "user_m"},
    )
    assert r_no_azp.status_code == 200

    r_bad_azp = client.post(
        "/api/auth/clerk-sync",
        headers={
            "Authorization": "Bearer bad-azp",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "yatra-yozh.onrender.com",
        },
        json={"email": "arya@yatra.local", "full_name": "Arya", "clerk_id": "user_m"},
    )
    assert r_bad_azp.status_code == 401


def test_db_diagnostic_normalizes_scheme_and_strips_credentials(monkeypatch):
    from contextlib import contextmanager
    from psycopg_pool import PoolTimeout
    from app.core import db as core_db

    monkeypatch.setattr(settings, "database_url", "postgres://secretuser:supersecret@db.example.com:5432/yatra_db?sslmode=require")
    assert core_db._normalized_database_url().startswith("postgresql://secretuser:supersecret@")
    assert core_db._safe_db_target(settings.database_url) == "db.example.com:5432/yatra_db"

    def fail_connect(url, **kwargs):
        raise OSError("connection refused")

    class FailingPool:
        @contextmanager
        def connection(self, timeout=None):
            raise PoolTimeout("couldn't get a connection after 10.00 sec")
            yield  # pragma: no cover

    monkeypatch.setattr(core_db.psycopg, "connect", fail_connect)
    monkeypatch.setattr(core_db, "pg_pool", FailingPool())
    diag = core_db.diagnose_pg_connection()
    assert "db.example.com:5432/yatra_db" in diag
    assert "supersecret" not in diag
    assert "secretuser" not in diag
    assert "connection refused" in diag

    client = TestClient(app)
    r_login = client.post("/api/auth/login", json={"email": "dilraj@yatra.local", "password": "yatra123"})
    assert r_login.status_code == 503
    assert "db.example.com:5432/yatra_db" in r_login.json()["detail"]["message"]
    assert "supersecret" not in r_login.text


def test_live_scraper_ssrf_places_and_fx_routes(monkeypatch):
    from app.core.security import create_access_token
    from app.services import live_scraper
    import app.routers.radar as radar_mod

    live_scraper._SCRAPE_CACHE.clear()
    radar_mod._CACHE.clear()

    # SSRF guards reject loopback & link-local URLs cleanly
    for bad_url in ("http://127.0.0.1:8001/api/health", "http://169.254.169.254/latest/meta-data", "ftp://example.com/a"):
        try:
            live_scraper.validate_public_url(bad_url)
            assert False, f"Expected ValueError for {bad_url}"
        except ValueError:
            pass

    monkeypatch.setattr(live_scraper.socket, "getaddrinfo", lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])

    class FakeResp:
        def __init__(self, status_code, payload=None, text="", headers=None):
            self.status_code = status_code
            self._payload = payload
            self.text = text
            self.headers = headers or {}

        def raise_for_status(self):
            if self.status_code >= 400:
                import httpx
                raise httpx.HTTPStatusError("err", request=None, response=None)
            return self

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if "r.jina.ai" in url:
                return FakeResp(200, text="Title: Jaipur Tourism Guide\n\nAmber Fort is open 8am to 5:30pm.")
            if "wikipedia.org" in url:
                return FakeResp(200, payload={
                    "extract": "Jaipur is the capital of Rajasthan.",
                    "coordinates": {"lat": 26.9124, "lon": 75.7873},
                    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Jaipur"}},
                })
            if "frankfurter" in url:
                return FakeResp(200, payload={"date": "2026-12-07", "rates": {"INR": 84.55}})
            if "open-meteo.com" in url:
                return FakeResp(200, payload={"current_weather": {"temperature": 27.0, "windspeed": 8.0, "weathercode": 0, "time": "2026-12-07T11:00"}})
            return FakeResp(404)

        def post(self, url, **kwargs):
            if "overpass-api.de" in url:
                return FakeResp(200, payload={
                    "elements": [
                        {"lat": 26.9855, "lon": 75.8513, "tags": {"name": "Amber Fort", "tourism": "attraction"}},
                        {"lat": 26.9239, "lon": 75.8267, "tags": {"name": "Hawa Mahal", "historic": "palace"}},
                    ]
                })
            return FakeResp(404)

    monkeypatch.setattr(live_scraper.httpx, "Client", FakeClient)
    monkeypatch.setattr(radar_mod.httpx, "Client", FakeClient)
    monkeypatch.setattr(settings, "dev_auth_bypass", False)

    client = TestClient(app)

    # Blank city falls back to DEFAULT_DEST instead of NameError
    r_blank = client.get("/api/radar/weather?city=")
    assert r_blank.status_code == 200
    assert r_blank.json()["city"] == "Goa"

    # Live places discovery
    r_places = client.get("/api/radar/places?city=Jaipur")
    assert r_places.status_code == 200
    pdata = r_places.json()
    assert pdata["available"] is True
    assert [p["name"] for p in pdata["places"]] == ["Amber Fort", "Hawa Mahal"]

    # Live FX rate
    r_fx = client.get("/api/radar/fx?currency=USD")
    assert r_fx.status_code == 200
    assert r_fx.json()["fx_to_inr"] == 84.55

    # Scrape endpoint requires auth and enforces SSRF guard
    assert client.post("/api/radar/scrape", json={"url": "https://example.com"}).status_code == 401
    tok = create_access_token(1, "dilraj@yatra.local", "Dilraj Singh")
    assert client.post("/api/radar/scrape", headers={"Authorization": f"Bearer {tok}"}, json={"url": "http://127.0.0.1:8001"}).status_code == 400
    r_sc = client.post("/api/radar/scrape", headers={"Authorization": f"Bearer {tok}"}, json={"url": "https://asi.nic.in/amber-fort"})
    assert r_sc.status_code == 200
    assert r_sc.json()["title"] == "Jaipur Tourism Guide"
    assert "Amber Fort" in r_sc.json()["excerpt"]
