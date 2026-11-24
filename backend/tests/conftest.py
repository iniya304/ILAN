import os

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_ANON_KEY", "sb_publishable_test")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
os.environ.setdefault("ENVIRONMENT", "production")
os.environ.setdefault("ALLOWED_ORIGINS", '["http://localhost:3000"]')

import pytest


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Each test starts with empty rate-limit counters."""
    from app.security import _strategy

    _strategy.storage.reset()
    yield
