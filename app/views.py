import csv

from flask import Blueprint, Response, current_app, make_response, render_template

from .auth import protect_auth_response
from .wastematch.simulation import latest_complete_week

pages = Blueprint("pages", __name__)


@pages.get("/")
def home() -> Response:
    try:
        week = latest_complete_week()
    except (OSError, ValueError, TypeError, KeyError, csv.Error):
        current_app.logger.warning("Home impact figures could not be loaded")
        week = None  # the impact strip is hidden; the rest of the page still works
    response = make_response(render_template("home.html", week=week))
    if current_app.secret_key:
        return protect_auth_response(response)
    return response