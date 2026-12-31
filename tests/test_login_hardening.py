"""The shared studio PIN must resist brute force and session fixation."""
from __future__ import annotations

import pytest

from app import create_app
from app.config import TestingConfig
from app.routes.studio_routes import _LOGIN_THROTTLE
from app.services.login_throttle import LoginThrottle

PIN = "24681357"


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clean_throttle():
    _LOGIN_THROTTLE.reset()
    yield
    _LOGIN_THROTTLE.reset()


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

    assert len(throttle._failures) <= 16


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
