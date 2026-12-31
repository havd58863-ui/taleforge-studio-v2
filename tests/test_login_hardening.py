"""The shared studio PIN must resist brute force and session fixation."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time

import pytest

from app import create_app
from app.config import TestingConfig
from app.services.login_throttle import (
    LoginThrottle,
    MemoryStore,
    RedisStore,
    ResilientStore,
    build_login_throttle,
)

PIN = "24681357"


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clean_throttle(app):
    """Every test starts and ends with an empty window, whatever store is in use."""
    yield
    throttle = app.extensions.get("taleforge_login_throttle")
    if throttle is not None:
        throttle.reset()


@pytest.fixture()
def app(tmp_path):
    class _Config(TestingConfig):
        TALEFORGE_ACCESS_PIN = PIN
        OUTPUT_DIR = str(tmp_path / "output")
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'studio.db'}"

    return create_app(_Config)


@pytest.fixture()
def client(app):
    with app.test_client() as test_client:
        yield test_client


def test_throttle_blocks_after_the_configured_number_of_failures():
    clock = FakeClock()
    throttle = LoginThrottle(max_attempts=3, window_seconds=60, clock=clock)

    for _ in range(3):
        assert throttle.retry_after("1.2.3.4") == 0
        throttle.record_failure("1.2.3.4")

    assert throttle.retry_after("1.2.3.4") > 0
    assert throttle.retry_after("5.6.7.8") == 0


def test_throttle_window_expires():
    clock = FakeClock()
    throttle = LoginThrottle(max_attempts=2, window_seconds=30, clock=clock)
    throttle.record_failure("ip")
    throttle.record_failure("ip")
    assert throttle.retry_after("ip") > 0

    clock.advance(31)

    assert throttle.retry_after("ip") == 0


def test_throttle_reset_clears_only_one_key():
    clock = FakeClock()
    throttle = LoginThrottle(max_attempts=1, window_seconds=60, clock=clock)
    throttle.record_failure("a")
    throttle.record_failure("b")

    throttle.reset("a")

    assert throttle.retry_after("a") == 0
    assert throttle.retry_after("b") > 0


def test_throttle_bounds_memory():
    clock = FakeClock()
    throttle = LoginThrottle(max_attempts=1, window_seconds=60, clock=clock, max_keys=16)
    for index in range(200):
        throttle.record_failure(f"ip-{index}")

    assert len(throttle.store._failures) <= 16


def test_login_blocks_after_five_wrong_pins(client):
    for _ in range(5):
        response = client.post("/studio/login", data={"pin": "00000000"})
        assert response.status_code == 200

    blocked = client.post("/studio/login", data={"pin": "00000000"})

    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


def test_login_success_clears_the_session_before_authenticating(client, app):
    with client.session_transaction() as session:
        session["planted"] = "attacker-controlled"

    response = client.post("/studio/login", data={"pin": PIN})

    assert response.status_code == 302
    with client.session_transaction() as session:
        assert "planted" not in session
        assert session["studio_authenticated"] is True


def test_logout_clears_the_whole_session(client):
    client.post("/studio/login", data={"pin": PIN})

    client.get("/studio/logout")

    with client.session_transaction() as session:
        assert not session


def test_login_rejects_offsite_next_url(client):
    response = client.post(
        "/studio/login", data={"pin": PIN, "next": "//evil.example/steal"}
    )

    assert response.status_code == 302
    assert "evil.example" not in response.headers["Location"]


def redis_required() -> bool:
    """CI sets this so a missing binary fails the build instead of skipping."""
    return os.getenv("TALEFORGE_REQUIRE_REDIS", "").strip().lower() in {"1", "true", "yes", "on"}


def test_the_redis_requirement_follows_the_environment(monkeypatch):
    monkeypatch.delenv("TALEFORGE_REQUIRE_REDIS", raising=False)
    assert redis_required() is False

    monkeypatch.setenv("TALEFORGE_REQUIRE_REDIS", "1")
    assert redis_required() is True

    monkeypatch.setenv("TALEFORGE_REQUIRE_REDIS", "off")
    assert redis_required() is False


@pytest.fixture()
def redis_server():
    """A real redis-server on a free port; a hard failure where CI requires it."""
    binary = shutil.which("redis-server")
    if binary is None:
        message = "redis-server is not installed in this environment"
        if redis_required():
            pytest.fail(f"{message}, and TALEFORGE_REQUIRE_REDIS demands it")
        pytest.skip(message)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    process = subprocess.Popen(
        [binary, "--port", str(port), "--save", "", "--appendonly", "no", "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        import redis

        client = redis.Redis(host="127.0.0.1", port=port, decode_responses=True, socket_connect_timeout=1)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                client.ping()
                break
            except Exception:
                time.sleep(0.05)
        else:  # pragma: no cover - a server that never answers is an environment fault
            pytest.fail("redis-server did not start")
        client.flushdb()
        yield client
    finally:
        process.terminate()
        process.wait(timeout=10)


class BrokenStore:
    """Answers like a Redis client after the server went away."""

    def __init__(self) -> None:
        self.calls = 0

    def now(self) -> float:
        self.calls += 1
        raise ConnectionError("connection refused")

    def recent(self, key: str, cutoff: float) -> list[float]:
        self.calls += 1
        raise ConnectionError("connection refused")

    def add(self, key: str, stamp: float, cutoff: float, ttl: float) -> list[float]:
        self.calls += 1
        raise ConnectionError("connection refused")

    def clear(self, key: str) -> None:
        self.calls += 1
        raise ConnectionError("connection refused")

    def clear_all(self) -> None:
        self.calls += 1
        raise ConnectionError("connection refused")


def test_a_dead_redis_degrades_to_memory_instead_of_removing_the_limit():
    warnings: list[str] = []
    broken = BrokenStore()
    store = ResilientStore(broken, MemoryStore(), on_error=lambda error: warnings.append(str(error)))
    throttle = LoginThrottle(max_attempts=2, window_seconds=60, store=store)

    for _ in range(2):
        throttle.record_failure("10.0.0.9")

    assert throttle.retry_after("10.0.0.9") > 0
    assert warnings == ["connection refused"]
    assert store._degraded is True
    assert broken.calls == 1, "the broken store is not retried after the first failure"


def test_two_workers_share_one_window_through_redis(redis_server):
    worker_a = LoginThrottle(max_attempts=3, window_seconds=60, store=RedisStore(redis_server, prefix="test-login:"))
    worker_b = LoginThrottle(max_attempts=3, window_seconds=60, store=RedisStore(redis_server, prefix="test-login:"))

    worker_a.record_failure("10.1.1.1")
    worker_a.record_failure("10.1.1.1")
    assert worker_b.retry_after("10.1.1.1") == 0

    worker_b.record_failure("10.1.1.1")
    assert worker_b.retry_after("10.1.1.1") > 0
    assert worker_a.retry_after("10.1.1.1") > 0, "the third attempt is refused by both workers"


def test_redis_window_expires_and_the_key_carries_a_ttl(redis_server):
    throttle = LoginThrottle(
        max_attempts=1, window_seconds=1, store=RedisStore(redis_server, prefix="test-login:")
    )

    throttle.record_failure("10.2.2.2")
    assert throttle.retry_after("10.2.2.2") > 0
    assert 0 < int(redis_server.ttl("test-login:10.2.2.2")) <= 3

    time.sleep(1.2)
    assert throttle.retry_after("10.2.2.2") == 0

    throttle.record_failure("10.2.2.2")
    throttle.reset("10.2.2.2")
    assert redis_server.exists("test-login:10.2.2.2") == 0


def test_build_login_throttle_writes_the_window_to_redis(redis_server):
    throttle = build_login_throttle(redis_server, max_attempts=1, window_seconds=60)

    throttle.record_failure("10.3.3.3")

    assert redis_server.exists("taleforge:login:10.3.3.3") == 1
    assert throttle.retry_after("10.3.3.3") > 0
    throttle.reset("10.3.3.3")
    assert redis_server.exists("taleforge:login:10.3.3.3") == 0


def test_reset_without_a_key_clears_every_window_in_redis(redis_server):
    throttle = build_login_throttle(redis_server, max_attempts=1, window_seconds=60)
    throttle.record_failure("10.5.5.5")
    throttle.record_failure("10.6.6.6")
    assert redis_server.exists("taleforge:login:10.5.5.5") == 1

    throttle.reset()

    assert redis_server.exists("taleforge:login:10.5.5.5") == 0
    assert redis_server.exists("taleforge:login:10.6.6.6") == 0
    assert throttle.retry_after("10.5.5.5") == 0


def test_build_login_throttle_without_redis_is_process_memory():
    throttle = build_login_throttle(None, max_attempts=1, window_seconds=60)

    throttle.record_failure("10.4.4.4")

    assert throttle.retry_after("10.4.4.4") > 0
    assert isinstance(throttle.store, MemoryStore)
