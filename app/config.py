import os
from pathlib import Path

from dotenv import dotenv_values
from flask import Flask

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_configuration(app: Flask) -> None:
    """Load local settings and give process environment variables precedence."""
    local = dotenv_values(ENV_FILE, encoding="utf-8-sig", interpolate=False)
    app.config.from_mapping(
        SESSION_COOKIE_SECURE=os.environ.get("RENDER") == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=64 * 1024,
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY", local.get("FLASK_SECRET_KEY")),
        SUPABASE_URL=os.environ.get("SUPABASE_URL", local.get("SUPABASE_URL")),
        SUPABASE_PUBLISHABLE_KEY=os.environ.get(
            "SUPABASE_PUBLISHABLE_KEY", local.get("SUPABASE_PUBLISHABLE_KEY")
        ),
    )
