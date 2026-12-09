"""Snap form, recognition submission and session-scoped draft."""

from functools import wraps
import csv
import hashlib
import json
import math
from pathlib import Path

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from ..auth import login_required, protect_auth_response, protect_forms
from ..auth.session_store import (
    SnapDraft, get_snap_draft, is_demo_session, save_snap_draft, select_snap_category,
)
from . import ai
from .analytics import sample_summary
from .contracts import WASTE_TYPES
from .impact import impact_summary
from .matching import match_recyclers
from .pooling import dataset_pools, sample_pool
from .simulation import latest_complete_week

snap = Blueprint("snap", __name__, template_folder="templates", static_folder="static",
                 static_url_path="/snap-assets")
SAMPLE_IMAGE = "images/kitchen-produce.jpg"
MAX_WEIGHT_KG = 1000
MAX_REQUEST_BYTES = ai.MAX_IMAGE_BYTES + 64 * 1024
CATEGORY_NAMES = {
    "coffee_grounds": "Coffee grounds",
    "bread": "Bread",
    "okara": "Okara",
    "spent_grain": "Spent grain",
    "fruit_veg": "Fruit and vegetables",
    "cooked_mixed": "Mixed cooked food",
    "not_food": "Non-food waste",
}
FOOD_CATEGORIES = tuple(category for category in WASTE_TYPES if category != "not_food")
REPLACE_PHOTO = "Non-food items are outside the scope of food waste collection. Replace this photo with a photo of food waste."

@snap.after_request
def _protect_feature_response(response):
    protect_auth_response(response)
    if request.endpoint in ("snap.pool", "snap.sample_collection", "snap.tracking"):
        # OpenStreetMap tile requests receive the site origin only.
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def _draft_access(view):
    registered = login_required(view)

    @wraps(view)
    def protected():
        if is_demo_session():
            return view(demo=True)
        return registered(demo=False)

    return protected


@snap.route("/snap", methods=["GET", "POST"])
@_draft_access
def index(demo: bool):
    if request.method != "POST":
        return _render(demo)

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
    return redirect(url_for("snap.results"), 303)


@snap.route("/snap/results", methods=["GET", "POST"])
@_draft_access
def results(demo: bool):
    if request.method == "POST":
        protect_forms()
    draft = get_snap_draft()
    if draft is None:
        return render_template("snap/results.html", draft=None)
    if request.method == "POST":
        context = _draft_context(draft)
        if context["non_food"]:
            return _render_results(draft, demo, error=REPLACE_PHOTO), 400
        category = request.form.get("category")
        if category not in FOOD_CATEGORIES:
            return _render_results(draft, demo, error="Choose one of the listed food waste categories."), 400
        needs_confirmation = context["source"] == "unavailable"
        if needs_confirmation and request.form.get("food_confirmed") != "yes":
            return _render_results(draft, demo, error="Confirm this photo shows food waste, or replace it."), 400
        if ((request.form.get("revision") or None) != draft.revision
                or not select_snap_category(category, draft.revision, food_confirmed=needs_confirmation)):
            return _render_results(draft, demo, error="The photo changed. Reload the results and confirm the category again."), 409
        return redirect(url_for("snap.results"), 303)
    return _render_results(draft, demo)


@snap.get("/match")
@_draft_access
def match(demo: bool):
    draft = get_snap_draft()
    if draft is None:
        return render_template("snap/match.html", draft=None)
    context = _draft_context(draft)
    if context["non_food"]:
        return redirect(url_for("snap.results"))
    category = context["effective_category"]
    return render_template(
        "snap/match.html", draft=draft, demo=demo,
        matches=match_recyclers(category) if category else [], **context,
    )


@snap.route("/pool", methods=["GET", "POST"])
@_draft_access
def pool(demo: bool):
    if request.method == "POST":
        protect_forms()
    draft = get_snap_draft()
    if draft is None:
        if request.method == "POST":
            abort(400)
        return render_template("snap/pool.html", draft=None)
    context = _draft_context(draft)
    if context["non_food"]:
        if request.method == "POST":
            abort(400)
        return redirect(url_for("snap.results"))
    view = _collection_view(context["effective_category"])
    offer = _booking_offer(view["scenario"], view.get("period"))
    if request.method == "POST":
        return _confirm_booking(view, offer)
    return render_template("snap/pool.html", draft=draft, offer=offer, **view, **context)


@snap.route("/pool/sample", methods=["GET", "POST"])
@_draft_access
def sample_collection(demo: bool):
    if request.method == "POST":
        protect_forms()
    if "pool" in request.args or "view" in request.args:
        abort(404)
    period, groups = _dataset_collection("coffee_grounds")
    view = {"period": period, "scenario": None}
    for number, scenario in enumerate(groups or (), start=1):
        offer = _booking_offer(scenario, period)
        if offer:
            view.update(scenario=scenario, selection={"pool": number})
            if request.method == "POST":
                return _confirm_booking(view, offer)
            return render_template("snap/pool.html", independent=True, offer=offer,
                                   category_names=CATEGORY_NAMES, **view)
    if request.method == "POST":
        abort(400)
    return render_template("snap/pool.html", independent=True, **view)


def _booking_offer(scenario, period):
    # Only dataset pools have validated, category-specific fee terms and a period.
    if not (period and scenario and scenario["ready"]
            and scenario["total_kg"] >= scenario["min_load_kg"]):
        return None
    return hashlib.sha256(json.dumps([period, scenario], sort_keys=True).encode()).hexdigest()


def _confirm_booking(view, offer):
    if not offer or request.form.get("offer") != offer or request.form.get("confirm") != "yes":
        abort(400, "Review an eligible sample pool and confirm the simulated booking.")
    booking = {"category": view["scenario"]["waste_type"], "pool": view["selection"]["pool"], "offer": offer}
    # A refresh or replay for the same pool identifies the same simulation.
    if session.get("collection_booking") != booking:
        session["collection_booking"] = booking
    return redirect(url_for("snap.tracking"), 303)


@snap.get("/collection/tracking")
@_draft_access
def tracking(demo: bool):
    booking = session.get("collection_booking")
    if not booking:
        return redirect(url_for("snap.sample_collection"))
    period, groups = _dataset_collection(booking["category"])
    index = booking["pool"] - 1
    if not groups or index >= len(groups) or _booking_offer(groups[index], period) != booking["offer"]:
        abort(409, "This sample pool changed. Review the current collection scenario.")
    scenario = groups[index]
    stops = sorted(scenario["outlet_details"], key=lambda outlet: outlet["id"])
    # One illustrative clock, advancing five simulated minutes per four seconds of playback.
    schedule = [{**outlet, "arrival": 9 * 60 + stop * 5, "elapsed": stop * 4000}
                for stop, outlet in enumerate(stops, start=1)]
    playback_key = hashlib.sha256(f"{session['sid']}:{booking['offer']}".encode()).hexdigest()
    return render_template("snap/tracking.html", scenario=scenario, schedule=schedule,
                           period=period, playback_key=playback_key, category_names=CATEGORY_NAMES)


@snap.get("/analytics")
@_draft_access
def analytics(demo: bool):
    draft = get_snap_draft()
    if draft is None:
        return render_template("snap/analytics.html", draft=None)
    context = _draft_context(draft)
    if context["non_food"]:
        return redirect(url_for("snap.results"))
    view = _collection_view(context["effective_category"])
    scenario = view["scenario"]
    summary = None
    if scenario and scenario["ready"]:
        summary = sample_summary(scenario) if view["walkthrough"] else impact_summary([scenario])
    return render_template(
        "snap/analytics.html", draft=draft, summary=summary, **view, **context,
    )


@snap.get("/analytics/weekly")
@_draft_access
def weekly_analytics(demo: bool):
    try:
        week = latest_complete_week()
    except (OSError, ValueError, TypeError, KeyError, csv.Error):
        current_app.logger.warning("Weekly simulation data could not be loaded or validated")
        return render_template("snap/weekly_analytics.html", unavailable=True), 503
    return render_template("snap/weekly_analytics.html", week=week)


def _collection_view(category):
    if request.args.get("view") == "walkthrough":
        return {"scenario": sample_pool(category), "walkthrough": True,
                "selection": {"view": "walkthrough"}}
    period, groups = _dataset_collection(category)
    if groups is None:
        return {"scenario": None, "data_error": True, "selection": {}}
    try:
        index = int(request.args.get("pool", 1)) - 1
    except ValueError:
        abort(404)
    if index < 0 or index >= max(1, len(groups)):
        abort(404)
    return {"scenario": groups[index] if groups else None, "walkthrough": False,
            "groups": groups, "period": period, "selection": {"pool": index + 1}}


def _dataset_collection(category):
    try:
        return dataset_pools(category)
    except (OSError, ValueError, KeyError, csv.Error):
        current_app.logger.warning("Simulated collection data could not be validated")
        return None, None


def _render_results(draft: SnapDraft, demo: bool, *, error=None):
    return render_template(
        "snap/results.html", draft=draft, categories=FOOD_CATEGORIES, error=error, demo=demo,
        replace_photo=REPLACE_PHOTO,
        **_draft_context(draft),
    )


def _draft_context(draft: SnapDraft):
    recognition = draft.recognition
    contaminants = recognition.get("contaminants")
    tip = recognition.get("tip")
    source = recognition.get("source")
    complete = (
        (source == "gemini" and recognition.get("ai_ok") is True
         or source == "mock" and recognition.get("ai_ok") is False)
        and recognition.get("waste_type") in WASTE_TYPES
        and isinstance(contaminants, list)
        and all(isinstance(item, str) and item.strip() for item in contaminants)
        and isinstance(tip, str) and bool(tip.strip())
        and type(recognition.get("clean_enough")) is bool
    )
    recognised = recognition["waste_type"] if complete else None
    non_food = recognised == "not_food"
    manual = None
    if not non_food and (complete or draft.food_confirmed) and draft.manual_category in FOOD_CATEGORIES:
        manual = draft.manual_category
    return {
        "source": source if complete else "unavailable",
        "recognised_category": recognised,
        "effective_category": None if non_food else manual or recognised,
        "manual_category": manual,
        "non_food": non_food,
        "category_changed": manual is not None and manual != recognised,
        "category_names": CATEGORY_NAMES,
    }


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
    if request.endpoint == "snap.results":
        return "The category form is too large.", 413
    return _render(is_demo_session(), error="Upload a photo no larger than 5 MiB."), 413


def _render(demo: bool, *, error=None, weight_text="", source="upload"):
    return render_template(
        "snap/index.html", demo=demo, error=error, weight_text=weight_text,
        source=source, max_weight=MAX_WEIGHT_KG, sample_image=SAMPLE_IMAGE,
    )
