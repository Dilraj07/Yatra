import pytest
import psycopg

from app.core.config import settings

_DB_INTEGRATION_FILES = {
    "test_chat_plan_agent.py",
    "test_chat_system.py",
    "test_payment_system.py",
}


def _postgres_available() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=1):
            return True
    except Exception:
        return False


def pytest_collection_modifyitems(config, items):
    if _postgres_available():
        return
    skip_pg = pytest.mark.skip(
        reason="PostgreSQL is not reachable at DATABASE_URL; start PostgreSQL or Docker Compose before running DB integration tests."
    )
    for item in items:
        if item.fspath.basename in _DB_INTEGRATION_FILES:
            item.add_marker(skip_pg)


@pytest.fixture(autouse=True)
def _no_live_model(monkeypatch):
    """No outside accounts: tests use the rule-based planner and practice checkout, so they repeat and cost nothing."""
    monkeypatch.setattr(settings, "openai_api_key", None)
    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "serpapi_api_key", None)
    monkeypatch.setattr(settings, "razorpay_key_id", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
