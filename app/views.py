from flask import Blueprint, Response, current_app, make_response, render_template

from .auth import protect_auth_response

pages = Blueprint("pages", __name__)


@pages.get("/")
def home() -> Response:
    response = make_response(render_template("home.html"))
    if current_app.secret_key:
        return protect_auth_response(response)
    return response
