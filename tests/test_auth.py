import re

import pytest
from flask.testing import FlaskClient


def test_landing_page_links_to_auth_previews(client: FlaskClient) -> None:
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
def test_auth_preview_displays_labelled_fields_and_blocks_submission(
    client: FlaskClient,
    path: str,
    alternate_path: str,
    fields: tuple[tuple[str, str], ...],
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert response.headers["Content-Security-Policy"] == "form-action 'none'"
    html = response.get_data(as_text=True)
    assert "Authentication will be enabled in Stage 1D." in html
    assert 'aria-describedby="auth-notice"' in html
    assert f'href="{alternate_path}"' in html
    assert 'type="submit" disabled' in html

    inputs = re.findall(r"<input\b[^>]*>", html)
    assert len(inputs) == len(fields)
    for input_tag, (field_id, field_type) in zip(inputs, fields):
        assert f'id="{field_id}"' in input_tag
        assert f'type="{field_type}"' in input_tag
        assert "name=" not in input_tag
        assert f'<label for="{field_id}">' in html
        if field_type == "password":
            assert f'aria-controls="{field_id}"' in html


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_auth_routes_reject_post_requests(client: FlaskClient, path: str) -> None:
    assert client.post(path).status_code == 405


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
