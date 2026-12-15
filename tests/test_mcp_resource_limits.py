"""Deterministic admission budget tests without sleeping or external services."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.services.mcp_resource_limits import TokenBudget, mcp_session_factory


def test_burst_refill_and_retry():
    clock = [0.0]
    budget = TokenBudget(burst=2, per_minute=30, max_keys=2, clock=lambda: clock[0])
    assert [budget.admit(1) for _ in range(3)] == [0, 0, 2]
    clock[0] = 1
    assert budget.admit(1) == 1
    clock[0] = 2
    assert budget.admit(1) == 0
    assert budget.admit(2) == 0


def test_bounded_state_cannot_evict_depleted_subject():
    clock = [0.0]
    budget = TokenBudget(burst=2, per_minute=60, max_keys=2, clock=lambda: clock[0])
    for key in (1, 2):
        assert budget.admit(key) == 0
        assert budget.admit(key) == 0
    assert budget.admit(3) == 2
    clock[0] = 1
    assert budget.admit(3) == 1
    assert budget.admit(1) == 0
    clock[0] = 2
    assert budget.admit(3) == 0
    # Subject 1 was not evicted or rewarded a fresh full burst.
    assert budget.admit(1) == 0
    assert budget.admit(1) == 1
    assert len(budget._buckets) == 2


def test_concurrent_budget_is_atomic():
    budget = TokenBudget(burst=8, per_minute=60, max_keys=1, clock=lambda: 0)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: budget.admit(1), range(80)))
    assert results.count(0) == 8
    assert results.count(1) == 72


@pytest.mark.parametrize("key", [True, -1, "credential"])
def test_budget_rejects_noncanonical_identity(key):
    budget = TokenBudget(burst=1, per_minute=60, max_keys=1)
    with pytest.raises(ValueError):
        budget.admit(key)


def test_sqlite_fixture_keeps_existing_factory():
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    try:
        with mcp_session_factory(factory) as isolated:
            assert isolated is factory
    finally:
        engine.dispose()
