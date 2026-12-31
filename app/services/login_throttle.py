"""In-process throttle for the single shared studio PIN.

The studio is protected by one static PIN, so unlimited guesses are the main
brute-force risk. This keeps a small, time-windowed counter per client key and
refuses further attempts until the window drains. State is process-local by
design: a restart clears it, and a multi-worker deployment should put the real
limit in the reverse proxy.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, List, Optional


class LoginThrottle:
    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_seconds: float = 300.0,
        max_keys: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1.0, float(window_seconds))
        self.max_keys = max(16, int(max_keys))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: Dict[str, List[float]] = {}

    def _prune(self, key: str, now: float) -> List[float]:
        cutoff = now - self.window_seconds
        recent = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def retry_after(self, key: str) -> float:
        """Seconds the caller must wait, or 0 when an attempt is allowed."""
        with self._lock:
            now = self._clock()
            recent = self._prune(key, now)
            if len(recent) < self.max_attempts:
                return 0.0
            return max(0.0, self.window_seconds - (now - recent[0]))

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            recent = self._prune(key, now)
            recent.append(now)
            self._failures[key] = recent
            if len(self._failures) > self.max_keys:
                oldest = min(self._failures, key=lambda k: self._failures[k][-1])
                self._failures.pop(oldest, None)

    def reset(self, key: Optional[str] = None) -> None:
        with self._lock:
            if key is None:
                self._failures.clear()
            else:
                self._failures.pop(key, None)
