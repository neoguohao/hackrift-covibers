import re

import click
import httpx
from flask import Flask, current_app, g
from flask.cli import with_appcontext
from supabase import Client, create_client
from supabase.client import ClientOptions


def init_supabase(app: Flask) -> None:
    app.teardown_appcontext(_close_http_client)
    app.cli.add_command(check_supabase)


def get_supabase() -> Client:
    """Reuse a client within one Flask context and release it at teardown."""
    if "supabase_client" not in g:
        url, key = _supabase_settings()
        g.supabase_client = create_client(
            url,
            key,
            options=ClientOptions(
                auto_refresh_token=False,
                persist_session=False,
                httpx_client=_get_http_client(),
            ),
        )
    return g.supabase_client


def _supabase_settings() -> tuple[str, str]:
    try:
        url = httpx.URL(current_app.config["SUPABASE_URL"] or "")
    except httpx.InvalidURL:
        raise ValueError("Set SUPABASE_URL to the HTTPS Supabase project origin.") from None

    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ValueError("Set SUPABASE_URL to the HTTPS Supabase project origin.")

    key = current_app.config["SUPABASE_PUBLISHABLE_KEY"] or ""
    if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key):
        raise ValueError("Set SUPABASE_PUBLISHABLE_KEY to the project's publishable key.")

    return str(url).rstrip("/"), key


def _get_http_client() -> httpx.Client:
    if "supabase_http" not in g:
        g.supabase_http = httpx.Client(timeout=5.0, follow_redirects=False)
    return g.supabase_http


def _close_http_client(_error: BaseException | None) -> None:
    transport = g.pop("supabase_http", None)
    if transport is not None:
        transport.close()


@click.command("check-supabase")
@with_appcontext
def check_supabase() -> None:
    """Check the configured Supabase project without reading or writing data."""
    try:
        url, key = _supabase_settings()
    except ValueError as error:
        raise click.ClickException(str(error)) from None

    if not current_app.secret_key:
        raise click.ClickException("Set FLASK_SECRET_KEY before running the check.")

    try:
        response = _get_http_client().get(f"{url}/auth/v1/health", headers={"apikey": key})
    except httpx.RequestError:
        raise click.ClickException("Could not reach the Supabase health endpoint.") from None

    if response.status_code != 200:
        raise click.ClickException(f"Supabase health check returned HTTP {response.status_code}.")

    click.echo("Supabase health check passed (HTTP 200).")
