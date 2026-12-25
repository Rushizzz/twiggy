"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
_ENV_FILE = BASE_DIR / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE)

DATA_DIR = BASE_DIR / "data"

def _default_db_path() -> Path:
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url.startswith("sqlite:///"):
        return Path(db_url.removeprefix("sqlite:///"))
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return Path("/tmp/twiggy.db")
    return BASE_DIR / "twiggy.db"

DB_PATH: Path = _default_db_path()

def _default_jwt_secret() -> str:
    env_secret = os.getenv("JWT_SECRET", "").strip()
    if env_secret:
        return env_secret
    # Derive a deterministic secret across serverless cold starts if JWT_SECRET wasn't explicitly set
    seed = os.getenv("GEMINI_API_KEY") or os.getenv("VERCEL_PROJECT_ID") or "twiggy-dev-local-secret"
    import hashlib
    return hashlib.sha256(f"twiggy-jwt-v1:{seed}".encode("utf-8")).hexdigest()


JWT_SECRET: str = _default_jwt_secret()
JWT_ALGORITHM = "HS256"
JWT_TTL_HOURS = int(os.getenv("JWT_TTL_HOURS", "168"))

GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
OPENAI_COMPAT_API_KEY: str = os.getenv("OPENAI_COMPAT_API_KEY", "").strip()
OPENAI_COMPAT_BASE_URL: str = os.getenv("OPENAI_COMPAT_BASE_URL", "https://api.groq.com/openai/v1").strip()
OPENAI_COMPAT_MODEL: str = os.getenv("OPENAI_COMPAT_MODEL", "llama-3.3-70b-versatile").strip()

SEED_DEMO_USERS: bool = os.getenv("SEED_DEMO_USERS", "true").lower() in ("1", "true", "yes")

HIGH_VALUE_THRESHOLD_INR: int = 2000
CONFIRMATION_TTL_SECONDS: int = 300

CITY_DEFAULTS: dict[str, dict[str, object]] = {
    "Bengaluru": {"lat": 12.96801, "lng": 77.58710, "address": "100 Feet Road, Indiranagar, Bengaluru 560038"},
    "Mumbai": {"lat": 19.05897, "lng": 72.87822, "address": "Bandra Kurla Complex, Bandra East, Mumbai 400051"},
    "Delhi": {"lat": 28.62248, "lng": 77.21457, "address": "Outer Circle, Connaught Place, New Delhi 110001"},
    "Hyderabad": {"lat": 17.38923, "lng": 78.48036, "address": "Road No. 12, Banjara Hills, Hyderabad 500034"},
    "Chennai": {"lat": 13.06893, "lng": 80.27467, "address": "Khader Nawaz Khan Road, Nungambakkam, Chennai 600006"},
    "Pune": {"lat": 18.51159, "lng": 73.87447, "address": "Lane 7, Koregaon Park, Pune 411001"},
}

SUPPORTED_CITIES = list(CITY_DEFAULTS.keys())
