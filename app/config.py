"""All configuration comes from environment variables (12-factor style).

Nothing secret lives in the code or in git: production values are set in the
host's dashboard, local values in an untracked .env file (see .env.example).
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _normalise_db_url(url: str) -> str:
    # Neon / Render hand out "postgres://" or "postgresql://" URLs; SQLAlchemy
    # needs the driver named explicitly to use psycopg 3.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _normalise_db_url(os.getenv("DATABASE_URL", "sqlite:///./dev.db"))
COOKIE_SECURE = _bool("COOKIE_SECURE", False)
SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "12"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local")
S3_ENDPOINT_URL = os.getenv("S3_ENDPOINT_URL") or None
S3_REGION = os.getenv("S3_REGION") or None
S3_BUCKET = os.getenv("S3_BUCKET", "")
S3_ACCESS_KEY_ID = os.getenv("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.getenv("S3_SECRET_ACCESS_KEY", "")
SIGNED_URL_TTL_SECONDS = int(os.getenv("SIGNED_URL_TTL_SECONDS", "300"))
LOCAL_STORAGE_DIR = os.getenv("LOCAL_STORAGE_DIR", "./local_storage")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # brief: max 5 MB
SESSION_COOKIE_NAME = "po_session"
