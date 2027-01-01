"""Production WSGI entrypoint (used by gunicorn in Docker)."""
from __future__ import annotations

import os

from app import create_app
from app.config import CONFIG_MAP

_APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
_CONFIG = CONFIG_MAP["production"] if _APP_ENV in {"production", "prod"} else CONFIG_MAP["development"]

app = create_app(_CONFIG)
