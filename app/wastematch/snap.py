"""Snap form, recognition submission and session-scoped draft."""

from functools import wraps
import csv
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from ..auth import login_required, protect_auth_response, protect_forms
from ..auth.session_store import (
    SnapDraft, get_sample_outlet, get_snap_draft, get_snap_write_state, is_demo_session,
    save_collection_state, save_snap_draft, select_snap_category, set_sample_outlet,
)
from . import ai
from .analytics import sample_summary
from .contracts import WASTE_TYPES
from .impact import impact_summary
from .matching import match_recyclers
from .collection import DEMO_OUTLET_ID, outlet_options, pool_recycler_terms
from .pooling import dataset_pool_view, dataset_pools, sample_pool
from .simulation import latest_complete_week
from .upload_limits import upload_slot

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
    expected = get_snap_write_state()
    if expected is None:
        return redirect(url_for("auth.login"), 303)
    weight_text = request.form.get("weight_kg", "")
    source = request.form.get("photo_source", "")
    try:
        weight = _weight_kg(weight_text)
        if not demo and source == "upload" and not current_app.config["ALLOW_PHOTO_UPLOADS"]:
            return _render(demo, error="Photo uploads are disabled. Use the bundled sample photo.",
                           weight_text=weight_text, source=source), 403
        image = _image_bytes(source, demo)
        if source == "sample":
            result = ai.analyse_mock_photo(image)
        else:
            with upload_slot(session["sid"]) as allowed:
                if not allowed:
                    return _render(demo, error="Photo analysis is busy. Wait a minute and try again.",
                                   weight_text=weight_text, source=source), 429, {"Retry-After": "60"}
                result = ai.analyse_photo(image)
    except sqlite3.Error:
        current_app.logger.warning("Upload limits could not be enforced")
        return _render(demo, error="Photo uploads are temporarily unavailable. Try the sample photo.",
                       weight_text=weight_text, source=source), 503
    except ValueError as error:
        return _render(demo, error=str(error), weight_text=weight_text, source=source), 400

    approved_sample = source == "sample" and hashlib.sha256(image).hexdigest() == ai.DEMO_SHA256
    try:
        saved = save_snap_draft(SnapDraft(weight, result, approved_sample=approved_sample), expected)
    except sqlite3.OperationalError as error:
        if (getattr(error, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        abort(503, description="Snap could not save this result. Review your current result before analysing again.")
    if saved == "inactive":
        return redirect(url_for("auth.login"), 303)
    if saved == "stale":
        return _render(
            demo, error="Your Snap or collection details changed during analysis. This result was discarded.",
            weight_text=weight_text, source=source, show_current_result=True,
        ), 409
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
        override = category if category != context["recognised_category"] else None
        selection_changed = (override != context["manual_category"]
                             or needs_confirmation != draft.food_confirmed)
        if ((request.form.get("revision") or None) != draft.revision
                or not select_snap_category(
                    override, draft.revision, food_confirmed=needs_confirmation,
                    selection_changed=selection_changed,
                )):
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
    view = _collection_view(draft, context, demo)
    personal = view.get("personal")
    offer = None
    if personal or not view.get("adjusted"):
        offer = _booking_offer(view["scenario"], view.get("period"), personal and draft.contribution)
    if request.method == "POST":
        return _confirm_booking(view, offer, draft)
    return render_template("snap/pool.html", draft=draft, offer=offer, **view, **context)


@snap.post("/pool/contribution")
@_draft_access
def confirm_contribution(demo: bool):
    protect_forms()
    draft = get_snap_draft()
    if draft is None:
        abort(400, "Analyse an eligible food waste photo first.")
    context = _draft_context(draft)
    _, associated = _sample_outlets(demo)
    key = _contribution_key(draft, context, associated)
    if not key:
        abort(400, "Choose an outlet and analyse a clean photo for this food waste category.")
    if request.form.get("contribution") != key:
        abort(409, "This simulation changed. Return to Pool and confirm it again.")
    _, groups, before = _dataset_view(context["effective_category"], associated["outlet_id"])
    if not groups or before is None:
        abort(400, "This sample outlet has no matching pool for the selected category.")
    if not save_collection_state(draft.revision, key):
        abort(409, "This submission changed. Return to Pool and confirm it again.")
    return redirect(url_for("snap.pool"), 303)


def _sample_outlets(demo):
    try:
        rows = outlet_options()
        choices = {key: {"outlet_id": key, "name": name} for key, name in rows}
        if len(rows) != len(choices) or any(not key or not key.strip() for key in choices):
            raise ValueError("Invalid sample outlet IDs")
    except (OSError, ValueError, KeyError, csv.Error):
        current_app.logger.warning("Sample outlets could not be loaded")
        return {}, None
    selected = choices.get(get_sample_outlet())
    if selected is None and demo:
        selected = choices.get(DEMO_OUTLET_ID)
    return choices, selected


@snap.route("/outlet", methods=["GET", "POST"])
@_draft_access
def outlet(demo: bool):
    if request.method == "POST":
        protect_forms()
    choices, selected = _sample_outlets(demo)
    error = None
    if request.method == "POST":
        outlet_id = request.form.get("outlet_id")
        if outlet_id not in choices:
            error = "Choose an outlet from the sample list."
        elif set_sample_outlet(outlet_id):
            return redirect(url_for("snap.outlet"), 303)
        else:
            return redirect(url_for("auth.login"), 303)
    return render_template("snap/outlet.html", choices=choices.values(), selected=selected, error=error), 400 if error else 200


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


def _booking_offer(scenario, period, contribution=None):
    # Only dataset pools have validated, category-specific fee terms and a period.
    if not (period and scenario and scenario["ready"]
            and scenario["total_kg"] >= scenario["min_load_kg"]):
        return None
    payload = [period, {key: value for key, value in scenario.items() if key != "is_mine"}]
    if contribution:
        payload.append(contribution)
    return _scenario_digest(payload)


def _confirm_booking(view, offer, draft=None):
    if not offer or request.form.get("offer") != offer or request.form.get("confirm") != "yes":
        retry_url = (url_for("snap.sample_collection") if draft is None
                     else url_for("snap.pool", **view["selection"]))
        return render_template("snap/collection_changed.html", retry_url=retry_url), 400
    scenario = view["scenario"]
    if view.get("personal"):
        snapshot = {
            "offer": offer, "scenario": scenario, "period": view["period"],
            "personal": view["personal"], "summary": impact_summary([scenario], pool_recycler_terms()),
        }
        if not save_collection_state(draft.revision, draft.contribution, booking=snapshot):
            return render_template("snap/collection_changed.html", retry_url=url_for("snap.pool")), 409
        booking = {"personal": True, "offer": offer}
    else:
        booking = {"category": scenario["waste_type"], "pool": view["selection"]["pool"], "offer": offer}
    # A refresh or replay for the same pool identifies the same simulation.
    if session.get("collection_booking") != booking:
        session["collection_booking"] = booking
        session["collection_playback_id"] = secrets.token_urlsafe(16)
    return redirect(url_for("snap.tracking"), 303)


@snap.get("/collection/tracking")
@_draft_access
def tracking(demo: bool):
    booking = session.get("collection_booking")
    if not booking:
        return redirect(url_for("snap.sample_collection"))
    personal = booking.get("personal")
    if personal:
        snapshot = _booked_personal(booking)
        if not snapshot:
            return _stale_booking()
        scenario, period = snapshot["scenario"], snapshot["period"]
    else:
        period, groups = _dataset_collection(booking["category"])
        index = booking["pool"] - 1
        if not groups or index >= len(groups) or _booking_offer(groups[index], period) != booking["offer"]:
            abort(409, "This sample pool changed. Review the current collection scenario.")
        scenario = groups[index]
    stops = sorted(scenario["outlet_details"], key=lambda outlet: outlet["id"])
    # One illustrative clock, advancing five simulated minutes per four seconds of playback.
    schedule = [{**outlet, "arrival": 9 * 60 + stop * 5, "elapsed": stop * 4000}
                for stop, outlet in enumerate(stops, start=1)]
    playback_id = session.get("collection_playback_id", booking["offer"])
    playback_key = hashlib.sha256(f"{session['sid']}:{playback_id}".encode()).hexdigest()
    return render_template("snap/tracking.html", scenario=scenario, schedule=schedule, personal_booking=personal,
                           period=period, playback_key=playback_key, category_names=CATEGORY_NAMES)


@snap.get("/collection/impact")
@_draft_access
def booked_impact(demo: bool):
    snapshot = _booked_personal(session.get("collection_booking", {}))
    if not snapshot:
        return _stale_booking()
    return render_template("snap/analytics.html", booked=True, category_names=CATEGORY_NAMES,
                           **{key: snapshot[key] for key in ("scenario", "period", "personal", "summary", "source")})


def _booked_personal(booking):
    if not booking.get("personal"):
        return None
    draft = get_snap_draft()
    snapshot = draft.personal_booking if draft else None
    if not snapshot or snapshot["offer"] != booking["offer"]:
        return None
    return {**snapshot, "source": _draft_context(draft)["source"]}


def _stale_booking():
    return render_template("snap/collection_changed.html"), 409


@snap.get("/analytics")
@_draft_access
def analytics(demo: bool):
    draft = get_snap_draft()
    if draft is None:
        return render_template("snap/analytics.html", draft=None)
    context = _draft_context(draft)
    if context["non_food"]:
        return redirect(url_for("snap.results"))
    view = _collection_view(draft, context, demo)
    scenario = view["scenario"]
    summary = None
    if scenario and scenario["ready"]:
        summary = (
            sample_summary(scenario) if view["walkthrough"]
            else impact_summary([scenario], pool_recycler_terms())
        )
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


def _scenario_digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _contribution_key(draft, context, associated):
    category = context["effective_category"]
    weight = draft.weight_kg
    if not (associated and draft.revision and category in FOOD_CATEGORIES
            and category == context["recognised_category"]
            and type(weight) in (int, float) and math.isfinite(weight) and 0 < weight <= MAX_WEIGHT_KG
            and draft.recognition.get("clean_enough") is True and not draft.recognition.get("contaminants")
            and (context["source"] == "gemini" or (context["source"] == "mock" and draft.approved_sample))):
        return None
    return _scenario_digest([session["sid"], draft.revision, associated["outlet_id"], category, weight])


def _collection_view(draft, context, demo):
    category = context["effective_category"]
    mode = request.args.get("view")
    if mode == "walkthrough":
        return {"scenario": sample_pool(category), "walkthrough": True,
                "selection": {"view": "walkthrough"}}
    _, associated = _sample_outlets(demo)
    outlet_id = associated["outlet_id"] if associated else None
    contribution = _contribution_key(draft, context, associated)
    adjusted = bool(mode != "dataset" and contribution and contribution == draft.contribution)
    period, groups, before = _dataset_view(category, outlet_id, draft.weight_kg if adjusted else 0)
    if adjusted and before is None:
        # An additional contribution augments only an existing fictional membership.
        adjusted = False
        period, groups, before = _dataset_view(category, outlet_id)
    if groups is None:
        return {"scenario": None, "data_error": True, "selection": {}}
    associated_pool = next((i for i, group in enumerate(groups, start=1) if group.get("is_mine")), None)
    try:
        index = int(request.args.get("pool", associated_pool or 1)) - 1
    except ValueError:
        abort(404)
    if index < 0 or index >= max(1, len(groups)):
        abort(404)
    scenario = groups[index] if groups else None
    selection = {"pool": index + 1}
    if mode == "dataset":
        selection["view"] = "dataset"
    personal = None
    if adjusted and scenario and scenario.get("is_mine"):
        outlet = next(row for row in scenario["outlet_details"] if row["id"] == outlet_id)
        personal = {
            "outlet": outlet, "extra_kg": draft.weight_kg, "before": before,
            "existing_kg": float(Decimal(str(outlet["kg"])) - Decimal(str(draft.weight_kg))),
        }
    show_contribution = (associated_pool == selection["pool"] and before is not None
                         and not adjusted and mode != "dataset")
    return {"scenario": scenario, "walkthrough": False, "groups": groups, "period": period,
            "selection": selection, "associated_pool": associated_pool, "associated": associated,
            "contribution_offer": contribution if show_contribution else None,
            "adjusted": adjusted, "personal": personal}


def _dataset_view(category, outlet_id, extra=0):
    try:
        return dataset_pool_view(category, outlet_id, extra)
    except (OSError, ValueError, KeyError, csv.Error):
        current_app.logger.warning("Personal collection data could not be validated")
        return None, None, None


def _dataset_collection(category, outlet_id=None):
    try:
        return dataset_pools(category, outlet_id)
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
    if (not non_food and (complete or draft.food_confirmed)
            and draft.manual_category in FOOD_CATEGORIES and draft.manual_category != recognised):
        manual = draft.manual_category
    confirmed_unchanged = (
        recognised in FOOD_CATEGORIES and manual is None
        and (draft.category_confirmed or draft.manual_category == recognised)
    )
    return {
        "source": source if complete else "unavailable",
        "recognised_category": recognised,
        "effective_category": None if non_food else manual or recognised,
        "manual_category": manual,
        "non_food": non_food,
        "category_changed": manual is not None and recognised is not None,
        "confirmed_unchanged": confirmed_unchanged,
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
        if any(file.filename or file.stream.read(1) for _, file in request.files.items(multi=True)):
            raise ValueError("Remove the uploaded file to use the bundled sample photo.")
        return (Path(current_app.static_folder) / SAMPLE_IMAGE).read_bytes()
    if source != "upload" or not photo:
        raise ValueError("Select a waste photo or use the bundled sample.")
    return photo.stream.read(ai.MAX_IMAGE_BYTES + 1)


@snap.errorhandler(RequestEntityTooLarge)
def _upload_too_large(_error):
    if request.endpoint == "snap.results":
        return "The category form is too large.", 413
    return _render(is_demo_session(), error="Upload a photo no larger than 5 MiB."), 413


def _render(demo: bool, *, error=None, weight_text="", source="upload", show_current_result=False):
    return render_template(
        "snap/index.html", demo=demo, error=error, weight_text=weight_text,
        source=source, max_weight=MAX_WEIGHT_KG, sample_image=SAMPLE_IMAGE,
        show_current_result=show_current_result,
        allow_uploads=not demo and current_app.config["ALLOW_PHOTO_UPLOADS"],
    )
