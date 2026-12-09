from contextlib import closing
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import time

import httpx
import pytest
from flask import g, session
from PIL import Image

from app import supabase_client
from app.auth.session_store import get_snap_draft, start_session
from app.wastematch import ai


SAMPLE = Path(__file__).resolve().parents[1] / "app/static/images/kitchen-produce.jpg"


@pytest.fixture(autouse=True)
def offline_provider(client, monkeypatch):
    calls = []
    client.application.config.update(
        SUPABASE_URL="https://project.example.test",
        SUPABASE_PUBLISHABLE_KEY="sb_publishable_offline_fixture",
    )

    def respond(request):
        assert request.url.path == "/auth/v1/user"
        assert request.headers["Authorization"] in ("Bearer offline-user", "Bearer revoked-user")
        calls.append(request)
        if request.headers["Authorization"] == "Bearer revoked-user":
            return httpx.Response(401, json={"message": "invalid token"})
        return httpx.Response(200, json={
            "id": "offline-id", "email": "person@example.test", "aud": "authenticated",
            "app_metadata": {}, "user_metadata": {}, "created_at": "2026-01-01T00:00:00Z",
        })

    def get_client():
        if "supabase_http" not in g:
            g.supabase_http = httpx.Client(transport=httpx.MockTransport(respond))
        return g.supabase_http

    def no_gemini(*args, **kwargs):
        pytest.fail("Snap tests must never contact Gemini")

    monkeypatch.setattr(supabase_client, "_get_http_client", get_client)
    monkeypatch.setattr(ai.genai, "Client", no_gemini)
    return calls


def register_session(client, token="offline-user", offset=3600):
    with client.application.test_request_context():
        start_session(token, int(time.time()) + offset)
        sid = session["sid"]
    with client.session_transaction() as state:
        state["sid"] = sid


def csrf(client, path):
    page = client.get(path)
    assert page.status_code == 200
    return re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()


def enter_demo(client):
    assert client.post("/demo", data={"csrf_token": csrf(client, "/")}).location == "/demo"


def post_snap(client, *, weight="2.5", source="sample", photo=None, token=None, **fields):
    data = {
        "csrf_token": csrf(client, "/snap") if token is None else token,
        "photo_source": source, "weight_kg": weight, **fields,
    }
    if photo is not None:
        data["photo"] = (BytesIO(photo), "waste.dat", "application/octet-stream")
    return client.post("/snap", data=data, content_type="multipart/form-data")


def png():
    stream = BytesIO()
    Image.new("RGB", (4, 4)).save(stream, format="PNG")
    return stream.getvalue()


def test_anonymous_cannot_access_snap(client, offline_provider):
    assert client.get("/snap").location == "/login"
    assert client.post("/snap", data={"csrf_token": csrf(client, "/login")}).location == "/login"
    assert not offline_provider


@pytest.mark.parametrize(("token", "offset"), [("offline-user", -1), ("revoked-user", 3600)])
def test_invalid_sessions_cannot_submit(client, token, offset):
    csrf_token = csrf(client, "/")
    register_session(client, token=token, offset=offset)
    assert post_snap(client, token=csrf_token).location == "/login"
    assert client.get("/snap").location == "/login"


def test_registered_access_and_valid_upload_uses_recognition(client, offline_provider):
    register_session(client)
    assert b'href="/snap"' in client.get("/account").data
    assert b'type="file"' in client.get("/snap").data

    response = post_snap(client, source="upload", photo=SAMPLE.read_bytes())
    assert (response.status_code, response.location) == (303, "/snap")
    assert b"Simulated demo result" in client.get("/snap").data
    assert offline_provider
    with client.get("/snap") as page:
        assert b"Saved 2.5 kg" in page.data
        assert page.headers["Cache-Control"] == "no-store"
    with client:
        client.get("/snap")
        draft = get_snap_draft()
        assert draft.weight_kg == 2.5
        assert draft.recognition["waste_type"] == "fruit_veg"
        assert draft.recognition["source"] == "mock"


def test_demo_access_is_fixture_only_even_with_gemini_enabled(client, offline_provider):
    client.application.config.update(RECOGNITION_MODE="gemini", GEMINI_API_KEY="offline-fixture")
    enter_demo(client)
    assert b'href="/snap"' in client.get("/demo").data
    assert b'type="file"' not in client.get("/snap").data
    for source in ("upload", "sample"):
        assert post_snap(client, source=source, photo=png()).status_code == 400
    assert post_snap(client, source="../../private.jpg").status_code == 400
    assert post_snap(client).status_code == 303
    assert b"Simulated demo result" in client.get("/snap").data
    assert not offline_provider


@pytest.mark.parametrize("weight", ["", "abc", "0", "-1", "NaN", "inf", "1e9999", "1000.01"])
def test_weight_validation(client, weight):
    enter_demo(client)
    response = post_snap(client, weight=weight)
    assert response.status_code == 400
    assert b'role="alert"' in response.data and b"weight" in response.data
    assert b"Saved" not in client.get("/snap").data


@pytest.mark.parametrize(("data", "status"), [
    (None, 400), (b"", 400), (b"not an image", 400),
    (b"x" * (ai.MAX_IMAGE_BYTES + 1), 400),
    (b"x" * (ai.MAX_IMAGE_BYTES + 64 * 1024), 413),
])
def test_image_validation_and_route_request_limit(client, data, status):
    register_session(client)
    response = post_snap(client, source="upload", photo=data)
    assert response.status_code == status
    assert b'role="alert"' in response.data
    assert b"Saved" not in client.get("/snap").data


def test_post_rejects_missing_or_invalid_csrf(client):
    enter_demo(client)
    for token in ("", "incorrect"):
        assert post_snap(client, token=token).status_code == 400
    assert b"Saved" not in client.get("/snap").data


def test_drafts_are_isolated_and_logout_deletes_the_owners_draft(client):
    guest = client.application.test_client()
    register_session(client)
    enter_demo(guest)
    assert post_snap(client, weight="7").status_code == 303
    assert b"Saved" not in guest.get("/snap").data
    assert post_snap(guest, weight="11").status_code == 303
    assert post_snap(guest, weight="13").status_code == 303
    assert b"Saved 13.0 kg" in guest.get("/snap").data
    assert b"Saved 7.0 kg" in client.get("/snap").data
    assert guest.post("/logout", data={"csrf_token": csrf(guest, "/snap")}).location == "/"
    assert guest.get("/snap").location == "/login"
    assert b"Saved 7.0 kg" in client.get("/snap").data
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT weight_kg FROM snap_drafts").fetchall() == [(7.0,)]


def test_registered_sample_and_unavailable_result(client):
    register_session(client)
    assert post_snap(client, weight="1000").status_code == 303
    assert b"Simulated demo result" in client.get("/snap").data
    assert post_snap(client, source="upload", photo=png()).status_code == 303
    page = client.get("/snap")
    assert b"Recognition unavailable" in page.data and b"Saved 2.5 kg" in page.data


def test_auth_request_limit_remains_64_kib(client):
    response = client.post("/login", data={
        "csrf_token": csrf(client, "/login"),
        "padding": "x" * (64 * 1024),
    }, content_type="multipart/form-data")
    assert response.status_code == 413
