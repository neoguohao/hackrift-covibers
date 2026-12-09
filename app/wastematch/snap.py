"""Snap form, recognition submission and session-scoped draft."""

import math
from pathlib import Path

from flask import Blueprint, current_app, redirect, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from ..auth import login_required, protect_auth_response, protect_forms
from ..auth.session_store import SnapDraft, get_snap_draft, is_demo_session, save_snap_draft
from . import ai

snap = Blueprint("snap", __name__, template_folder="templates", static_folder="static",
                 static_url_path="/snap-assets")
SAMPLE_IMAGE = "images/kitchen-produce.jpg"
MAX_WEIGHT_KG = 1000
MAX_REQUEST_BYTES = ai.MAX_IMAGE_BYTES + 64 * 1024

snap.after_request(protect_auth_response)


@snap.route("/snap", methods=["GET", "POST"])
def index():
    if is_demo_session():
        return _form(demo=True)
    return _registered_form()


@login_required
def _registered_form():
    return _form(demo=False)


def _form(demo: bool):
    if request.method != "POST":
        return _render(demo, draft=get_snap_draft())

    request.max_content_length = MAX_REQUEST_BYTES
    protect_forms()
    weight_text = request.form.get("weight_kg", "")
    source = request.form.get("photo_source", "")
    try:
        weight = _weight_kg(weight_text)
        image = _image_bytes(source, demo)
        result = ai.analyse_mock_photo(image) if source == "sample" else ai.analyse_photo(image)
    except ValueError as error:
        return _render(demo, error=str(error), weight_text=weight_text, source=source), 400

    if not save_snap_draft(SnapDraft(weight, result)):
        return redirect(url_for("auth.login"), 303)
    return redirect(url_for("snap.index"), 303)


def _weight_kg(text: str) -> float:
    if not text.strip():
        raise ValueError("Enter the waste weight in kilograms.")
    try:
        weight = float(text)
    except ValueError:
        raise ValueError("Enter a numeric weight in kilograms.") from None
    if not math.isfinite(weight) or not 0 < weight <= MAX_WEIGHT_KG:
        raise ValueError(f"Enter a weight greater than 0 kg and up to {MAX_WEIGHT_KG:,} kg.")
    return weight


def _image_bytes(source: str, demo: bool) -> bytes:
    photo = request.files.get("photo")
    if demo and (source != "sample" or request.files):
        raise ValueError("Demo guests can analyse the bundled sample photo only.")
    if source == "sample":
        return (Path(current_app.static_folder) / SAMPLE_IMAGE).read_bytes()
    if source != "upload" or not photo:
        raise ValueError("Select a waste photo or use the bundled sample.")
    return photo.stream.read(ai.MAX_IMAGE_BYTES + 1)


@snap.errorhandler(RequestEntityTooLarge)
def _upload_too_large(_error):
    return _render(is_demo_session(), error="Upload a photo no larger than 5 MiB."), 413


def _render(demo: bool, *, draft=None, error=None, weight_text="", source="upload"):
    return render_template(
        "snap/index.html", demo=demo, draft=draft, error=error, weight_text=weight_text,
        source=source, max_weight=MAX_WEIGHT_KG, sample_image=SAMPLE_IMAGE,
    )
