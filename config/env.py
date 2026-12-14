"""Reads .env early, so DJANGO_SETTINGS_MODULE and other values are known before Django starts."""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env()


def read_dotenv() -> None:
    """Load BASE_DIR/.env if it exists. Values already in the environment win."""
    dotenv = BASE_DIR / ".env"
    if dotenv.exists():
        environ.Env.read_env(dotenv)
