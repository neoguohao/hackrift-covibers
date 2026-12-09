from pathlib import Path

import pytest
from flask.testing import FlaskClient

from app import config, create_app


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep offline tests independent of local and hosted credentials."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    monkeypatch.setenv("FLASK_SKIP_DOTENV", "1")
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "FLASK_SECRET_KEY",
                 "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "GEMINI_MODELS",
                 "RECOGNITION_MODE", "ALLOW_PHOTO_UPLOADS"):
        monkeypatch.delenv(name, raising=False)
    return env_file


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    app = create_app()
    app.instance_path = str(tmp_path / "instance")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-key")
    return app.test_client()
