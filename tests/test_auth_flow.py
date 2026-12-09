import json
import re
import time

import httpx
import pytest
from flask import g

from app import create_app, supabase_client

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
