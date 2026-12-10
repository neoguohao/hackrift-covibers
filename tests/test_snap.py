from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from importlib import import_module
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from threading import Event
import time
from types import SimpleNamespace

import httpx
import pytest
from flask import g, session
from PIL import Image

from app import supabase_client
from app.auth.session_store import SnapDraft, get_snap_draft, get_snap_write_state, save_snap_draft, start_session
from app.wastematch import ai
from app.wastematch.pooling import sample_pool


SAMPLE = Path(__file__).resolve().parents[1] / "app/static/images/kitchen-produce.jpg"


@pytest.fixture(autouse=True)
def offline_provider(client, monkeypatch):
    calls = []
    client.application.config.update(
        ALLOW_PHOTO_UPLOADS=True,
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
        expected = get_snap_write_state()
        assert expected is not None
        assert save_snap_draft(SnapDraft(1.5, recognition), expected) == "saved"
    token = csrf(client, "/snap/results")
    for invalid in ("unknown", "invented", ""):
        assert client.post("/snap/results", data={"category": invalid, "csrf_token": token}).status_code == 400
    assert client.post("/snap/results", data={"category": "okara"}).status_code == 400
    assert client.post("/snap/results", data={"category": "okara", "csrf_token": "wrong"}).status_code == 400
    needs_confirmation = source == "unavailable" or contaminants is None
    assert confirm_category(client, "okara", food_confirmed=needs_confirmation).location == "/snap/results"
    with client:
        response = client.get("/snap/results")
        assert b"Selected manually: <strong>Okara</strong>" in response.data
        assert b"No contamination indicated" not in response.data
        draft = get_snap_draft()
        assert draft.recognition == recognition and draft.weight_kg == 1.5
        assert draft.manual_category == "okara" and draft.food_confirmed == needs_confirmation


def test_demo_retake_requires_fresh_selection_and_resets_manual_category(client):
    enter_demo(client)
    assert post_snap(client).location == "/snap/results"
    assert confirm_category(client, "bread").location == "/snap/results"
    assert b'href="/snap">Retake or replace photo' in client.get("/snap/results").data
    assert b'name="photo_source" value="sample" required' in client.get("/snap").data
    assert post_snap(client, source="").status_code == 400
    assert b"Selected manually" in client.get("/snap/results").data
    assert post_snap(client, weight="3").location == "/snap/results"
    page = client.get("/snap/results")
    assert b"3.0 kg" in page.data and b"Simulated demo result" in page.data
    assert b"Selected manually" not in page.data


def seed_recognition(client, category, *, source="gemini", contaminants=(), weight=8.5):
    recognition = {
        "waste_type": category, "source": source, "ai_ok": source == "gemini",
        "tip": "Inspect the waste.", "contaminants": list(contaminants),
        "clean_enough": source != "unavailable" and not contaminants,
    }
    with client:
        client.get("/snap")
        expected = get_snap_write_state()
        assert expected is not None
        assert save_snap_draft(SnapDraft(weight, recognition), expected) == "saved"


def confirm_category(client, category, *, food_confirmed=True):
    page = client.get("/snap/results").data
    return client.post("/snap/results", data={
        "category": category,
        "csrf_token": re.search(rb'name="csrf_token" value="([^"]+)"', page)[1].decode(),
        "revision": re.search(rb'name="revision" value="([^"]*)"', page)[1].decode(),
        "food_confirmed": "yes" if food_confirmed else "",
    })


def test_match_rejects_anonymous_visitors_and_handles_missing_or_expired_drafts(client):
    assert client.get("/match").location == "/login"
    register_session(client)
    assert b"no waste result in this session" in client.get("/match").data
    seed_recognition(client, "coffee_grounds")
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE sessions SET expires = 0")
    assert client.get("/match").location == "/login"


def test_recognised_coffee_grounds_has_labelled_sample_match(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    results = client.get("/snap/results").data
    assert b"Confirm waste category" in results and b"Confirm category" in results
    assert b'href="/match">Find matching recyclers' in results
    assert b"Category for matching: <strong>Coffee grounds</strong>" in results
    page = client.get("/match")
    for text in (b"8.5 kg", b"Coffee grounds", b"A1 Environment Pte Ltd", b"Listed by NEA as accepting coffee grounds.",
                 b"Simulated minimum 90 kg", b"Simulated pickup fee S$85.00",
                 b"Gemini recognition", b"Demo data only", b"Collection suitability requires",
                 b'href="/pool">Explore collection pools'):
        assert text in page.data
    assert page.headers["Cache-Control"] == "no-store"
    assert client.post("/match").status_code == 405


def test_demo_fruit_and_vegetables_shows_category_match_and_stays_isolated(client):
    other = client.application.test_client()
    enter_demo(client)
    enter_demo(other)
    assert post_snap(client).location == "/snap/results"
    page = client.get("/match")
    for text in (b"Fruit and vegetables", b"Envcares Pte Ltd", b"Simulated demo result",
                 b"Your demo selections are temporary"):
        assert text in page.data
    assert b"A1 Environment" not in page.data
    assert b"no waste result in this session" in other.get("/match").data


@pytest.mark.parametrize(("category", "source", "contaminants", "assessment"), [
    ("unknown", "unavailable", (), b"Undetermined"),
    ("bread", "gemini", ("foil",), b"Potential contamination detected"),
])
def test_manual_override_keeps_original_contamination(client, category, source, contaminants, assessment):
    register_session(client)
    seed_recognition(client, category, source=source, contaminants=contaminants)
    if category == "unknown":
        assert b"Confirm that the photo shows food waste" in client.get("/match").data
        assert b"Find matching recyclers" not in client.get("/snap/results").data
    assert confirm_category(client, "coffee_grounds").location == "/snap/results"
    assert b"Category for matching: <strong>Coffee grounds</strong>" in client.get("/snap/results").data
    page = client.get("/match")
    assert b"Coffee grounds (user-provided, unverified)" in page.data
    assert b"A1 Environment" in page.data
    assert assessment in page.data
    assert (b"may not apply" in page.data) == (source == "gemini")
    assert b"No contamination indicated" not in page.data


def test_manual_non_coffee_category_drives_match(client):
    register_session(client)
    seed_recognition(client, "unknown", source="unavailable")
    assert confirm_category(client, "okara").location == "/snap/results"
    page = client.get("/match")
    assert b"Okara" in page.data and b"(user-provided, unverified)" in page.data
    assert b"Ento Industries Ltd" in page.data and b"Undetermined" in page.data


def test_match_provider_is_skipped_for_unsupported_categories_and_can_return_empty(client, monkeypatch):
    calls = []

    def empty(category):
        calls.append(category)
        return []

    monkeypatch.setattr("app.wastematch.snap.match_recyclers", empty)
    register_session(client)
    seed_recognition(client, "not_food")
    assert client.get("/match").location == "/snap/results"
    assert not calls
    seed_recognition(client, "bread")
    assert confirm_category(client, "coffee_grounds").location == "/snap/results"
    assert b"No recycler matches with valid terms" in client.get("/match").data
    assert calls == ["coffee_grounds"]


def test_pool_access_missing_and_expired_drafts(client):
    assert client.get("/pool").location == "/login"
    register_session(client)
    assert b"no waste result in this session" in client.get("/pool").data
    seed_recognition(client, "coffee_grounds")
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE sessions SET expires = 0")
    assert client.get("/pool").location == "/login"


def map_data(page):
    payload = re.search(rb'id="pool-map-data">(.*?)</script>', page.data, re.DOTALL)[1]
    return json.loads(payload)


def test_registered_pool_scenario_totals_and_navigation(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    assert b'href="/pool">Explore collection pools' in client.get("/match").data
    page = client.get("/pool?view=walkthrough")
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == "no-store"
    assert page.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert client.get("/match").headers["Referrer-Policy"] == "no-referrer"
    assert client.post("/pool").status_code == 400
    data = map_data(page)
    assert data["waste_type"] == "coffee_grounds"
    assert data["recycler"] == "A1 Environment"
    assert data["outlets"] == [row["name"] for row in data["outlet_details"]]
    assert data["total_kg"] == sum(row["kg"] for row in data["outlet_details"]) == 12
    assert data["min_load_kg"] == 10 and data["ready"]
    assert len({(row["lat"], row["lon"]) for row in data["outlet_details"]}) == 3
    for point in [data, *data["outlet_details"]]:
        assert 1.25 < point["lat"] < 1.5 and 103.6 < point["lon"] < 104.0
    for text in (b"Simulated collection scenario", b"No pickup has been arranged",
                 b"The recycler collects waste from each participating outlet in one shared trip.",
                 b"Map of sample outlets and pool area", b"<dt>Pool area</dt>",
                 b"Sample minimum met", b"Collection summary", b"12.0 kg", b"8.5 kg",
                 b'href="/analytics?view=walkthrough">View analytics'):
        assert text in page.data
    assert b"8.5" not in json.dumps(data).encode()


def test_demo_pool_uses_effective_category_and_isolates_session(client, offline_provider):
    other = client.application.test_client()
    enter_demo(client)
    enter_demo(other)
    assert post_snap(client).status_code == 303
    empty = client.get("/pool?view=walkthrough&waste_type=coffee_grounds")
    assert b"No sample collection scenario is available for fruit and vegetables" in empty.data
    assert b"leaflet" not in empty.data
    assert confirm_category(client, "coffee_grounds").status_code == 303
    page = client.get("/pool?view=walkthrough")
    assert b"Simulated collection scenario" in page.data
    assert map_data(page)["waste_type"] == "coffee_grounds"
    assert b"no waste result in this session" in other.get("/pool").data
    assert not offline_provider


@pytest.mark.parametrize(("category", "source", "contaminants", "assessment"), [
    ("bread", "gemini", ("foil",), b"potential contamination detected"),
    ("unknown", "unavailable", (), b"undetermined"),
])
def test_pool_readiness_applies_only_to_fixture(client, category, source, contaminants, assessment):
    register_session(client)
    seed_recognition(client, category, source=source, contaminants=contaminants)
    if category == "unknown":
        assert b"Confirm a waste category" in client.get("/pool").data
    assert confirm_category(client, "coffee_grounds").status_code == 303
    page = client.get("/pool?view=walkthrough")
    for text in (assessment, b"Sample minimum met", b"No collection eligibility has been confirmed"):
        assert text in page.data
    assert (b"original assessment may not apply" in page.data) == (source == "gemini")


def test_pool_escapes_rendered_data_and_json(client, monkeypatch):
    from app.wastematch import snap as routes

    register_session(client)
    seed_recognition(client, "coffee_grounds")
    unsafe = "</script><img src=x onerror=alert(1)>"
    scenario = sample_pool("coffee_grounds")
    scenario["location"] = unsafe
    monkeypatch.setattr(routes, "sample_pool", lambda _: scenario)
    page = client.get("/pool?view=walkthrough")
    assert map_data(page)["location"] == unsafe
    assert unsafe.encode() not in page.data
    assert b"&lt;/script&gt;" in page.data
    assert rb"\u003c/script\u003e" in page.data


def test_analytics_requires_active_session_and_draft(client):
    assert client.get("/analytics").location == "/login"
    register_session(client)
    assert b"no waste result in this session" in client.get("/analytics").data
    seed_recognition(client, "coffee_grounds")
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE sessions SET expires = 0")
    assert client.get("/analytics").location == "/login"


def test_analytics_matches_pool_and_uses_documented_costs(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    pool = client.get("/pool?view=walkthrough")
    assert b'href="/analytics?view=walkthrough">View analytics' in pool.data
    page = client.get("/analytics?view=walkthrough")
    expected = map_data(pool)
    payload = re.search(rb'id="analytics-data">(.*?)</script>', page.data, re.DOTALL)[1]
    assert json.loads(payload) == {
        "outlets": expected["outlets"], "quantities": [row["kg"] for row in expected["outlet_details"]],
        "costs": [255, 85],
    }
    for value in (b"Simulated data", b"12.0 kg", b"<dd>3</dd>", b"S$170.00",
                  b"illustrative S$85.00 fee per pickup", b"Potential waste diverted",
                  b"No waste was collected or recycled", b"The figures are listed above"):
        assert value in page.data
    assert b"8.5 kg" not in page.data
    assert page.headers["Cache-Control"] == "no-store"
    assert client.post("/analytics").status_code == 405


def test_demo_analytics_uses_manual_category_and_is_session_isolated(client, offline_provider):
    other = client.application.test_client()
    enter_demo(client)
    enter_demo(other)
    assert post_snap(client).status_code == 303
    empty = client.get("/analytics?view=walkthrough&category=coffee_grounds")
    assert b"No sample analytics are available for fruit and vegetables" in empty.data
    assert b"chart.umd" not in empty.data
    assert confirm_category(client, "coffee_grounds").location == "/snap/results"
    assert b"Simulated data" in client.get("/analytics").data
    assert b"no waste result in this session" in other.get("/analytics").data
    assert not offline_provider


def test_dashboard_chart_payload_escapes_outlet_names(client, monkeypatch):
    from app.wastematch import snap as routes

    register_session(client)
    seed_recognition(client, "coffee_grounds")
    sample = sample_pool("coffee_grounds")
    unsafe = "</script><img src=x onerror=alert(1)>"
    sample["outlet_details"] = ({**sample["outlet_details"][0], "name": unsafe}, *sample["outlet_details"][1:])
    monkeypatch.setattr(routes, "sample_pool", lambda _: sample)
    page = client.get("/analytics?view=walkthrough")
    assert unsafe.encode() not in page.data
    assert b"&lt;/script&gt;" in page.data
    assert rb"\u003c/script\u003e" in page.data


@pytest.mark.parametrize("category", [
    "coffee_grounds", "bread", "okara", "spent_grain", "fruit_veg", "cooked_mixed",
])
def test_dataset_match_pool_and_analytics(client, category):
    register_session(client)
    seed_recognition(client, category)
    assert b'href="/pool">Explore collection pools' in client.get("/match").data
    page = client.get("/pool")
    group = map_data(page)
    assert group["waste_type"] == category
    assert b"2026-11-30 to 2026-12-06" in page.data
    assert b"Use the collection summary for locations" in page.data
    assert {o["id"]: o["kg"] for o in group["outlet_details"]} == group["outlet_kg"]
    assert sum(group["outlet_kg"].values()) == pytest.approx(group["total_kg"])
    assert sum(o["cost_sgd"] for o in group["outlet_details"]) == pytest.approx(group["pickup_fee_sgd"])
    assert b'href="/analytics?pool=1"' in page.data
    dashboard = client.get("/analytics?pool=1").data
    if category == "fruit_veg":
        assert not group["ready"] and b"7.1 kg" in page.data
        assert b"below its collection minimum" in dashboard and b'id="analytics-data"' not in dashboard
    else:
        assert group["ready"] and str(group["total_kg"]).encode() in dashboard
        assert b"Potential waste diverted" in dashboard


def test_demo_selection_and_group_navigation_stay_in_its_draft(client, offline_provider):
    other = client.application.test_client()
    register_session(other)
    seed_recognition(other, "not_food")
    registered_checks = len(offline_provider)
    enter_demo(client)
    post_snap(client)
    confirm_category(client, "coffee_grounds")
    first = map_data(client.get("/pool"))
    second = map_data(client.get("/pool?pool=2&waste_type=bread"))
    assert (first["total_kg"], second["total_kg"]) == (128.1, 93.1)
    assert set(first["outlets"]).isdisjoint(second["outlets"])
    assert second["min_load_kg"] == 90
    assert b'href="/pool?pool=2"' in client.get("/analytics?pool=2").data
    assert client.get("/pool?pool=3").status_code == 404
    assert len(offline_provider) == registered_checks
    assert other.get("/pool?waste_type=coffee_grounds").location == "/snap/results"
    assert len(offline_provider) > registered_checks


@pytest.mark.parametrize("guest", [False, True])
def test_weekly_impact_requires_a_session_but_no_snap_draft(client, guest, offline_provider):
    assert client.get("/analytics/weekly").location == "/login"
    enter_demo(client) if guest else register_session(client)
    page = client.get("/analytics/weekly")
    assert page.status_code == 200 and page.headers["Cache-Control"] == "no-store"
    assert b'<time datetime="2026-11-30">' in page.data
    assert b'<time datetime="2026-12-06">' in page.data
    assert b"Week 49" in page.data and b"Simulated data" in page.data
    assert b'href="/analytics">Selected-pool analytics' in page.data
    assert b'href="/snap">Go to Snap' in page.data
    assert b'href="/analytics/weekly">Weekly impact' in client.get("/snap").data
    assert b"no waste result in this session" in client.get("/analytics").data
    assert client.post("/analytics/weekly").status_code == 405
    if guest:
        assert not offline_provider


def test_weekly_metrics_render_without_charts_and_ignore_session_waste(client):
    register_session(client)
    before = client.get("/analytics/weekly").data
    seed_recognition(client, "coffee_grounds")
    after = client.get("/analytics/weekly?pool=2&view=walkthrough").data
    data = rb'id="weekly-chart-data">(.*?)</script>'
    before_data = json.loads(re.search(data, before, re.DOTALL)[1])
    assert before_data == json.loads(re.search(data, after, re.DOTALL)[1])
    assert len(before_data) == 4
    for metric in (
        b"185.3 kg", b"1,088.8 kg", b"S$2,165.00", b"S$585.00", b"S$1,580.00",
        b"73.0%", b"S$94.13", b"S$25.43", b"<dd>25</dd>", b"<dd>23</dd>",
        b"<dd>6</dd>", b"<dd>1</dd>", b"same 23 qualifying pooled participants",
        b"Charts are unavailable. The figures are listed above.",
    ):
        assert metric in after
    assert after.count(b'class="analytics-chart" hidden') == 4
    assert b"8.5 kg" not in after and b"93.1 kg" not in after and b"S$255.00" not in after
    for path in ("/analytics?pool=2", "/analytics?view=walkthrough"):
        page = client.get(path).data
        assert b'href="/analytics/weekly">View weekly impact' in page
        assert b"S$2,165.00" not in page


@pytest.mark.parametrize("unavailable", [False, True])
def test_weekly_empty_and_unavailable_states(client, monkeypatch, unavailable):
    def load():
        if unavailable:
            raise OSError("private path")
        return None

    monkeypatch.setattr("app.wastematch.snap.latest_complete_week", load)
    enter_demo(client)
    page = client.get("/analytics/weekly")
    assert page.status_code == (503 if unavailable else 200)
    assert (b"temporarily unavailable" if unavailable else b"No complete seven-day period") in page.data
    assert b"weekly-chart-data" not in page.data and b"private path" not in page.data


def test_confirmed_nonfood_blocks_bypasses_until_photo_is_replaced(client, monkeypatch):
    register_session(client)
    seed_recognition(client, "not_food")
    page = client.get("/snap/results").data
    assert b"Non-food waste" in page and b"Replace the photo" in page
    assert b'name="category"' not in page and b"Find matching recyclers" not in page
    forged = client.post("/snap/results", data={
        "csrf_token": csrf(client, "/snap"), "food_confirmed": "yes", "category": "bread",
    })
    assert forged.status_code == 400 and b"Non-food waste" in forged.data
    for path in ("/match?category=bread", "/pool?view=walkthrough", "/analytics?pool=1"):
        assert client.get(path).location == "/snap/results"
    assert client.get("/analytics/weekly").status_code == 200
    assert post_snap(client, source="upload", photo=b"invalid").status_code == 400
    assert client.get("/match").location == "/snap/results"
    monkeypatch.setattr(ai, "analyse_photo", lambda image: {
        "waste_type": "bread", "source": "gemini", "ai_ok": True,
        "contaminants": [], "clean_enough": True, "tip": "Keep the bread separate.",
    })
    assert post_snap(client, source="upload", photo=png()).location == "/snap/results"
    assert b"Find matching recyclers" in client.get("/snap/results").data
    assert b"food_confirmed" not in client.get("/snap/results").data
    assert b"Explore collection pools" in client.get("/match").data


def test_unavailable_requires_attestation_and_preserves_unknown_assessment(client):
    register_session(client)
    seed_recognition(client, "unknown", source="unavailable")
    assert b"Find matching recyclers" not in client.get("/snap/results").data
    assert b"Explore collection pools" not in client.get("/match?category=bread").data
    assert b"pool-map-data" not in client.get("/pool?view=walkthrough").data
    denied = confirm_category(client, "bread", food_confirmed=False)
    assert denied.status_code == 400 and b"Confirm this photo shows food waste" in denied.data
    assert confirm_category(client, "bread").location == "/snap/results"
    for path in ("/snap/results", "/match", "/pool"):
        page = client.get(path).data.lower()
        assert b"user-provided" in page and b"unverified" in page
        assert b"undetermined" in page and b"no contamination indicated" not in page
    pool = client.get("/pool")
    assert b"No collection eligibility has been confirmed" in pool.data
    assert map_data(pool)["total_kg"] == 182.7


def test_attestation_from_previous_photo_cannot_classify_a_replacement(client):
    register_session(client)
    seed_recognition(client, "unknown", source="unavailable")
    page = client.get("/snap/results").data
    revision = re.search(rb'name="revision" value="([^"]+)"', page)[1].decode()
    token = csrf(client, "/snap/results")
    seed_recognition(client, "unknown", source="unavailable")
    response = client.post("/snap/results", data={
        "category": "bread", "csrf_token": token, "revision": revision, "food_confirmed": "yes",
    })
    assert response.status_code == 409
    assert b"Explore collection pools" not in client.get("/match").data


@pytest.mark.parametrize("category,source", [("not_food", "gemini"), ("unknown", "unavailable")])
def test_old_drafts_cannot_bypass_recognition_safeguards(client, category, source):
    register_session(client)
    seed_recognition(client, category, source=source)
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "UPDATE snap_drafts SET recognition = "
            "json_set(json_remove(recognition, '$.revision'), '$.manual_category', 'bread')"
        )
    assert b"Find matching recyclers" not in client.get("/snap/results").data
    assert b"Explore collection pools" not in client.get("/match").data
    assert b"pool-map-data" not in client.get("/pool").data
    if source == "unavailable":
        assert confirm_category(client, "bread").status_code == 303
        assert b"Explore collection pools" in client.get("/match").data


def test_demo_walkthrough_from_landing_to_weekly_impact(client, offline_provider):
    def follow(page, label):
        href = re.search(rb'href="([^"]+)">' + label + rb"</a>", page.data)[1].decode()
        response = client.get(href)
        assert response.status_code == 200
        return response

    enter_demo(client)
    guide = client.get("/demo")
    assert b"10 kg" in guide.data and b"Apply your simulated contribution" in guide.data
    snap = follow(guide, b"Open Snap")
    assert b"Use the fruit and vegetables sample photo" in snap.data
    assert b'name="photo"' not in snap.data
    assert b"Week 49" in client.get("/analytics/weekly").data
    assert post_snap(client, weight="987.6").location == "/snap/results"
    results = client.get("/snap/results")
    assert b"Simulated demo result" in results.data and b"Fruit and vegetables" in results.data
    match = follow(results, b"Find matching recyclers")
    pool = follow(match, b"Explore collection pools")
    assert map_data(pool)["total_kg"] == 72.9
    assert b"7.1 kg" in pool.data and b"Use the collection summary" in pool.data
    analytics = follow(pool, b"View analytics")
    for value in (b"72.9 kg", b"80.0 kg", b"7.1 kg", b"excluded from potential diversion"):
        assert value in analytics.data
    weekly = follow(analytics, b"View weekly impact")
    assert b"1,088.8 kg" in weekly.data and b"S$1,580.00" in weekly.data
    assert all(b"987.6 kg" not in page.data for page in (analytics, weekly))
    assert confirm_category(client, "bread").status_code == 303
    assert post_snap(client, weight="1").status_code == 303
    fresh = client.get("/snap/results").data
    assert b"Fruit and vegetables" in fresh and b"Selected manually" not in fresh
    assert not offline_provider


def booking_form(page):
    return {
        "csrf_token": re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode(),
        "offer": re.search(rb'name="offer" value="([^"]+)"', page.data)[1].decode(),
        "confirm": "yes",
    }


def test_independent_sample_booking_and_schedule_stay_isolated(client, offline_provider):
    from app.wastematch.simulation import latest_complete_week

    before = latest_complete_week()
    assert client.get("/pool/sample").location == "/login"
    assert client.post("/pool/sample").location == "/login"
    assert client.get("/collection/tracking").location == "/login"
    enter_demo(client)
    other = client.application.test_client()
    enter_demo(other)
    assert client.get("/collection/tracking").location == "/pool/sample"
    sample = client.get("/pool/sample")
    pool = map_data(sample)
    assert (pool["total_kg"], pool["min_load_kg"], pool["pickup_fee_sgd"]) == (128.1, 90, 85)
    assert sum(outlet["cost_sgd"] for outlet in pool["outlet_details"]) == pytest.approx(85)
    form = booking_form(sample)
    assert client.post("/pool/sample", data={**form, "csrf_token": "wrong"}).status_code == 400
    rejected = client.post("/pool/sample", data={**form, "confirm": ""})
    assert rejected.status_code == 400
    assert b"No new booking was made" in rejected.data
    assert b'href="/pool/sample">Review current pool</a>' in rejected.data
    assert client.post("/pool/sample", data={**form, "offer": "wrong"}).status_code == 400
    assert client.post("/pool/sample?pool=2", data=form).status_code == 404
    destination = "/collection/tracking"
    assert client.post("/pool/sample", data={**form, "total_kg": 999}).location == destination
    first = client.get(destination)
    assert client.post("/pool/sample", data=form).location == destination
    second = client.get(destination)
    def schedule(page):
        return json.loads(re.search(rb'id="tracking-data">(.*?)</script>', page.data, re.DOTALL)[1])
    assert schedule(first) == schedule(second)
    stops = schedule(first)["stops"]
    assert [stop["id"] for stop in stops] == sorted(pool["outlets"])
    assert [(stop["elapsed"], stop["arrival"]) for stop in stops] == [
        (i * 4000, 540 + i * 5) for i in range(1, len(stops) + 1)
    ]
    assert {(stop["lat"], stop["lon"]) for stop in stops} == {
        (outlet["lat"], outlet["lon"]) for outlet in pool["outlet_details"]
    }
    assert b"0 of 6 simulated pickups complete" in first.data
    assert other.get(destination).location == "/pool/sample"
    assert latest_complete_week() == before
    assert not offline_provider


def test_selected_booking_requires_a_current_eligible_pool(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    form = booking_form(client.get("/pool"))
    assert client.post("/pool?pool=3", data=form).status_code == 404
    rejected = client.post("/pool?pool=2", data=form)
    assert rejected.status_code == 400
    assert b'href="/pool?pool=2">Review current pool</a>' in rejected.data
    assert client.get("/collection/tracking").location == "/pool/sample"
    assert client.post("/pool?view=walkthrough", data=form).status_code == 400
    seed_recognition(client, "fruit_veg")
    page = client.get("/pool")
    assert b"72.9 kg" in page.data and b"7.1 kg" in page.data
    assert b"Book simulated collection" not in page.data
    assert client.post("/pool", data=form).status_code == 400
    seed_recognition(client, "not_food")
    assert client.post("/pool", data=form).status_code == 400
    assert client.get("/pool").location == "/snap/results"
    seed_recognition(client, "coffee_grounds", contaminants=("foil",))
    page = client.get("/pool")
    assert b"potential contamination detected" in page.data
    assert client.post("/pool", data=booking_form(page)).location == "/collection/tracking"


def test_sample_outlet_selection_is_validated_and_session_scoped(client, monkeypatch, offline_provider):
    assert client.get("/outlet").location == "/login"
    guest = client.application.test_client()
    enter_demo(guest)
    register_session(client)
    assert b'value="O20" selected' in guest.get("/outlet").data
    assert b"Associated sample outlet:" not in client.get("/outlet").data
    assert guest.post("/outlet", data={"outlet_id": "O08"}).status_code == 400
    for target, outlet in ((guest, "O08"), (client, "O20")):
        token = csrf(target, "/outlet")
        assert target.post("/outlet", data={"csrf_token": token, "outlet_id": "fake"}).status_code == 400
        assert target.post("/outlet", data={"csrf_token": token, "outlet_id": outlet}).status_code == 303
        assert f'value="{outlet}" selected'.encode() in target.get("/outlet").data
    assert b'value="O08" selected' in guest.get("/outlet").data
    guest.post("/logout", data={"csrf_token": csrf(guest, "/outlet")})
    enter_demo(guest)
    assert b'value="O20" selected' in guest.get("/outlet").data

    sign_out = SimpleNamespace(sign_out=lambda token, scope: None)
    token = csrf(client, "/outlet")
    with monkeypatch.context() as patch:
        patch.setattr(import_module("app.auth"), "get_supabase",
                      lambda: SimpleNamespace(auth=SimpleNamespace(admin=sign_out)))
        assert client.post("/logout", data={"csrf_token": token}).location == "/login"
    register_session(client)
    assert b"Associated sample outlet:" not in client.get("/outlet").data


def test_sample_outlet_upgrades_existing_temporary_session_store(client):
    directory = Path(client.application.instance_path)
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "auth-sessions.sqlite3")) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, token BLOB NOT NULL, expires INTEGER NOT NULL)")
    enter_demo(client)
    assert b'value="O20" selected' in client.get("/outlet").data
    token = csrf(client, "/outlet")
    assert client.post("/outlet", data={"csrf_token": token, "outlet_id": "O08"}).status_code == 303
    assert b'value="O08" selected' in client.get("/outlet").data


def test_associated_pool_defaults_to_membership_but_keeps_other_pools(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    assert client.post("/outlet", data={"csrf_token": csrf(client, "/outlet"), "outlet_id": "O08"}).status_code == 303
    page = client.get("/pool")
    assert map_data(page)["total_kg"] == 93.1
    assert b'data-associated-outlet="O08"' in page.data and b"Associated pool" in page.data
    other = client.get("/pool?pool=1")
    assert map_data(other)["total_kg"] == 128.1 and b"View its sample pool" in other.data
    seed_recognition(client, "fruit_veg")
    page = client.get("/pool")
    assert b"has no matching pool" in page.data and b"7.1 kg" in page.data
    assert b"Apply simulated contribution" not in page.data
    assert client.post("/outlet", data={"csrf_token": csrf(client, "/outlet"), "outlet_id": "O20"}).status_code == 303
    page = client.get("/pool")
    assert map_data(page)["total_kg"] == 72.9 and b"viewing its sample pool" in page.data
    assert b"Book simulated collection" not in page.data


def select_outlet(client, outlet_id):
    return client.post("/outlet", data={"csrf_token": csrf(client, "/outlet"), "outlet_id": outlet_id})


def contribution_form(client):
    page = client.get("/pool")
    return {
        "csrf_token": csrf(client, "/pool"),
        "contribution": re.search(rb'name="contribution" value="([^"]+)"', page.data)[1].decode(),
    }


def test_contribution_action_only_appears_on_the_associated_pool(client):
    register_session(client)
    seed_recognition(client, "coffee_grounds", weight=10)
    assert select_outlet(client, "O08").status_code == 303

    other = client.get("/pool?pool=1")
    assert map_data(other)["total_kg"] == 128.1
    assert b"Apply simulated contribution" not in other.data
    assert b"Your outlet is not part of this pool." in other.data
    link = re.search(rb'href="([^"]+)">View its sample pool</a>', other.data)[1].decode()
    associated = client.get(link)
    assert map_data(associated)["total_kg"] == 93.1
    assert b"Apply simulated contribution" in associated.data
    assert b"may change which outlets are grouped together" in associated.data

    form = contribution_form(client)
    for _ in range(2):
        response = client.post("/pool/contribution", data=form)
        assert response.status_code == 303 and response.location == "/pool"
        updated = client.get(response.location)
        assert map_data(updated)["total_kg"] == 99.6
        assert b"Your confirmed 10 kg is included" in updated.data
        assert b"Apply simulated contribution" not in updated.data
    assert map_data(client.get("/pool?view=dataset"))["total_kg"] == 93.1


def tracking_data(page):
    return json.loads(re.search(rb'id="tracking-data">(.*?)</script>', page.data, re.DOTALL)[1])


@contextmanager
def delayed_snap(client, monkeypatch, *, weight="1"):
    token = csrf(client, "/snap")
    cookie_name = client.application.config["SESSION_COOKIE_NAME"]
    concurrent = client.application.test_client()
    concurrent.set_cookie(cookie_name, client.get_cookie(cookie_name).value)
    started = Event()
    release = Event()
    recognise = ai.analyse_mock_photo

    def delayed_recognition(image):
        if not started.is_set():
            started.set()
            assert release.wait(10), "Timed out waiting to finish the delayed recognition"
        return recognise(image)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as executor:
        patch.setattr(ai, "analyse_mock_photo", delayed_recognition)
        pending = executor.submit(post_snap, concurrent, weight=weight, token=token)
        try:
            assert started.wait(10), "The delayed submission never entered recognition"
            yield pending
        finally:
            release.set()


@pytest.mark.parametrize("guest,existing_draft", [(True, False), (False, True)])
def test_delayed_snap_cannot_replace_a_newer_booked_draft(client, monkeypatch, guest, existing_draft):
    if guest:
        enter_demo(client)
    else:
        register_session(client)
        assert select_outlet(client, "O20").status_code == 303
    if existing_draft:
        assert post_snap(client, weight="2").status_code == 303

    with delayed_snap(client, monkeypatch) as older:
        assert post_snap(client, weight="10").status_code == 303
        assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
        assert client.post("/pool", data=booking_form(client.get("/pool"))).status_code == 303
        booked = tracking_data(client.get("/collection/tracking"))

    response = older.result()
    tracking = client.get("/collection/tracking")
    assert tracking.status_code == 200
    assert tracking_data(tracking) == booked
    assert response.status_code == 409
    assert b'href="/snap/results">Review current result</a>' in response.data
    assert b"10.0 kg" in client.get("/snap/results").data


def test_delayed_snap_cannot_erase_a_booking_added_to_the_same_draft(client, monkeypatch):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303

    with delayed_snap(client, monkeypatch) as older:
        assert client.post("/pool", data=booking_form(client.get("/pool"))).status_code == 303
        booked = tracking_data(client.get("/collection/tracking"))

    assert older.result().status_code == 409
    assert tracking_data(client.get("/collection/tracking")) == booked


@pytest.mark.parametrize("existing_draft", [False, True])
def test_delayed_snap_cannot_restore_state_after_outlet_change(client, monkeypatch, existing_draft):
    enter_demo(client)
    if existing_draft:
        assert post_snap(client, weight="10").status_code == 303

    with delayed_snap(client, monkeypatch) as older:
        assert select_outlet(client, "O21").status_code == 303

    assert older.result().status_code == 409
    result = client.get("/snap/results")
    if existing_draft:
        assert b"10.0 kg" in result.data
    else:
        assert b"no result in this session" in result.data


def test_delayed_first_snap_rejects_round_trip_outlet_change_on_existing_store(client, monkeypatch):
    enter_demo(client)
    assert select_outlet(client, "O20").status_code == 303
    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("ALTER TABLE sessions DROP COLUMN outlet_revision")

    with delayed_snap(client, monkeypatch) as older:
        assert select_outlet(client, "O21").status_code == 303
        assert select_outlet(client, "O20").status_code == 303

    assert older.result().status_code == 409
    assert b"no result in this session" in client.get("/snap/results").data


def test_delayed_snap_preserves_draft_when_sqlite_is_busy(client, monkeypatch):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    connect = sqlite3.connect

    with closing(connect(database)) as other, delayed_snap(client, monkeypatch) as older:
        other.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0))

    response = older.result()
    assert response.status_code == 503
    assert b"Review your current result" in response.data
    assert b"10.0 kg" in client.get("/snap/results").data
    assert post_snap(client, weight="2").status_code == 303
    assert b"2.0 kg" in client.get("/snap/results").data


@pytest.mark.parametrize("recreate_draft", [False, True])
def test_snap_rejects_delayed_duplicate_even_with_identical_replacement(client, monkeypatch, recreate_draft):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303

    def revision():
        return re.search(rb'name="revision" value="([^"]+)"', client.get("/snap/results").data)[1]

    original_revision = revision()
    with delayed_snap(client, monkeypatch, weight="10") as older:
        if recreate_draft:
            database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("DELETE FROM snap_drafts")
        assert post_snap(client, weight="10").status_code == 303
        replacement_revision = revision()

    assert older.result().status_code == 409
    assert revision() == replacement_revision != original_revision
    assert post_snap(client, weight="2").status_code == 303
    assert b"2.0 kg" in client.get("/snap/results").data


@pytest.mark.parametrize("end_session", ["expire", "logout"])
def test_delayed_snap_cannot_write_after_session_ends(client, monkeypatch, end_session):
    enter_demo(client)
    with delayed_snap(client, monkeypatch) as older:
        database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
        if end_session == "expire":
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("UPDATE sessions SET expires = 0")
        else:
            assert client.post("/logout", data={"csrf_token": csrf(client, "/snap")}).status_code == 303

        # A replacement session can save without waiting for the inactive request.
        enter_demo(client)
        assert post_snap(client, weight="10").status_code == 303

    assert older.result().location == "/login"
    assert b"10.0 kg" in client.get("/snap/results").data
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT weight_kg FROM snap_drafts").fetchall() == [(10.0,)]


@pytest.mark.parametrize("guest", [True, False])
def test_late_booking_response_preserves_the_active_snapshot_and_playback(client, guest):
    if guest:
        enter_demo(client)
    else:
        register_session(client)
    assert select_outlet(client, "O20").status_code == 303

    def book(weight):
        assert post_snap(client, weight=weight).status_code == 303
        assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
        form = booking_form(client.get("/pool"))
        response = client.post("/pool", data=form)
        assert response.status_code == 303
        return response, form

    older, _ = book("10")
    old_playback = tracking_data(client.get("/collection/tracking"))["key"]
    _, current_form = book("11")
    latest = client.get("/collection/tracking")
    assert latest.status_code == 200 and map_data(latest)["total_kg"] == 83.9
    latest_playback = tracking_data(latest)
    assert latest_playback["key"] != old_playback

    # Deliver the actual Set-Cookie headers from A after the browser has applied B.
    client._update_cookies_from_response("localhost", "/pool", older.headers.getlist("Set-Cookie"))

    tracking = client.get("/collection/tracking")
    with client:
        assert client.get("/snap/results").status_code == 200
        draft = get_snap_draft()
        assert draft.personal_booking["offer"] == current_form["offer"]
        assert draft.personal_booking["scenario"]["total_kg"] == 83.9
    assert tracking.status_code == 200
    assert not older.headers.getlist("Set-Cookie")
    assert tracking_data(tracking) == latest_playback
    assert map_data(tracking)["total_kg"] == 83.9
    assert client.get("/collection/impact").status_code == 200
    assert client.post("/pool", data=current_form).status_code == 303
    assert tracking_data(client.get("/collection/tracking")) == latest_playback


@pytest.mark.parametrize(("weight", "message"), [
    ("7.09999999999999999", b"more precision"),
    ("1e-999", b"more precision"),
    ("not a number", b"finite number"),
    ("1__0", b"finite number"),
    ("NaN", b"finite number"),
    ("Infinity", b"finite number"),
    ("1e999", b"finite number"),
    ("1000.0001", b"up to 1,000 kg"),
])
def test_snap_rejects_input_that_would_round_up_to_minimum(client, weight, message):
    enter_demo(client)
    response = post_snap(client, weight=weight)
    assert response.status_code == 400
    assert message in response.data
    assert b"no result in this session" in client.get("/snap/results").data


@pytest.mark.parametrize("end_session", ["logout", "expiry"])
def test_active_booking_requires_the_original_live_session(client, end_session):
    enter_demo(client)
    cookie_name = client.application.config["SESSION_COOKIE_NAME"]
    old_cookie = client.get_cookie(cookie_name).value
    page = client.get("/pool/sample")
    assert client.post("/pool/sample", data=booking_form(page)).status_code == 303
    tracking = client.get("/collection/tracking")
    assert tracking.status_code == 200

    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    if end_session == "logout":
        assert client.post("/logout", data={"csrf_token": csrf(client, "/demo")}).status_code == 303
    else:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE sessions SET expires = 0")

    client.set_cookie(cookie_name, old_cookie)
    assert client.get("/collection/tracking").location == "/login"
    enter_demo(client)
    assert client.get("/collection/tracking").location == "/pool/sample"
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM collection_bookings").fetchone() == (0,)


def test_booking_save_contention_preserves_the_active_booking(client, monkeypatch):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
    form = booking_form(client.get("/pool"))
    assert client.post("/pool", data=form).status_code == 303
    active = tracking_data(client.get("/collection/tracking"))
    next_form = booking_form(client.get("/pool/sample"))

    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    connect = sqlite3.connect
    with closing(connect(database)) as other, monkeypatch.context() as patch:
        other.execute("BEGIN IMMEDIATE")
        patch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0))
        blocked = client.post("/pool/sample", data=next_form)
    assert blocked.status_code == 503
    assert tracking_data(client.get("/collection/tracking")) == active
    assert client.post("/pool/sample", data=next_form).status_code == 303
    assert tracking_data(client.get("/collection/tracking"))["key"] != active["key"]


def test_migrates_existing_personal_booking_without_cookie_pointer(client):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
    form = booking_form(client.get("/pool"))
    assert client.post("/pool", data=form).status_code == 303
    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP TABLE collection_bookings")

    migrated = client.get("/collection/tracking")
    assert migrated.status_code == 200
    assert map_data(migrated)["total_kg"] == 82.9
    assert client.post("/pool", data=form).status_code == 303
    assert tracking_data(client.get("/collection/tracking")) == tracking_data(migrated)
    assert client.get("/collection/impact").status_code == 200


def test_tracking_progress_key_changes_only_when_booking_or_session_changes(client, monkeypatch):
    register_session(client)
    seed_recognition(client, "coffee_grounds")

    def book(path):
        assert client.post(path, data=booking_form(client.get(path))).status_code == 303
        return tracking_data(client.get("/collection/tracking"))["key"]

    first = book("/pool?pool=1")
    assert book("/pool?pool=1") == first
    second = book("/pool?pool=2")
    assert second != first
    replacement = book("/pool?pool=1")
    assert replacement not in {first, second}
    assert book("/pool?pool=1") == replacement

    logout_csrf = csrf(client, "/pool")
    with monkeypatch.context() as patch:
        provider = SimpleNamespace(auth=SimpleNamespace(admin=SimpleNamespace(sign_out=lambda *a, **k: None)))
        patch.setattr(import_module("app.auth"), "get_supabase", lambda: provider)
        assert client.post("/logout", data={"csrf_token": logout_csrf}).status_code == 303
    assert client.get("/collection/tracking").location == "/login"
    register_session(client)
    seed_recognition(client, "coffee_grounds")
    assert book("/pool?pool=1") not in {first, second, replacement}

    guest = client.application.test_client()
    enter_demo(guest)
    assert guest.post("/pool/sample", data=booking_form(guest.get("/pool/sample"))).status_code == 303
    guest_key = tracking_data(guest.get("/collection/tracking"))["key"]
    assert guest_key != tracking_data(client.get("/collection/tracking"))["key"]


@pytest.mark.parametrize("guest", [False, True])
def test_personal_collection_books_one_validated_snapshot(client, monkeypatch, offline_provider, guest):
    from app.wastematch.simulation import latest_complete_week

    week = latest_complete_week()
    if guest:
        enter_demo(client)
        assert post_snap(client, weight="10").status_code == 303
    else:
        register_session(client)
        assert select_outlet(client, "O20").status_code == 303
        seed_recognition(client, "fruit_veg", weight=10)
    base = client.get("/pool")
    assert map_data(base)["total_kg"] == 72.9 and b"7.1 kg" in base.data
    assert b"Your 10 kg for Teck Lim Juice Bar has not been added to this pool." in base.data
    assert b"may change which outlets are grouped together" in base.data
    assert b"No collection eligibility" not in base.data
    assert b"Book simulated collection" not in base.data
    form = contribution_form(client)
    assert client.post("/pool/contribution", data={**form, "csrf_token": "invalid"}).status_code == 400
    assert client.post("/pool/contribution", data={**form, "contribution": "invalid"}).status_code == 409
    for _ in range(2):
        assert client.post("/pool/contribution", data={**form, "weight_kg": 999}).location == "/pool"
    pool_page = client.get("/pool")
    pool = map_data(pool_page)
    assert b"Your 10 kg made this simulated pool ready." in pool_page.data
    assert b"2.9 kg" in pool_page.data
    assert (pool["total_kg"], pool["min_load_kg"], pool["pickup_fee_sgd"]) == (82.9, 80, 80)
    assert [(o["id"], o["kg"], o["cost_sgd"]) for o in pool["outlet_details"]] == [
        ("O20", 52.8, 50.95), ("O21", 30.1, 29.05),
    ]
    def unavailable_terms():
        raise OSError("Recycler CSV unavailable after Pool warmed the cache")

    monkeypatch.setattr("app.wastematch.impact.load_recyclers", unavailable_terms)
    preview = client.get("/analytics")
    assert preview.status_code == 200
    for figure in (b"Personal simulated impact", b"42.8 kg", b"10.0 kg", b"52.8 kg",
                   b"S$50.95", b"S$80.00", b"S$29.05", b"82.9 kg", b"S$160.00"):
        assert figure in preview.data
    assert map_data(client.get("/pool?view=dataset"))["total_kg"] == 72.9
    booking = booking_form(pool_page)
    rejected = client.post("/pool", data={**booking, "offer": "invalid"})
    assert rejected.status_code == 400
    assert b'href="/pool?pool=1">Review current pool</a>' in rejected.data
    assert b'href="#pool-booking">Review simulated booking</a>' in pool_page.data
    assert client.post("/pool?view=dataset", data=booking).status_code == 400
    assert client.post("/pool", data={**booking, "confirm": ""}).status_code == 400
    for _ in range(2):
        assert client.post("/pool", data={**booking, "total_kg": 999}).location == "/collection/tracking"
    # Tracking and booked analytics use the accepted snapshot rather than recomputing.
    monkeypatch.setattr("app.wastematch.snap.dataset_pool_view", lambda *args: pytest.fail("Recomputed booking"))
    tracking = client.get("/collection/tracking")
    assert map_data(tracking)["total_kg"] == 82.9
    assert [(o["id"], o["kg"], o["cost_sgd"], o["arrival"]) for o in tracking_data(tracking)["stops"]] == [
        ("O20", 52.8, 50.95, 545), ("O21", 30.1, 29.05, 550),
    ]
    assert b"0 of 2 simulated pickups complete" in tracking.data
    booked = client.get("/collection/impact")
    assert b"Booked simulated impact" in booked.data and b"S$29.05" in booked.data
    other = client.application.test_client()
    enter_demo(other)
    assert other.get("/collection/tracking").location == "/pool/sample"
    assert other.get("/collection/impact").status_code == 409
    assert latest_complete_week() == week
    if guest:
        assert not offline_provider


@pytest.mark.parametrize(
    "weight, total, displayed, shortfall, ready",
    [
        ("7.0999", 79.9999, "Less than 80.0 kg", "Less than 0.001 kg", False),
        ("7.1", 80, "80.0 kg", "0.0 kg", True),
        ("7.1001", 80.0001, "80.0 kg", "0.0 kg", True),
    ],
)
def test_pool_displays_positive_shortfall_below_minimum(client, weight, total, displayed, shortfall, ready):
    enter_demo(client)
    assert post_snap(client, weight=weight).status_code == 303
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303

    database = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        assert str(db.execute("SELECT weight_kg FROM snap_drafts").fetchone()[0]) == weight
    page = client.get("/pool")
    scenario = map_data(page)
    assert (scenario["total_kg"], scenario["ready"]) == (total, ready)
    assert f"<dd>{displayed}</dd>".encode() in page.data
    assert re.search(
        rb"Remaining to reach the minimum</dt>\s*<dd>" + re.escape(shortfall.encode()) + rb"</dd>",
        page.data,
    )
    assert (b"Book simulated collection" in page.data) == ready


@pytest.mark.parametrize("change", ["photo", "quantity", "category", "outlet"])
def test_personal_booking_and_confirmation_become_stale_after_changes(client, change):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    contribution = contribution_form(client)
    assert client.post("/pool/contribution", data=contribution).status_code == 303
    offer = booking_form(client.get("/pool"))
    assert client.post("/pool", data=offer).status_code == 303
    old_key = tracking_data(client.get("/collection/tracking"))["key"]
    if change == "photo":
        assert post_snap(client, weight="10").status_code == 303
    elif change == "quantity":
        assert post_snap(client, weight="11").status_code == 303
    elif change == "category":
        assert confirm_category(client, "bread").status_code == 303
        assert confirm_category(client, "fruit_veg").status_code == 303
    else:
        assert select_outlet(client, "O21").status_code == 303
        assert select_outlet(client, "O20").status_code == 303
    assert client.post("/pool/contribution", data=contribution).status_code == 409
    assert client.post("/pool", data=offer).status_code == 400
    assert client.get("/collection/tracking").status_code == 409
    assert client.get("/collection/impact").status_code == 409
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
    page = client.get("/pool")
    assert map_data(page)["total_kg"] == (83.9 if change == "quantity" else 82.9)
    assert client.post("/pool", data=booking_form(page)).status_code == 303
    assert tracking_data(client.get("/collection/tracking"))["key"] != old_key


@pytest.mark.parametrize(("category", "source", "contaminants", "manual", "weight"), [
    ("fruit_veg", "gemini", ("foil",), None, 10),
    ("unknown", "unavailable", (), "fruit_veg", 10),
    ("not_food", "gemini", (), None, 10),
    ("bread", "gemini", (), "fruit_veg", 10),
    ("fruit_veg", "mock", (), None, 10),
    ("fruit_veg", "gemini", (), None, 0),
    ("fruit_veg", "gemini", (), None, 1001),
    ("fruit_veg", "gemini", (), None, float("inf")),
])
def test_ineligible_drafts_cannot_add_personal_weight(client, category, source, contaminants, manual, weight):
    register_session(client)
    assert select_outlet(client, "O20").status_code == 303
    seed_recognition(client, category, source=source, contaminants=contaminants, weight=weight)
    if manual:
        assert confirm_category(client, manual).status_code == 303
    page = client.get("/pool")
    assert b"Apply simulated contribution" not in page.data
    if page.status_code == 200:
        assert b"No collection eligibility has been confirmed" in page.data
    response = client.post("/pool/contribution", data={"csrf_token": csrf(client, "/outlet"), "contribution": "forged"})
    assert response.status_code == 400
    if category == "not_food":
        assert client.get("/pool").location == "/snap/results"
    elif category != "bread" or manual:
        assert map_data(client.get("/pool"))["total_kg"] == 72.9


def test_personal_contribution_is_session_specific_and_requires_current_membership(client, monkeypatch):
    from app.wastematch import collection

    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    form = contribution_form(client)
    guest = client.application.test_client()
    enter_demo(guest)
    assert post_snap(guest, weight="10").status_code == 303
    assert guest.post("/pool/contribution", data={
        **form, "csrf_token": csrf(guest, "/pool"),
    }).status_code == 409
    with monkeypatch.context() as patch:
        patch.setattr(collection, "recycler_options", lambda *args: [])
        assert b"No sample collection scenario" in client.get("/pool").data
        assert client.post("/pool/contribution", data=form).status_code == 400
    assert select_outlet(client, "O01").status_code == 303
    assert b"This outlet has no matching pool" in client.get("/pool").data
    assert b"Apply simulated contribution" not in client.get("/pool").data


def test_personal_contribution_below_minimum_cannot_be_booked(client):
    enter_demo(client)
    assert post_snap(client, weight="1").status_code == 303
    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
    page = client.get("/pool")
    assert map_data(page)["total_kg"] == 73.9 and b"6.1 kg" in page.data
    assert b"Book simulated collection" not in page.data
    assert client.post("/pool", data={"csrf_token": csrf(client, "/pool"), "confirm": "yes"}).status_code == 400


@pytest.mark.parametrize("guest, source_label", [
    (False, b"Gemini recognition"), (True, b"simulated demo result"),
])
def test_confirming_recognised_category_preserves_source_and_booking(client, guest, source_label):
    if guest:
        enter_demo(client)
        assert post_snap(client, weight="10").status_code == 303
    else:
        register_session(client)
        assert select_outlet(client, "O20").status_code == 303
        seed_recognition(client, "fruit_veg", weight=10)
    original_offer = contribution_form(client)["contribution"]
    for _ in range(2):
        assert confirm_category(client, "fruit_veg", food_confirmed=False).status_code == 303
        assert contribution_form(client)["contribution"] == original_offer
        results = client.get("/snap/results").data
        assert b"Confirmed as recognised" in results and b"Selected manually" not in results
    category_label = b"Fruit and vegetables (" + source_label + b")"
    for url in ("/match", "/pool"):
        page = client.get(url).data
        assert category_label in page and b"user-provided" not in page

    assert client.post("/pool/contribution", data=contribution_form(client)).status_code == 303
    preview = client.get("/analytics").data
    assert category_label in preview and b"82.9 kg" in preview and b"S$50.95" in preview
    assert client.post("/pool", data=booking_form(client.get("/pool"))).status_code == 303
    playback_key = tracking_data(client.get("/collection/tracking"))["key"]
    assert confirm_category(client, "fruit_veg", food_confirmed=False).status_code == 303
    assert tracking_data(client.get("/collection/tracking"))["key"] == playback_key
    assert category_label in client.get("/collection/impact").data


@pytest.mark.parametrize(("source", "contaminants"), [
    ("gemini", ("foil",)), ("mock", ()), ("unavailable", ()),
])
def test_category_toggling_does_not_make_unverified_or_contaminated_waste_eligible(client, source, contaminants):
    register_session(client)
    select_outlet(client, "O20")
    original = "unknown" if source == "unavailable" else "fruit_veg"
    seed_recognition(client, original, source=source, contaminants=contaminants, weight=10)
    if original != "unknown":
        assert confirm_category(client, "fruit_veg", food_confirmed=False).status_code == 303
        assert b"Apply simulated contribution" not in client.get("/pool").data
    assert confirm_category(client, "bread").status_code == 303
    assert b"Bread (user-provided, unverified)" in client.get("/match").data
    assert confirm_category(client, "fruit_veg").status_code == 303
    pool = client.get("/pool")
    assert map_data(pool)["total_kg"] == 72.9
    assert b"Apply simulated contribution" not in pool.data
    if source == "gemini":
        assert b"potential contamination detected" in pool.data
    elif source == "unavailable":
        assert b"user-provided, unverified" in pool.data and b"undetermined" in pool.data


def test_legacy_same_category_override_keeps_original_provenance(client):
    enter_demo(client)
    assert post_snap(client, weight="10").status_code == 303
    db_path = Path(client.application.instance_path) / "auth-sessions.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE snap_drafts SET recognition = json_set(recognition, '$.manual_category', 'fruit_veg')")
    assert b"Confirmed as recognised" in client.get("/snap/results").data
    assert b"Fruit and vegetables (simulated demo result)" in client.get("/pool").data
    previous = contribution_form(client)["contribution"]
    assert confirm_category(client, "fruit_veg", food_confirmed=False).status_code == 303
    assert contribution_form(client)["contribution"] == previous
    with client:
        client.get("/pool")
        draft = get_snap_draft()
        assert draft.category_confirmed and draft.manual_category is None


def test_uploads_default_to_disabled_and_explicit_opt_in(client, monkeypatch):
    from app.config import load_configuration

    load_configuration(client.application)
    assert client.application.config["ALLOW_PHOTO_UPLOADS"] is False
    monkeypatch.setenv("ALLOW_PHOTO_UPLOADS", "true")
    load_configuration(client.application)
    assert client.application.config["ALLOW_PHOTO_UPLOADS"] is True


def test_disabled_uploads_reject_before_decode_and_keep_sample_available(client, monkeypatch):
    client.application.config["ALLOW_PHOTO_UPLOADS"] = False
    register_session(client)
    monkeypatch.setattr(ai, "analyse_photo", lambda *_: pytest.fail("Registered upload reached decoding"))
    page = client.get("/snap").data
    assert b"Photo uploads are disabled" in page and b'name="photo"' not in page
    assert post_snap(client, source="upload", photo=png()).status_code == 403
    response = post_snap(client, source="sample", photo=png())
    assert response.status_code == 400 and b"Remove the uploaded file" in response.data
    assert post_snap(client).location == "/snap/results"
    assert b"Simulated demo result" in client.get("/snap/results").data
    assert not (Path(client.application.instance_path) / "upload-limits.sqlite3").exists()


def test_upload_window_limits_sessions_and_the_instance(client, monkeypatch):
    from app.wastematch import upload_limits

    monkeypatch.setattr(upload_limits, "SESSION_LIMIT", 2)
    monkeypatch.setattr(upload_limits, "INSTANCE_LIMIT", 3)
    attempts = []
    analyse = ai.analyse_photo

    def process(image):
        attempts.append(image)
        return analyse(image)

    monkeypatch.setattr(ai, "analyse_photo", process)
    register_session(client)
    other = client.application.test_client()
    register_session(other)
    image = png()
    for _ in range(2):
        assert post_snap(client, source="upload", photo=image).status_code == 303
    rejected = post_snap(client, source="upload", photo=image)
    assert rejected.status_code == 429 and rejected.headers["Retry-After"] == "60"
    assert post_snap(other, source="upload", photo=image).status_code == 303
    assert post_snap(other, source="upload", photo=image).status_code == 429
    assert len(attempts) == 3
    assert post_snap(other).status_code == 303


def test_upload_slots_limit_concurrent_requests_and_release_on_failure(client, monkeypatch):
    from app.wastematch import upload_limits

    with client.application.app_context(), ExitStack() as active:
        assert active.enter_context(upload_limits.upload_slot("first"))
        assert active.enter_context(upload_limits.upload_slot("second"))
        with upload_limits.upload_slot("third") as allowed:
            assert not allowed
    register_session(client)

    def fail(_image):
        raise ValueError("Invalid photo.")

    with monkeypatch.context() as patch:
        patch.setattr(ai, "analyse_photo", fail)
        assert post_snap(client, source="upload", photo=png()).status_code == 400
    with client.application.app_context(), ExitStack() as active:
        assert active.enter_context(upload_limits.upload_slot("fourth"))
        assert active.enter_context(upload_limits.upload_slot("fifth"))
