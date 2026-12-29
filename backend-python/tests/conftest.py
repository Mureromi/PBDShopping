from __future__ import annotations

import pytest

from app.core.ratelimit import reset_rate_limits


@pytest.fixture(autouse=True)
def _isolate_rate_limiter():
    """Reset in-process rate limiter buckets between tests while keeping real rate limits active."""
    reset_rate_limits()
    yield
    reset_rate_limits()
