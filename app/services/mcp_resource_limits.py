"""Small-deployment MCP admission budgets and isolated database resources.

All limits are per application process. No untrusted token, client address,
or request data is retained by the limiter.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import monotonic

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

GLOBAL_BURST = 30
GLOBAL_PER_MINUTE = 120
SUBJECT_BURST = 20
SUBJECT_PER_MINUTE = 60
MAX_SUBJECT_BUCKETS = 1024
TOOL_DEADLINE_SECONDS = 15
PG_POOL_SIZE = 4
PG_POOL_TIMEOUT = 2
PG_CONNECT_TIMEOUT = 3
PG_STATEMENT_TIMEOUT_MS = 3000
PG_LOCK_TIMEOUT_MS = 1000
PG_IDLE_TRANSACTION_TIMEOUT_MS = 10000


@dataclass
class Bucket:
    tokens: float
    updated_at: float


class TokenBudget:
    """Thread-safe token bucket with bounded, idle-only subject eviction.

    A full bucket is equivalent to a new bucket; a depleted bucket must
    not be evicted just to give a returning subject a fresh burst.
    """

    def __init__(self, *, burst: int, per_minute: int, max_keys: int, clock=monotonic):
        if min(burst, per_minute, max_keys) <= 0:
            raise ValueError("Invalid rate budget.")
        self.burst = burst
        self.rate = per_minute / 60
        self.max_keys = max_keys
        self.clock = clock
        self._buckets = {}
        self._lock = Lock()

    def _tokens(self, bucket, now):
        return min(self.burst, bucket.tokens + max(0, now - bucket.updated_at) * self.rate)

    def admit(self, key: int) -> int:
        """Return zero when admitted, otherwise a conservative retry delay."""
        if type(key) is not int or key < 0:
            raise ValueError("Invalid budget identity.")
        with self._lock:
            now = self.clock()
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self.max_keys:
                    for old_key, old in list(self._buckets.items()):
                        if self._tokens(old, now) >= self.burst:
                            del self._buckets[old_key]
                    if len(self._buckets) >= self.max_keys:
                        return max(1, ceil(min(
                            (self.burst - self._tokens(old, now)) / self.rate
                            for old in self._buckets.values()
                        )))
                bucket = Bucket(float(self.burst), now)
                self._buckets[key] = bucket
            bucket.tokens = self._tokens(bucket, now)
            bucket.updated_at = now
            if bucket.tokens < 1:
                return max(1, ceil((1 - bucket.tokens) / self.rate))
            bucket.tokens -= 1
            return 0


@contextmanager
def mcp_session_factory(base_factory):
    """Isolate PostgreSQL MCP pool and enforce server-side SQL timeouts.

    Do not change timeout settings on the shared browser application's pool.
    SQLite is supported only for local fixtures, not remote activation.
    """
    with base_factory() as db:
        bind = db.get_bind()
    if bind.dialect.name == "sqlite":
        yield base_factory
        return
    if bind.dialect.name != "postgresql" or bind.dialect.driver != "psycopg":
        raise ValueError("Unsupported MCP database backend.")

    # Apply timeouts at connection startup, including authentication queries,
    # lock acquisition and the independent audit transaction.
    engine = create_engine(
        bind.url,
        pool_size=PG_POOL_SIZE, max_overflow=0, pool_timeout=PG_POOL_TIMEOUT,
        pool_pre_ping=True, hide_parameters=True,
        connect_args={
            "connect_timeout": PG_CONNECT_TIMEOUT,
            "options": (
                f"-c statement_timeout={PG_STATEMENT_TIMEOUT_MS} "
                f"-c lock_timeout={PG_LOCK_TIMEOUT_MS} "
                f"-c idle_in_transaction_session_timeout={PG_IDLE_TRANSACTION_TIMEOUT_MS}"
            ),
        },
    )
    try:
        yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    finally:
        engine.dispose()
