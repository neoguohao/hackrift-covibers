import pytest
from click.testing import CliRunner
from flask.cli import cli
from flask.testing import FlaskClient

from app import create_app


@pytest.fixture
def client() -> FlaskClient:
    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()


def test_flask_cli_discovers_application() -> None:
    result = CliRunner().invoke(cli, ["--app", "app", "routes"])

    assert result.exit_code == 0, result.output
    assert "pages.home" in result.output


def test_landing_page_loads_and_introduces_all_objectives(client: FlaskClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    html = response.get_data(as_text=True)
    assert "PrepCast + WasteMatch" in html
    assert 'id="approach"' in html
    assert 'href="#approach"' in html
    for objective in ("Prevention", "Redistribution", "Recovery"):
        assert f"<h3>{objective}</h3>" in html


@pytest.mark.parametrize(
    ("path", "mimetype"),
    [
        ("/static/css/site.css", "text/css"),
        ("/static/images/kitchen-produce.jpg", "image/jpeg"),
    ],
)
def test_landing_page_assets_are_linked_and_served(
    client: FlaskClient, path: str, mimetype: str
) -> None:
    assert path in client.get("/").get_data(as_text=True)

    with client.get(path) as response:
        assert response.status_code == 200
        assert response.mimetype == mimetype
        assert response.data
