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
from app.auth.session_store import SnapDraft, get_snap_draft, save_snap_draft, start_session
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
    assert (response.status_code, response.location) == (303, "/snap/results")
    assert b"Simulated demo result" in client.get("/snap/results").data
    assert offline_provider
    with client.get("/snap/results") as page:
        assert b"2.5 kg" in page.data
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
    assert b"Simulated demo result" in client.get("/snap/results").data
    assert not offline_provider


@pytest.mark.parametrize("weight", ["", "abc", "0", "-1", "NaN", "inf", "1e9999", "1000.01"])
def test_weight_validation(client, weight):
    enter_demo(client)
    response = post_snap(client, weight=weight)
    assert response.status_code == 400
    assert b'role="alert"' in response.data and b"weight" in response.data
    assert b"no result in this session" in client.get("/snap/results").data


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
    assert b"no result in this session" in client.get("/snap/results").data


def test_post_rejects_missing_or_invalid_csrf(client):
    enter_demo(client)
    for token in ("", "incorrect"):
        assert post_snap(client, token=token).status_code == 400
    assert b"no result in this session" in client.get("/snap/results").data


def test_drafts_are_isolated_and_logout_deletes_the_owners_draft(client):
    guest = client.application.test_client()
    register_session(client)
    enter_demo(guest)
    assert post_snap(client, weight="7").status_code == 303
    assert b"no result in this session" in guest.get("/snap/results").data
    assert post_snap(guest, weight="11").status_code == 303
    assert post_snap(guest, weight="13").status_code == 303
    assert b"13.0 kg" in guest.get("/snap/results").data
    assert b"7.0 kg" in client.get("/snap/results").data
    assert guest.post("/logout", data={"csrf_token": csrf(guest, "/snap")}).location == "/"
    assert guest.get("/snap").location == "/login"
    assert b"7.0 kg" in client.get("/snap/results").data
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT weight_kg FROM snap_drafts").fetchall() == [(7.0,)]


def test_registered_sample_and_unavailable_result(client):
    register_session(client)
    assert post_snap(client, weight="1000").status_code == 303
    assert b"Simulated demo result" in client.get("/snap/results").data
    assert post_snap(client, source="upload", photo=png()).status_code == 303
    page = client.get("/snap/results")
    assert b"Recognition unavailable" in page.data and b"2.5 kg" in page.data


def test_auth_request_limit_remains_64_kib(client):
    response = client.post("/login", data={
        "csrf_token": csrf(client, "/login"),
        "padding": "x" * (64 * 1024),
    }, content_type="multipart/form-data")
    assert response.status_code == 413


def test_results_access_missing_and_expired(client):
    assert client.get("/snap/results").location == "/login"
    assert client.post("/snap/results").location == "/login"
    register_session(client)
    assert b"no result in this session" in client.get("/snap/results").data
    assert post_snap(client).location == "/snap/results"
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE sessions SET expires = 0")
    assert client.get("/snap/results").location == "/login"


@pytest.mark.parametrize(("contaminants", "assessment"), [
    ([], b"No contamination indicated"),
    (["<script>foil</script>"], b"Potential contamination detected"),
])
def test_gemini_result_safe_rendering_and_refresh(client, monkeypatch, contaminants, assessment):
    calls = []
    recognition = {"source": "gemini", "ai_ok": True, "waste_type": "bread",
                   "clean_enough": not contaminants, "contaminants": contaminants,
                   "tip": "<img src=x onerror=alert(1)>"}

    def recognise(image):
        calls.append(image)
        return recognition

    monkeypatch.setattr(ai, "analyse_photo", recognise)
    register_session(client)
    assert post_snap(client, source="upload", photo=png()).location == "/snap/results"
    for _ in range(2):
        page = client.get("/snap/results")
        assert b"Gemini recognition" in page.data and b"Bread" in page.data
        assert assessment in page.data
        assert b"&lt;img src=x onerror=alert(1)&gt;" in page.data and b"<img src=x onerror" not in page.data
        if contaminants:
            assert b"&lt;script&gt;foil&lt;/script&gt;" in page.data
    assert len(calls) == 1


@pytest.mark.parametrize(("source", "contaminants"), [
    ("unavailable", []), ("gemini", ["foil"]), ("gemini", None),
])
def test_manual_category_keeps_original_assessment(client, source, contaminants):
    register_session(client)
    recognition = {"source": source, "ai_ok": source == "gemini",
                   "waste_type": "bread" if source == "gemini" else "unknown",
                   "clean_enough": True, "contaminants": contaminants, "tip": "Inspect the sample."}
    with client:
        client.get("/snap")
        assert save_snap_draft(SnapDraft(1.5, recognition))
    token = csrf(client, "/snap/results")
    for invalid in ("unknown", "invented", ""):
        assert client.post("/snap/results", data={"category": invalid, "csrf_token": token}).status_code == 400
    assert client.post("/snap/results", data={"category": "okara"}).status_code == 400
    assert client.post("/snap/results", data={"category": "okara", "csrf_token": "wrong"}).status_code == 400
    assert client.post("/snap/results", data={"category": "okara", "csrf_token": token}).location == "/snap/results"
    with client:
        response = client.get("/snap/results")
        assert b"Selected manually: <strong>Okara</strong>" in response.data
        assert b"No contamination indicated" not in response.data
        assert get_snap_draft() == SnapDraft(1.5, recognition, "okara")


def test_demo_retake_requires_fresh_selection_and_resets_manual_category(client):
    enter_demo(client)
    assert post_snap(client).location == "/snap/results"
    assert client.post("/snap/results", data={
        "category": "bread", "csrf_token": csrf(client, "/snap/results"),
    }).location == "/snap/results"
    assert b'href="/snap">Retake or replace photo' in client.get("/snap/results").data
    assert b'name="photo_source" value="sample" required' in client.get("/snap").data
    assert post_snap(client, source="").status_code == 400
    assert b"Selected manually" in client.get("/snap/results").data
    assert post_snap(client, weight="3").location == "/snap/results"
    page = client.get("/snap/results")
    assert b"3.0 kg" in page.data and b"Simulated demo result" in page.data
    assert b"Selected manually" not in page.data
