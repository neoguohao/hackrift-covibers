from flask import Blueprint, Response, render_template

auth = Blueprint(
    "auth",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/auth-assets",
)


@auth.after_request
def block_form_submission(response: Response) -> Response:
    """Prevent the browser from submitting preview forms."""
    response.headers["Content-Security-Policy"] = "form-action 'none'"
    return response


@auth.get("/login")
def login() -> str:
    return render_template("auth/login.html")


@auth.get("/register")
def register() -> str:
    return render_template("auth/register.html")
