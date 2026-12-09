from flask import Blueprint, Response, current_app, make_response, render_template

from .auth import protect_auth_response
from .auth.session_store import is_demo_session

pages = Blueprint("pages", __name__)


@pages.get("/")
def home() -> Response:
    response = make_response(render_template("home.html", demo_active=is_demo_session()))
    if current_app.secret_key:
        return protect_auth_response(response)
    return response
