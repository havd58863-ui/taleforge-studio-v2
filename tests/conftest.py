"""Shared test setup."""

import uuid

import pytest


@pytest.fixture(autouse=True)
def _isolated_login_throttle(request, monkeypatch):
    """Give every test its own Redis window.

    The PIN throttle counts per client address in a shared store, so without a
    namespace one test that deliberately exhausts the limit blocks every later
    test that signs in from the same address.
    """
    monkeypatch.setenv("STUDIO_LOGIN_THROTTLE_PREFIX", f"taleforge:test:{request.node.name}:{uuid.uuid4().hex}:")
