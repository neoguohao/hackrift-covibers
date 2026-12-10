from pathlib import Path

import httpx
import pytest
from flask import Flask

from app import create_app, supabase_client

PROJECT_URL = "https://project.example.test"
SAMPLE_KEY = "sb_publishable_offline_fixture"
SAMPLE_SECRET = "offline-flask-fixture"


@pytest.fixture
def local_settings(isolated_env: Path) -> None:
    isolated_env.write_text(
        f"SUPABASE_URL={PROJECT_URL}\n"
        f"SUPABASE_PUBLISHABLE_KEY={SAMPLE_KEY}\n"
        f"FLASK_SECRET_KEY={SAMPLE_SECRET}\n",
        encoding="utf-8",
    )


@pytest.fixture
def configured_app(local_settings: None) -> Flask:
    return create_app()


def test_loads_local_configuration_and_prefers_process_environment(
    local_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://override.example.test")

    app = create_app()

    assert app.config["SUPABASE_URL"] == "https://override.example.test"
    assert app.config["SUPABASE_PUBLISHABLE_KEY"] == SAMPLE_KEY
    assert app.secret_key == SAMPLE_SECRET


def test_missing_configuration_leaves_public_pages_available() -> None:
    app = create_app()

    home = app.test_client().get("/")
    assert home.status_code == 200
    assert b"Try Demo" not in home.data
    result = app.test_cli_runner().invoke(args=["check-supabase"])
    assert result.exit_code == 1
    assert "Set SUPABASE_URL" in result.output


def test_clients_are_isolated_and_transport_closes(configured_app: Flask) -> None:
    with configured_app.app_context():
        first = supabase_client.get_supabase()
        transport = supabase_client._get_http_client()
        assert first is supabase_client.get_supabase()
        assert first.auth.get_session() is None

    assert transport.is_closed
    with configured_app.app_context():
        assert supabase_client.get_supabase() is not first
        assert supabase_client._get_http_client() is not transport


@pytest.mark.parametrize("status", [200, 401])
def test_health_check_is_read_only_and_sanitized(
    configured_app: Flask, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, text="response body must stay out of the output")

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(supabase_client, "_get_http_client", lambda: transport)
        result = configured_app.test_cli_runner().invoke(args=["check-supabase"])

    assert result.exit_code == (0 if status == 200 else 1)
    assert f"HTTP {status}" in result.output
    assert SAMPLE_KEY not in result.output
    assert SAMPLE_SECRET not in result.output
    assert "response body" not in result.output
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == f"{PROJECT_URL}/auth/v1/health"
    assert request.headers["apikey"] == SAMPLE_KEY
    assert "authorization" not in request.headers
    assert not request.content
