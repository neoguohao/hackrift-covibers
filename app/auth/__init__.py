from functools import wraps
import re
import secrets
import time

import httpx
from flask import (
    Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
    request, session, url_for,
)
from supabase_auth.errors import AuthApiError, AuthError, AuthWeakPasswordError

from ..supabase_client import get_supabase
from .session_store import (
    access_token, end_session, get_collection_booking, is_demo_session, session_kind,
    start_demo_session, start_session,
)

auth = Blueprint("auth", __name__, template_folder="templates",
                 static_folder="static", static_url_path="/auth-assets")
UNAVAILABLE = "Authentication is temporarily unavailable. Please try again later."
CONFIRMATION = "Check your email for a confirmation link, or log in if you already have an account."


@auth.before_request
def protect_forms():
    if request.endpoint == "auth.static":
        return
    if not current_app.secret_key:
        abort(503, description=UNAVAILABLE)
    if request.method == "POST":
        expected = session.get("csrf_token")
        supplied = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
            abort(400, description="Your form has expired. Reload the page and try again.")


@auth.app_template_global()
def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@auth.after_request
def protect_auth_response(response: Response) -> Response:
    response.headers["Content-Security-Policy"] = "form-action 'self'; frame-ancestors 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@auth.app_context_processor
def session_navigation():
    return {"session_kind": session_kind(), "demo_available": bool(current_app.secret_key)}


def _auth_form(registering: bool):
    kind = session_kind()
    if kind == "registered":
        return redirect(url_for("auth.account"), 303)
    if kind == "demo":
        return redirect(url_for("auth.demo"), 303)

    template = "auth/register.html" if registering else "auth/login.html"
    if request.method != "POST":
        return render_template(template)

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    name = request.form.get("full-name", "").strip()
    error = None
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        error = "Enter a valid email address."
    elif not password:
        error = "Enter your password."
    elif registering and not 1 <= len(name) <= 200:
        error = "Enter a full name of up to 200 characters."
    elif registering and len(password) < 8:
        error = "Use at least 8 characters for your password."
    elif registering and password != request.form.get("password-confirmation"):
        error = "Your passwords must match."
    if error:
        return render_template(template, error=error), 400

    credentials = {"email": email, "password": password}
    try:
        provider = get_supabase().auth
        if registering:
            result = provider.sign_up({
                **credentials, "options": {"data": {"full_name": name}},
            })
        else:
            result = provider.sign_in_with_password(credentials)
    except AuthWeakPasswordError as exc:
        advice = {
            "length": "Choose a longer password.",
            "characters": "Use a mix of uppercase and lowercase letters, numbers, and symbols.",
            "pwned": "Choose a unique password you have never used elsewhere.",
        }
        error = " ".join(hint for reason, hint in advice.items() if reason in exc.reasons)
        return render_template(template, error=error or "Try a longer, unique password."), 400
    except AuthApiError as exc:
        if registering and exc.code in {"user_already_exists", "email_exists"}:
            flash(CONFIRMATION)
            return redirect(url_for("auth.login"), 303)
        if exc.status == 429:
            return render_template(template, error="Too many attempts. Please try again later."), 429
        if exc.status >= 500:
            return render_template(template, error=UNAVAILABLE), 503
        if registering:
            error = "Signup could not be completed. Check the details and password requirements."
        elif exc.code == "email_not_confirmed":
            error = "Confirm your email before logging in."
        else:
            error = "The email or password was incorrect."
        return render_template(template, error=error), 400
    except (AuthError, httpx.RequestError, ValueError):
        return render_template(template, error=UNAVAILABLE), 503

    if result.session is None:
        if registering:
            flash(CONFIRMATION)
            return redirect(url_for("auth.login"), 303)
        return render_template(template, error=UNAVAILABLE), 503
    expires_at = result.session.expires_at
    if expires_at is None:
        expires_at = int(time.time()) + result.session.expires_in
    start_session(result.session.access_token, expires_at)
    return redirect(url_for("auth.account"), 303)


@auth.route("/login", methods=["GET", "POST"])
def login():
    return _auth_form(registering=False)


@auth.route("/register", methods=["GET", "POST"])
def register():
    return _auth_form(registering=True)


def login_required(view):
    """Expose a provider-verified user as g.user for this request."""
    @wraps(view)
    def protected(*args, **kwargs):
        token = access_token()
        if not token:
            if is_demo_session():
                return redirect(url_for("auth.demo"))
            return redirect(url_for("auth.login"))
        try:
            identity = get_supabase().auth.get_user(token)
        except AuthApiError as exc:
            if exc.status not in (400, 401, 403, 404):
                abort(503, description=UNAVAILABLE)
            identity = None
        except (AuthError, httpx.RequestError, ValueError):
            abort(503, description=UNAVAILABLE)
        if not identity or not identity.user:
            end_session()
            return redirect(url_for("auth.login"))
        g.user = identity.user
        return view(*args, **kwargs)
    return protected


@auth.get("/account")
@login_required
def account():
    return render_template("auth/account.html", user=g.user)


@auth.get("/demo")
def demo():
    kind = session_kind()
    if kind == "registered":
        return redirect(url_for("auth.account"))
    if kind == "anonymous":
        return redirect(url_for("pages.home"))
    return render_template("auth/demo.html", active_booking=get_collection_booking())


@auth.post("/demo")
def start_demo():
    had_session = "sid" in session
    kind = session_kind()
    if kind == "registered":
        return redirect(url_for("auth.account"), 303)
    if kind == "anonymous":
        # An expired session requires a fresh visit and a deliberate demo entry.
        if had_session:
            return redirect(url_for("pages.home"), 303)
        start_demo_session()
    return redirect(url_for("auth.demo"), 303)


@auth.post("/logout")
def logout():
    if is_demo_session():
        end_session()
        return redirect(url_for("pages.home"), 303)
    token = access_token()
    end_session()
    if token:
        try:
            get_supabase().auth.admin.sign_out(token, scope="local")
        except (AuthError, httpx.RequestError, ValueError):
            flash("You are logged out here. Supabase could not confirm remote sign-out.")
    return redirect(url_for("auth.login"), 303)
