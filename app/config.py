"""Configuration for TaleForge Studio."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default)


def strict_production_enabled() -> bool:
    """Production defaults to strict mode; an explicit env var always wins."""
    value = os.getenv("STRICT_PRODUCTION")
    if value is not None:
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return os.getenv("APP_ENV", "development").strip().lower() in {"production", "prod"}


class Config:
    # --- Core ---
    APP_NAME = _env("APP_NAME", "TaleForge Studio")
    APP_ENV = _env("APP_ENV", "development")
    SECRET_KEY = _env("SECRET_KEY", "dev-secret-key")
    PORT = int(_env("PORT", "5000"))
    JSON_SORT_KEYS = False
    MAX_CONTENT_LENGTH = 64 * 1024 * 1024  # 64 MB upload cap
    # Tailscale encrypts the transport (WireGuard), so HTTP on a tailnet IP is
    # still private. Set SESSION_COOKIE_SECURE=1 only for public HTTPS.
    SESSION_COOKIE_SECURE = _env("SESSION_COOKIE_SECURE", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    TALEFORGE_ACCESS_PIN = _env("TALEFORGE_ACCESS_PIN", "").strip()
    # Number of reverse proxies that may be trusted to append X-Forwarded-For.
    # 0 keeps request.remote_addr as the peer address, so a client cannot choose
    # its own rate-limit key by sending the header.
    TRUSTED_PROXY_HOPS = int(_env("TRUSTED_PROXY_HOPS", "0") or 0)
    STUDIO_DIR = _env("STUDIO_DIR", str(BASE_DIR / "output" / "studio"))
    STUDIO_JOB_DIR = _env("STUDIO_JOB_DIR", str(BASE_DIR / "output" / "studio_jobs"))
    STUDIO_BACKUP_DIR = _env("STUDIO_BACKUP_DIR", "")
    STUDIO_DEMO_JOBS = _env("STUDIO_DEMO_JOBS", "0")

    # --- Database ---
    SQLALCHEMY_DATABASE_URI = _env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'taleforge.db'}")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # --- Redis ---
    REDIS_URL = _env("REDIS_URL", "redis://localhost:6379/0")

    # --- MinIO / S3 ---
    MINIO_ENDPOINT = _env("MINIO_ENDPOINT", "")
    MINIO_ACCESS_KEY = _env("MINIO_ACCESS_KEY", "")
    MINIO_SECRET_KEY = _env("MINIO_SECRET_KEY", "")
    MINIO_BUCKET = _env("MINIO_BUCKET", "taleforge")

    # --- Kaggle research integration ---
    KAGGLE_USERNAME = _env("KAGGLE_USERNAME", "")
    KAGGLE_KEY = _env("KAGGLE_KEY", "")
    KAGGLE_DATASET_PATH = _env("KAGGLE_DATASET_PATH", str(BASE_DIR / "secure_data" / "datasets"))

    # --- Vector search ---
    EMBEDDING_MODEL = _env("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
    VECTOR_DB_PATH = _env("VECTOR_DB_PATH", str(BASE_DIR / "vector_store" / "faiss.index"))
    VECTOR_METADATA_PATH = _env("VECTOR_METADATA_PATH", str(BASE_DIR / "vector_store" / "metadata.json"))

    # --- Private content ---
    PRIVATE_DATA_DIR = _env("PRIVATE_DATA_DIR", str(BASE_DIR / "secure_data"))
    LORA_DIR = _env("LORA_DIR", str(BASE_DIR / "secure_data" / "loras"))
    REFERENCE_DIR = _env("REFERENCE_DIR", str(BASE_DIR / "secure_data" / "references"))
    DATASET_DIR = _env("DATASET_DIR", str(BASE_DIR / "secure_data" / "datasets"))
    GENERATED_DIR = _env("GENERATED_DIR", str(BASE_DIR / "secure_data" / "generated"))

    # --- Output ---
    OUTPUT_DIR = _env("OUTPUT_DIR", str(BASE_DIR / "output"))

    # Product language scope: English, German, Spanish (see language_policy.py)
    OUTPUT_LANGUAGES = _env("OUTPUT_LANGUAGES", "en,de,es")
    ALLOW_EXTRA_LANGUAGES = _env("ALLOW_EXTRA_LANGUAGES", "0")

    # --- Production writer policy ---
    STRICT_PRODUCTION = strict_production_enabled()
    LLM_NUM_CTX = int(_env("LLM_NUM_CTX", "16384"))
    LLM_TOP_P = float(_env("LLM_TOP_P", "0.95"))
    LLM_TOP_K = int(_env("LLM_TOP_K", "64"))
    LLM_TEMPERATURE = float(_env("LLM_TEMPERATURE", "1.0"))
    LLM_THINK = _env("LLM_THINK", "").strip()


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    APP_ENV = "production"
    DEBUG = False
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"


class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False


CONFIG_MAP = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}

app_config = DevelopmentConfig()
