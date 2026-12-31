"""Local development server."""
from __future__ import annotations

import os

from app import create_app
from app.config import CONFIG_MAP

_APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
app = create_app(CONFIG_MAP["production"] if _APP_ENV in {"production", "prod"} else CONFIG_MAP["development"])

if __name__ == "__main__":
    app.run(
        debug=app.config.get("DEBUG", True),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        threaded=True,
        use_reloader=False,
    )
