"""X-Forwarded-For must not let a client choose its own throttle bucket.

The PIN throttle keys on ``request.remote_addr``. Behind a reverse proxy that
address is the proxy unless the deployment says how many proxies to trust, and
trusting the header blindly would let an attacker reset the counter by inventing
a new address on every attempt.
"""
from __future__ import annotations

import pytest

from app import create_app
from app.config import TestingConfig

PIN = "24681357"


def _app(tmp_path, hops: int):
    class _Config(TestingConfig):
        TALEFORGE_ACCESS_PIN = PIN
        TRUSTED_PROXY_HOPS = hops
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")
        OUTPUT_DIR = str(tmp_path / "output")
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'proxy.db'}"

    return create_app(_Config)


def _fail_login(client, forwarded_for: str):
    return client.post(
        "/studio/login",
        data={"pin": "00000000", "next": "/studio/dashboard"},
        headers={"X-Forwarded-For": forwarded_for},
    )


def test_a_spoofed_forwarded_for_does_not_reset_the_throttle(tmp_path):
    """Default (0 trusted hops): the header is ignored, so the counter holds."""
    app = _app(tmp_path, hops=0)
    client = app.test_client()

    codes = [_fail_login(client, f"203.0.113.{index}").status_code for index in range(6)]

    # Five attempts are allowed, the sixth is refused, whichever address the
    # client claims in the header.
    assert codes == [200, 200, 200, 200, 200, 429], codes


def test_trusted_hops_make_the_last_proxy_hop_the_client(tmp_path):
    """With one trusted proxy, two real clients get two separate windows."""
    app = _app(tmp_path, hops=1)
    client = app.test_client()

    first = [_fail_login(client, "198.51.100.7").status_code for _ in range(6)]
    second = _fail_login(client, "198.51.100.8").status_code

    assert 429 in first
    assert second == 200


def test_trusted_hops_ignore_a_prepended_address(tmp_path):
    """Only the hop appended by the trusted proxy counts, not the client's claim."""
    app = _app(tmp_path, hops=1)
    client = app.test_client()

    codes = [_fail_login(client, f"10.0.0.{index}, 198.51.100.9").status_code for index in range(6)]

    assert 429 in codes, codes


@pytest.mark.parametrize("hops", [0, 1, 2])
def test_the_configured_hop_count_is_applied(tmp_path, hops):
    app = _app(tmp_path, hops=hops)

    assert app.wsgi_app.x_for == hops
