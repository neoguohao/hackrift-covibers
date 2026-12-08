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
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "FLASK_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    return env_file


@pytest.fixture
def client() -> FlaskClient:
    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()
