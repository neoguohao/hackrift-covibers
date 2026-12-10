import re

import pytest
from flask.testing import FlaskClient


def test_landing_page_links_to_auth_pages(client: FlaskClient) -> None:
    html = client.get("/").get_data(as_text=True)

    assert 'href="/login"' in html
    assert 'href="/register"' in html
    assert "/auth-assets/" not in html


@pytest.mark.parametrize(
    ("path", "alternate_path", "fields"),
    [
        ("/login", "/register", (("email", "email"), ("password", "password"))),
        (
            "/register",
            "/login",
            (
                ("full-name", "text"),
                ("email", "email"),
                ("password", "password"),
                ("password-confirmation", "password"),
            ),
        ),
    ],
)
def test_auth_form_displays_labelled_fields_and_csrf_protection(
    client: FlaskClient,
    path: str,
    alternate_path: str,
    fields: tuple[tuple[str, str], ...],
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert "form-action 'self'" in response.headers["Content-Security-Policy"]
    html = response.get_data(as_text=True)
    assert f"<title>{'Log in' if path == '/login' else 'Sign up'} | WasteMatch</title>" in html
    assert 'class="brand" href="/"' in html
    assert 'type="hidden" name="csrf_token"' in html
    assert f'href="{alternate_path}"' in html
    assert 'type="submit" disabled' not in html

    inputs = re.findall(r"<input id=[^>]*>", html)
    assert len(inputs) == len(fields)
    for input_tag, (field_id, field_type) in zip(inputs, fields):
        assert f'id="{field_id}"' in input_tag
        assert f'type="{field_type}"' in input_tag
        assert f'name="{field_id}"' in input_tag
        assert f'<label for="{field_id}">' in html
        if field_type == "password":
            assert f'aria-controls="{field_id}"' in html


@pytest.mark.parametrize("path", ["/login", "/register", "/logout", "/demo"])
def test_auth_routes_reject_posts_without_csrf(client: FlaskClient, path: str) -> None:
    assert client.post(path).status_code == 400


@pytest.mark.parametrize(
    "path",
    ["/auth-assets/auth.css", "/auth-assets/password-visibility.js"],
)
def test_auth_assets_are_linked_and_served(client: FlaskClient, path: str) -> None:
    assert path in client.get("/login").get_data(as_text=True)
    assert path in client.get("/register").get_data(as_text=True)

    with client.get(path) as response:
        assert response.status_code == 200
        assert response.data
