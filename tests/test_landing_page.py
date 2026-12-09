import pytest
from click.testing import CliRunner
from flask.cli import cli
from flask.testing import FlaskClient


def test_flask_cli_discovers_application() -> None:
    result = CliRunner().invoke(cli, ["--app", "app", "routes"])

    assert result.exit_code == 0, result.output
    assert "pages.home" in result.output


def test_landing_page_previews_the_wastematch_workflow(client: FlaskClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    html = response.get_data(as_text=True)
    assert "<title>WasteMatch |" in html
    assert "Hackrift 2026 proof of concept" in html
    assert "simulated recognition and sample data" in html
    assert 'id="how-it-works"' in html
    assert html.count('href="#how-it-works"') == 2
    for feature in ("Snap", "Match", "Pool"):
        assert f"<h3>{feature}</h3>" in html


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
