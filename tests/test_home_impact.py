from flask.testing import FlaskClient

from app import views


def test_home_shows_problem_and_simulated_impact(client: FlaskClient) -> None:
    html = client.get("/").get_data(as_text=True)
    assert "790,000 t" in html and "82% burned" in html
    assert "Share the truck, share the fee" in html
    assert "Simulated data" in html
    assert "S$94.13" in html and "S$25.43" in html


def test_home_still_loads_if_impact_data_fails(client: FlaskClient, monkeypatch) -> None:
    def broken():
        raise ValueError("bad data")

    monkeypatch.setattr(views, "latest_complete_week", broken)
    response = client.get("/")
    assert response.status_code == 200
    assert "Share the truck" not in response.get_data(as_text=True)


def test_signed_out_visitors_are_not_sent_to_a_login_only_page(client: FlaskClient) -> None:
    html = client.get("/").get_data(as_text=True)
    assert "See the weekly impact" not in html