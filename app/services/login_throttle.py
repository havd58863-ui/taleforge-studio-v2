"""Time-windowed throttle for the single shared studio PIN.

The studio is protected by one static PIN, so unlimited guesses are the main
brute-force risk. One counter algorithm runs over a pluggable store: process
memory for a single worker, Redis for a deployment that runs several.

``consume`` decides and records in one operation. Reading the window and then
recording the failure as two calls lets a burst of parallel requests all observe
the same count and pass, which is the whole attack this limit exists to stop.
The Redis store therefore runs a Lua script that reads Redis' own clock, trims,
counts and appends inside one call, so every worker sees one authoritative
window.

When the shared store raises, the throttle degrades to memory and logs once, so
a Redis outage narrows the limit to one worker instead of removing it. The
shared store is retried after a cooldown, and a deployment that declares the
shared store mandatory gets ``ThrottleUnavailable`` instead of a silent
per-worker limit.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Callable, Dict, List, Optional, Protocol, Tuple

CONSUME_SCRIPT = """
local key = KEYS[1]
local max_attempts = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
local member = ARGV[4]
local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= max_attempts then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry = 1
  if oldest[2] then
    retry = math.ceil(window - (now - tonumber(oldest[2])))
    if retry < 1 then retry = 1 end
  end
  redis.call('EXPIRE', key, ttl)
  return {0, count, retry}
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, ttl)
return {1, count + 1, 0}
"""


class ThrottleUnavailable(RuntimeError):
    """The shared counter is required but cannot be reached."""


class FailureStore(Protocol):
    def now(self) -> float: ...

    def recent(self, key: str, cutoff: float) -> List[float]: ...

    def add(self, key: str, stamp: float, cutoff: float, ttl: float) -> List[float]: ...

    def consume(
        self, key: str, *, max_attempts: int, window: float, ttl: float
    ) -> Tuple[bool, int, float]: ...

    def clear(self, key: str) -> None: ...

    def clear_all(self) -> None: ...


class MemoryStore:
    """Per-process store; it owns its monotonic clock so tests can inject one."""

    def __init__(self, *, max_keys: int = 4096, clock: Callable[[], float] = time.monotonic) -> None:
        self.max_keys = max(16, int(max_keys))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: Dict[str, List[float]] = {}

    def now(self) -> float:
        return self._clock()

    def recent(self, key: str, cutoff: float) -> List[float]:
        with self._lock:
            recent = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
            if recent:
                self._failures[key] = recent
            else:
                self._failures.pop(key, None)
            return recent

    def add(self, key: str, stamp: float, cutoff: float, ttl: float) -> List[float]:
        with self._lock:
            recent = [value for value in self._failures.get(key, []) if value > cutoff]
            recent.append(stamp)
            self._failures[key] = recent
            if len(self._failures) > self.max_keys:
                oldest = min(self._failures, key=lambda name: self._failures[name][-1])
                self._failures.pop(oldest, None)
            return recent

    def consume(
        self, key: str, *, max_attempts: int, window: float, ttl: float
    ) -> Tuple[bool, int, float]:
        with self._lock:
            now = self._clock()
            cutoff = now - window
            recent = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
            if len(recent) >= max_attempts:
                self._failures[key] = recent
                return False, len(recent), max(0.0, window - (now - min(recent)))
            recent.append(now)
            self._failures[key] = recent
            if len(self._failures) > self.max_keys:
                oldest = min(self._failures, key=lambda name: self._failures[name][-1])
                self._failures.pop(oldest, None)
            return True, len(recent), 0.0

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._failures.clear()


class RedisStore:
    """Shared store for a multi-worker deployment; the window lives in Redis."""

    def __init__(self, client, *, prefix: str = "taleforge:login:") -> None:
        self.client = client
        self.prefix = prefix

    def now(self) -> float:
        return time.time()

    def _key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def recent(self, key: str, cutoff: float) -> List[float]:
        name = self._key(key)
        self.client.zremrangebyscore(name, "-inf", cutoff)
        return [float(score) for _, score in self.client.zrange(name, 0, -1, withscores=True)]

    def add(self, key: str, stamp: float, cutoff: float, ttl: float) -> List[float]:
        name = self._key(key)
        pipe = self.client.pipeline()
        pipe.zadd(name, {f"{stamp}-{uuid.uuid4().hex}": stamp})
        pipe.zremrangebyscore(name, "-inf", cutoff)
        pipe.expire(name, max(1, int(ttl) + 1))
        pipe.zrange(name, 0, -1, withscores=True)
        members = pipe.execute()[-1]
        return [float(score) for _, score in members]

    def clear(self, key: str) -> None:
        self.client.delete(self._key(key))

    def consume(
        self, key: str, *, max_attempts: int, window: float, ttl: float
    ) -> Tuple[bool, int, float]:
        name = self._key(key)
        allowed, count, retry = self.client.eval(
            CONSUME_SCRIPT, 1, name, max_attempts, window, max(1, int(ttl) + 1), f"{time.time()}-{uuid.uuid4().hex}"
        )
        return bool(int(allowed)), int(count), float(retry)

    def clear_all(self) -> None:
        for name in self.client.scan_iter(match=f"{self.prefix}*"):
            self.client.delete(name)


class ResilientStore:
    """Prefer the shared store, fall back to memory when it stops answering.

    The fallback keeps a per-worker limit in force, and the shared store is
    retried after ``retry_after_seconds`` so a transient outage does not pin the
    process to the weaker limit for its whole lifetime. With ``required=True`` a
    deployment that cannot tolerate a per-worker limit raises instead.
    """

    def __init__(
        self,
        primary: FailureStore,
        fallback: FailureStore,
        *,
        on_error=None,
        required: bool = False,
        retry_after_seconds: float = 30.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self._on_error = on_error
        self._required = required
        self._retry_after_seconds = max(0.0, float(retry_after_seconds))
        self._clock = clock or time.monotonic
        self._degraded = False
        self._degraded_at = 0.0

    def _degrade(self, error: Exception) -> None:
        if self._required:
            raise ThrottleUnavailable(str(error)) from error
        self._degraded = True
        self._degraded_at = self._clock()
        if self._on_error is not None:
            self._on_error(error)

    def _use_primary(self) -> bool:
        if not self._degraded:
            return True
        if self._clock() - self._degraded_at >= self._retry_after_seconds:
            self._degraded = False
            return True
        return False

    def now(self) -> float:
        if not self._use_primary():
            return self.fallback.now()
        try:
            return self.primary.now()
        except Exception as error:  # pragma: no cover - a clock read rarely fails
            self._degrade(error)
            return self.fallback.now()

    def recent(self, key: str, cutoff: float) -> List[float]:
        if not self._use_primary():
            return self.fallback.recent(key, cutoff)
        try:
            return self.primary.recent(key, cutoff)
        except Exception as error:  # a Redis outage must not disable the limit
            self._degrade(error)
            return self.fallback.recent(key, cutoff)

    def add(self, key: str, stamp: float, cutoff: float, ttl: float) -> List[float]:
        if not self._use_primary():
            return self.fallback.add(key, stamp, cutoff, ttl)
        try:
            return self.primary.add(key, stamp, cutoff, ttl)
        except Exception as error:
            self._degrade(error)
            return self.fallback.add(key, stamp, cutoff, ttl)

    def consume(
        self, key: str, *, max_attempts: int, window: float, ttl: float
    ) -> Tuple[bool, int, float]:
        if not self._use_primary():
            return self.fallback.consume(key, max_attempts=max_attempts, window=window, ttl=ttl)
        try:
            return self.primary.consume(key, max_attempts=max_attempts, window=window, ttl=ttl)
        except Exception as error:
            self._degrade(error)
            return self.fallback.consume(key, max_attempts=max_attempts, window=window, ttl=ttl)

    def clear(self, key: str) -> None:
        if not self._use_primary():
            return self.fallback.clear(key)
        try:
            return self.primary.clear(key)
        except Exception as error:
            self._degrade(error)
            return self.fallback.clear(key)

    def clear_all(self) -> None:
        self.fallback.clear_all()
        if self._use_primary():
            try:
                self.primary.clear_all()
            except Exception as error:
                self._degrade(error)


class LoginThrottle:
    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_seconds: float = 300.0,
        max_keys: int = 4096,
        store: Optional[FailureStore] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1.0, float(window_seconds))
        self.store = store or MemoryStore(max_keys=max_keys, clock=clock or time.monotonic)

    def retry_after(self, key: str) -> float:
        """Seconds the caller must wait, or 0 when an attempt is allowed."""
        now = self.store.now()
        recent = self.store.recent(key, now - self.window_seconds)
        if len(recent) < self.max_attempts:
            return 0.0
        return max(0.0, self.window_seconds - (now - min(recent)))

    def attempt(self, key: str) -> Tuple[bool, float]:
        """Record one attempt and say whether it is allowed, in one operation."""
        allowed, _count, retry = self.store.consume(
            key,
            max_attempts=self.max_attempts,
            window=self.window_seconds,
            ttl=self.window_seconds,
        )
        return allowed, retry

    def record_failure(self, key: str) -> None:
        now = self.store.now()
        self.store.add(key, now, now - self.window_seconds, self.window_seconds)

    def reset(self, key: Optional[str] = None) -> None:
        if key is None:
            self.store.clear_all()
        else:
            self.store.clear(key)


def build_login_throttle(
    redis_client=None,
    *,
    max_attempts: int = 5,
    window_seconds: float = 300.0,
    logger=None,
    require_shared: bool = False,
    prefix: str = "taleforge:login:",
):
    """Shared limit when Redis answers, per-worker limit when it does not.

    ``require_shared`` turns a Redis outage into ``ThrottleUnavailable`` instead
    of a silent per-worker limit, for deployments where one shared window is a
    hard requirement.

    ``prefix`` namespaces the shared window. One deployment keeps the default so
    every worker counts into the same window; a second app or a test session
    that shares the Redis instance must pass its own prefix, otherwise one
    caller's attempts block the other.
    """
    memory = MemoryStore()
    store: FailureStore = memory
    if redis_client is not None:
        def warn(error: Exception) -> None:
            if logger is not None:
                logger.warning("Login throttle degraded to process memory: %s", error)

        store = ResilientStore(
            RedisStore(redis_client, prefix=prefix), memory, on_error=warn, required=require_shared
        )
    return LoginThrottle(max_attempts=max_attempts, window_seconds=window_seconds, store=store)
