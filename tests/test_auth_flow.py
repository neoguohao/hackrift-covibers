from concurrent.futures import ThreadPoolExecutor
import json
import re
import time
from types import SimpleNamespace

import httpx
import pytest
from flask import g, session

from app import create_app, supabase_client
from app.auth import session_store

USER = {
    "id": "offline-id", "email": "person@example.test", "aud": "authenticated",
    "app_metadata": {}, "user_metadata": {"full_name": "Sample Person"},
    "created_at": "2026-01-01T00:00:00Z",
}
FORM = {
    "email": USER["email"], "password": "sample-only", "full-name": "Sample Person",
    "password-confirmation": "sample-only",
}


def tokens():
    return {
        "access_token": "offline-access", "refresh_token": "offline-refresh",
        "expires_in": 3600, "expires_at": int(time.time()) + 3600,
        "token_type": "bearer", "user": USER,
    }


@pytest.fixture
def provider(client, monkeypatch):
    """Run the installed SDK against explicitly queued HTTP responses."""
    pending = []
    requests = []
    client.application.config.update(
        SUPABASE_URL="https://project.example.test",
        SUPABASE_PUBLISHABLE_KEY="sb_publishable_offline_fixture",
    )

    def respond(request):
        path, status, body = pending.pop(0)
        assert request.url.path == "/auth/v1/" + path
        requests.append(request)
        if status == 0:
            raise httpx.ConnectError("offline connection failure", request=request)
        return httpx.Response(status, json=body, headers={"X-Supabase-Api-Version": "2024-01-01"})

    def transport():
        if "supabase_http" not in g:
            g.supabase_http = httpx.Client(transport=httpx.MockTransport(respond))
        return g.supabase_http

    monkeypatch.setattr(supabase_client, "_get_http_client", transport)
    yield pending, requests
    assert not pending


def csrf(client, path):
    response = client.get(path)
    assert response.status_code == 200
    return re.search(rb'name="csrf_token" value="([^"]+)"', response.data)[1].decode()


def submit(client, path, **fields):
    return client.post(path, data={**FORM, **fields, "csrf_token": csrf(client, path)})


def test_login_verifies_identity_and_logout_invalidates_old_cookie(client, provider):
    pending, requests = provider
    pending.extend([("token", 200, tokens()), ("user", 200, USER), ("logout", 200, {})])
    assert submit(client, "/login").location == "/account"
    cookie = client.get_cookie("session").value
    with client.session_transaction() as state:
        assert set(state) == {"sid"}
    account = client.get("/account")
    assert b"<title>My account | WasteMatch</title>" in account.data
    assert b"Sample Person" in account.data
    assert b"person@example.test" in account.data
    assert requests[-1].headers["Authorization"] == "Bearer offline-access"
    csrf_value = re.search(rb'name="csrf_token" value="([^"]+)"', account.data)[1].decode()
    assert client.post("/logout", data={"csrf_token": csrf_value}).location == "/login"
    assert requests[-1].url.params["scope"] == "local"
    client.set_cookie("session", cookie)
    assert client.get("/account").location == "/login"


@pytest.mark.parametrize("confirmed", [True, False])
def test_signup_respects_returned_session(client, provider, confirmed):
    pending, requests = provider
    pending.append(("signup", 200, tokens() if confirmed else USER))
    result = submit(client, "/register")
    assert result.location == ("/account" if confirmed else "/login")
    assert json.loads(requests[0].content)["data"] == {"full_name": "Sample Person"}
    if not confirmed:
        assert b"Check your email" in client.get("/login").data
        assert client.get("/account").location == "/login"


@pytest.mark.parametrize(("field", "value"), [
    ("full-name", " "), ("email", "invalid"), ("password", "short"),
    ("password-confirmation", "different"),
])
def test_invalid_registration_stays_local(client, provider, field, value):
    assert submit(client, "/register", **{field: value}).status_code == 400
    assert not provider[1]


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_head_only_displays_the_form(client, provider, path):
    response = client.head(path, data=FORM)
    assert response.status_code == 200
    assert response.data == b""
    assert not provider[1]
    assert client.get("/account").location == "/login"


@pytest.mark.parametrize(("reasons", "advice"), [
    (["length", "characters"], [b"longer", b"symbols"]),
    (["pwned"], [b"unique password"]),
    (["unknown-private-reason"], [b"longer", b"unique password"]),
])
def test_password_policy_gives_safe_advice(client, provider, reasons, advice):
    provider[0].append(("signup", 422, {
        "code": "weak_password", "msg": "private provider details",
        "weak_password": {"reasons": reasons},
    }))
    response = submit(client, "/register")
    assert response.status_code == 400
    assert all(hint in response.data for hint in advice)
    for private in (b"private provider details", b"unknown-private-reason", FORM["password"].encode()):
        assert private not in response.data
    assert client.get("/account").location == "/login"


@pytest.mark.parametrize(("path", "status", "code", "expected", "message"), [
    ("/register", 422, "user_already_exists", 303, b"Check your email"),
    ("/login", 400, "invalid_credentials", 400, b"incorrect"),
    ("/login", 400, "email_not_confirmed", 400, b"Confirm your email"),
    ("/login", 0, "", 503, b"temporarily unavailable"),
])
def test_provider_failures(client, provider, path, status, code, expected, message):
    provider[0].append(("signup" if path == "/register" else "token",
                        status, {"code": code, "msg": "private provider details"}))
    response = submit(client, path)
    assert response.status_code == expected
    if expected == 303:
        response = client.get(response.location)
    assert message in response.data
    assert b"private provider details" not in response.data
    assert client.get("/account").location == "/login"


def test_separate_users_and_failed_verification(client, provider):
    other = client.application.test_client()
    provider[0].append(("token", 200, tokens()))
    submit(client, "/login")
    assert other.get("/account").location == "/login"
    second_user = {**USER, "id": "second", "email": "other@example.test"}
    provider[0].append(("token", 200, {**tokens(), "user": second_user, "access_token": "second-token"}))
    submit(other, "/login", email=second_user["email"])
    provider[0].extend([("user", 200, second_user), ("user", 401, {"msg": "expired"})])
    assert b"other@example.test" in other.get("/account").data
    assert provider[1][-1].headers["Authorization"] == "Bearer second-token"
    assert client.get("/account").location == "/login"
    assert provider[1][-1].headers["Authorization"] == "Bearer offline-access"


def test_wrong_csrf_and_secure_render_cookie(client, provider, monkeypatch):
    csrf(client, "/login")
    assert client.post("/login", data={**FORM, "csrf_token": "wrong"}).status_code == 400
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("FLASK_SECRET_KEY", "offline-fixture")
    response = create_app().test_client().get("/login", base_url="https://example.test")
    header = response.headers["Set-Cookie"]
    assert all(flag in header for flag in ("Secure", "HttpOnly", "SameSite=Lax"))


def test_expired_session_requires_login(client, provider):
    provider[0].append(("token", 200, {**tokens(), "expires_at": int(time.time()) - 1}))
    submit(client, "/login")
    assert client.get("/account").location == "/login"
    with client.session_transaction() as state:
        assert "sid" not in state


def test_outage_denies_access_and_logout_still_revokes_local_session(client, provider):
    provider[0].append(("token", 200, tokens()))
    submit(client, "/login")
    provider[0].append(("user", 0, {}))
    assert client.get("/account").status_code == 503
    home = client.get("/")
    assert b'<form method="post" action="/logout">' in home.data
    logout_token = re.search(rb'name="csrf_token" value="([^"]+)"', home.data)[1].decode()
    other = client.application.test_client()
    for invalid in ({}, {"csrf_token": csrf(other, "/login")}):
        assert client.post("/logout", data=invalid).status_code == 400
        with client.session_transaction() as state:
            assert "sid" in state
    cookie = client.get_cookie("session").value
    provider[0].append(("logout", 0, {}))
    result = client.post("/logout", data={"csrf_token": logout_token}, follow_redirects=True)
    assert b"logged out here" in result.data
    client.set_cookie("session", cookie)
    assert client.get("/account").location == "/login"


def enter_demo(client, entry="/"):
    response = client.post("/demo", data={"csrf_token": csrf(client, entry)})
    assert (response.status_code, response.location) == (303, "/demo")


@pytest.mark.parametrize("entry", ["/", "/login", "/register"])
def test_try_demo_starts_restricted_guest_session(client, provider, entry):
    response = client.get(entry)
    assert b'<form method="post" action="/demo">' in response.data
    assert b"Try Demo" in response.data
    assert b'href="/login"' in response.data and b'href="/register"' in response.data
    assert b"Exit Demo" not in response.data and b"Log out" not in response.data
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/demo").location == "/"
    with client.session_transaction() as state:
        assert "sid" not in state

    enter_demo(client, entry)
    with client.session_transaction() as state:
        assert set(state) == {"sid"}
    page = client.get("/demo")
    assert page.status_code == 200
    assert b'<h1 id="demo-title">Demo session</h1>' in page.data
    assert b"bundled produce photo uses simulated recognition" in page.data
    assert b'href="/#how-it-works"' not in page.data
    for view in (page, client.get("/")):
        assert b"Demo session" in view.data
        assert b"Exit Demo" in view.data
        for private_or_anonymous in (b"Log out", b"My Account", b"Try Demo", b"Log in", b"Sign up"):
            assert private_or_anonymous not in view.data
    assert client.get("/account").location == "/demo"
    assert provider[1] == []


def test_separate_demo_sessions_and_logout(client, provider):
    other = client.application.test_client()
    enter_demo(client)
    enter_demo(other)
    cookie = client.get_cookie("session").value
    assert other.get_cookie("session").value != cookie
    token = csrf(client, "/demo")
    assert client.get("/logout").status_code == 405
    assert client.post("/logout", data={"csrf_token": csrf(other, "/demo")}).status_code == 400
    assert client.get("/demo").status_code == 200
    result = client.post("/logout", data={"csrf_token": token})
    assert (result.status_code, result.location) == (303, "/")
    assert b"Try Demo" in client.get("/").data
    client.set_cookie("session", cookie)
    assert client.get("/demo").location == "/"
    assert other.get("/demo").status_code == 200
    assert provider[1] == []


def test_demo_entry_rejects_csrf_from_another_browser(client, provider):
    other = client.application.test_client()
    assert client.post("/demo", data={"csrf_token": csrf(other, "/")}).status_code == 400
    assert client.get("/demo").location == "/"
    assert provider[1] == []


def test_demo_session_expires_without_access_to_account(client, provider, monkeypatch):
    now = int(time.time())
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(session_store, "time", clock)
    enter_demo(client)
    now += 3599
    assert client.get("/demo").status_code == 200
    now += 1
    assert client.get("/demo").location == "/"
    assert client.get("/account").location == "/login"
    assert b"Try Demo" in client.get("/").data
    assert provider[1] == []


def test_demo_and_registered_sessions_cannot_replace_each_other(client, provider):
    guest = client.application.test_client()
    pending, requests = provider
    pending.extend([("token", 200, tokens()), ("user", 200, USER)])
    assert submit(client, "/login").location == "/account"
    with client.session_transaction() as state:
        registered_handle = state["sid"]
    enter_demo(guest)
    assert guest.get("/account").location == "/demo"
    assert b"person@example.test" not in guest.get("/demo").data
    assert client.get("/demo").location == "/account"
    token = csrf(client, "/")
    result = client.post("/demo", data={"csrf_token": token})
    assert result.location == "/account"
    for route in ("/login", "/register"):
        assert client.get(route).location == "/account"
        assert client.post(route, data={**FORM, "csrf_token": token}).location == "/account"
    with client.session_transaction() as state:
        assert state["sid"] == registered_handle
    account = client.get("/account")
    assert b"person@example.test" in account.data
    for view in (account, client.get("/")):
        assert b"My Account" in view.data and b"Log out" in view.data
        for guest_or_anonymous in (b"Demo session", b"Exit Demo", b"Try Demo", b"Log in", b"Sign up"):
            assert guest_or_anonymous not in view.data
    assert guest.get("/demo").status_code == 200
    assert [request.url.path.rsplit("/", 1)[-1] for request in requests] == ["token", "user"]


def test_demo_guest_exits_before_registering_or_logging_in(client, provider):
    enter_demo(client)
    demo_cookie = client.get_cookie("session").value
    token = csrf(client, "/demo")
    for route in ("/login", "/register"):
        assert client.get(route).location == "/demo"
        assert client.post(route, data={**FORM, "csrf_token": token}).location == "/demo"
    assert not provider[1]
    assert client.post("/logout", data={"csrf_token": token}).location == "/"
    provider[0].extend([("token", 200, tokens()), ("user", 200, USER)])
    assert submit(client, "/login").location == "/account"
    assert b"person@example.test" in client.get("/account").data
    client.set_cookie("session", demo_cookie)
    assert client.get("/demo").location == "/"
    assert client.get("/account").location == "/login"


def test_stale_registered_form_cannot_start_demo_after_expiry(client, provider, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(session_store, "time", SimpleNamespace(time=lambda: now))
    provider[0].append(("token", 200, tokens()))
    submit(client, "/login")
    token = csrf(client, "/")
    now += 3601
    response = client.post("/demo", data={"csrf_token": token})
    assert (response.status_code, response.location) == (303, "/")
    with client.session_transaction() as state:
        assert "sid" not in state
    assert b"Try Demo" in client.get("/login").data
    enter_demo(client)

def test_snap_notice_precedes_upload_submission_and_matches_guest_access(client, provider):
    pending, requests = provider
    guest = client.application.test_client()
    assert guest.post("/demo", data={"csrf_token": csrf(guest, "/")}).location == "/demo"
    pending.append(("token", 200, tokens()))
    assert submit(client, "/login").location == "/account"

    pending.append(("user", 200, USER))
    fixture_only = client.get("/snap").data
    assert b"Photo uploads are disabled" in fixture_only
    assert b"Google Gemini" not in fixture_only and b'type="file"' not in fixture_only

    client.application.config.update(ALLOW_PHOTO_UPLOADS=True, RECOGNITION_MODE="gemini")
    pending.append(("user", 200, USER))
    live = client.get("/snap").data
    assert b'type="file"' in live
    assert live.index(b"Google Gemini for analysis") < live.index(b">Analyse waste</button>")
    assert b"metadata removed" in live and b"identifiable people" in live

    guest_page = guest.get("/snap").data
    assert b"bundled sample photo and simulated recognition" in guest_page
    assert b"Google Gemini" not in guest_page and b'type="file"' not in guest_page
    assert [req.url.path for req in requests] == ["/auth/v1/token", "/auth/v1/user", "/auth/v1/user"]


def test_session_start_sweeps_bounded_batch_and_cascades_drafts(client, monkeypatch):
    app = client.application
    monkeypatch.setattr(session_store, "_EXPIRED_SESSION_BATCH", 1)
    monkeypatch.setattr(session_store, "time", SimpleNamespace(time=lambda: 100))
    first, second = ("expired-with-booking", "expired-at-cutoff")
    with app.test_request_context():
        with session_store._snap_database() as db:
            db.executemany("INSERT INTO sessions (id, token, expires) VALUES (?, ?, ?)", [
                (session_store._digest(first), b"", 98),
                (session_store._digest(second), b"", 100),
            ])
            db.executemany("INSERT INTO snap_drafts VALUES (?, ?, ?)", [
                (session_store._digest(handle), 4.0, '{"personal_booking": {"simulated": true}}')
                for handle in (first, second)
            ])
        session_store.start_demo_session()
        with session_store._snap_database() as db:
            rows = db.execute("SELECT session_id FROM snap_drafts").fetchall()
            assert rows == [(session_store._digest(second),)]
            assert not db.execute("SELECT id FROM sessions WHERE id = ?", (session_store._digest(first),)).fetchone()
        session["sid"] = second
        assert session_store.get_snap_draft() is None
        assert session_store.is_demo_session() is False
        assert "sid" not in session
        with session_store._snap_database() as db:
            assert db.execute("SELECT count(*) FROM snap_drafts").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM sessions").fetchone() == (1,)


def test_concurrent_session_cleanup_preserves_other_active_sessions(client):
    app = client.application
    with app.test_request_context():
        session_store.start_session("offline-only", int(time.time()) + 60)
        registered = session["sid"]
        expected = session_store.get_snap_write_state()
        assert expected is not None
        assert session_store.save_snap_draft(session_store.SnapDraft(4.0, {}), expected) == "saved"
        with session_store._database() as db:
            db.execute("INSERT INTO sessions (id, token, expires) VALUES (?, ?, ?)", ("stale", b"", 1))

    def start_guest(_):
        with app.test_request_context():
            session_store.start_demo_session()
            assert session_store.is_demo_session()
            assert session_store.get_snap_draft() is None
            return session["sid"]

    with ThreadPoolExecutor(max_workers=4) as workers:
        assert len(set(workers.map(start_guest, range(4)))) == 4

    with app.test_request_context():
        session["sid"] = registered
        assert session_store.access_token() == "offline-only"
        assert session_store.get_snap_draft().weight_kg == 4.0
        session_store.end_session()
        with session_store._snap_database() as db:
            assert db.execute("SELECT count(*) FROM snap_drafts").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM sessions").fetchone() == (4,)
