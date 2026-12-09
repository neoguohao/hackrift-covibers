"""Photo recognition for WasteMatch, with explicit demo and provider modes."""

import asyncio
import csv
from datetime import date, timedelta
import hashlib
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import re
import time

from flask import current_app
from google import genai
from google.genai import errors, types
import httpx
from PIL import Image

from .contracts import (
    WASTE_TYPES as AGREED_WASTE_TYPES, BuiltPool, RecognitionResult, RecyclerMatch,
)

logger = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_EDGE = 4096
MAX_PIXELS = 12_000_000
PROVIDER_SECONDS = 8
REQUEST_SECONDS = 4
SERVER_DEADLINE_SECONDS = 10  # Gemini's minimum allowed deadline
# Exact shipped kitchen-produce.jpg demo fixture.
DEMO_SHA256 = "27c6bf54c67bcfb29b44b95525d7b59cf4d15a3dfff32e7676456a36e829ad57"
# Real Gemini answers saved earlier by save_demo.py, keyed by SHA-256 of the photo bytes.
# Replayed only in auto mode when every model is busy, and labelled as a demo result.
DEMO_FILE = Path(__file__).resolve().parent / "demo_answers.json"
# HTTP statuses that mean "busy, try again", not "this request or model is wrong".
BUSY_CODES = (408, 429, 500, 502, 503, 504)

WASTE_TYPES = list(AGREED_WASTE_TYPES)

PROMPT = f"""You check photos of restaurant food-waste bins in Singapore.
Reply only in JSON with these keys:
  waste_type: one of {WASTE_TYPES}
  contaminants: list of non-food items you can see (e.g. plastic, napkin, foil, cardboard, paper, cups, cutlery, packaging). Empty list if none.
  clean_enough: false if ANY non-food item is visible, otherwise true
  tip: one short, friendly sentence for kitchen staff. If not clean, say exactly what to remove. Don't praise a bin that isn't clean."""

def _validate_image(image_bytes):
    if not isinstance(image_bytes, bytes) or not 0 < len(image_bytes) <= MAX_IMAGE_BYTES:
        raise ValueError("Choose an image up to 5 MiB.")
    try:
        with Image.open(BytesIO(image_bytes), formats=("JPEG", "PNG")) as image:
            if max(image.size) > MAX_EDGE or image.width * image.height > MAX_PIXELS:
                raise ValueError("Image dimensions exceed the limit.")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("Choose a single-frame image.")
            mime = Image.MIME[image.format]
            image.verify()
        with Image.open(BytesIO(image_bytes), formats=("JPEG", "PNG")) as image:
            image.load()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Choose a readable JPEG or PNG image.") from None
    return mime


def _check_answer(raw_text) -> RecognitionResult:
    data = json.loads(raw_text)
    if not isinstance(data, dict) or data.get("waste_type") not in WASTE_TYPES:
        raise ValueError("Invalid category")
    contaminants = data.get("contaminants")
    if not isinstance(contaminants, list) or not all(
        isinstance(item, str) and item.strip() for item in contaminants
    ):
        raise ValueError("Invalid contaminants")
    tip = data.get("tip")
    if type(data.get("clean_enough")) is not bool or not isinstance(tip, str) or not tip.strip():
        raise ValueError("Incomplete recognition")
    return {
        "waste_type": data["waste_type"], "contaminants": contaminants,
        "clean_enough": data["clean_enough"] and not contaminants,
        "tip": tip.strip()[:200], "ai_ok": True, "source": "gemini",
    }


def _unavailable(reason) -> RecognitionResult:
    return {
        "waste_type": "unknown", "contaminants": [], "clean_enough": False,
        "tip": f"{reason} Please choose the waste type manually.",
        "ai_ok": False, "source": "unavailable",
    }


def _photo_id(image_bytes):
    """Fingerprint of the photo: the same file always gives the same value."""
    return hashlib.sha256(image_bytes).hexdigest()


def _saved_answer(image_bytes) -> RecognitionResult | None:
    """A saved real Gemini answer for this exact photo, labelled as a demo result."""
    try:
        saved = json.loads(DEMO_FILE.read_text(encoding="utf-8")).get(_photo_id(image_bytes))
    except (OSError, ValueError, AttributeError):
        logger.warning("Saved demo answers could not be read")
        return None
    if saved is None:
        return None
    try:
        checked = _check_answer(json.dumps(saved))
    except (TypeError, ValueError):
        logger.warning("Ignoring an invalid saved demo answer")
        return None
    # Not a live answer for this request, so it must not be labelled "gemini".
    return {**checked, "tip": f"Saved demo answer (not live): {checked['tip']}",
            "ai_ok": False, "source": "mock"}


def _outage_fallback(image_bytes) -> RecognitionResult:
    """Auto mode only: every model was busy. Saved answers first, then the shipped fixture."""
    return _saved_answer(image_bytes) or _demo(image_bytes)


def _demo(image_bytes) -> RecognitionResult:
    if _photo_id(image_bytes) != DEMO_SHA256:
        return _unavailable("No demo result for this image.")
    return {
        "waste_type": "fruit_veg", "contaminants": [], "clean_enough": True,
        "tip": "Simulated demo result for the sample produce photo.",
        "ai_ok": False, "source": "mock",
    }


def analyse_mock_photo(image_bytes: bytes) -> RecognitionResult:
    """Validate a demo image and recognise it without contacting Gemini."""
    _validate_image(image_bytes)
    return _demo(image_bytes)


class _NoAnswer(Exception):
    """Every model was tried without a usable answer."""

    def __init__(self, busy, rejected):
        super().__init__()
        self.busy = busy          # at least one model was busy or timed out
        self.rejected = rejected  # at least one model refused the request (e.g. 404 wrong name)


def _models(config):
    """GEMINI_MODELS (comma-separated, tried in order), else the single GEMINI_MODEL."""
    names = config.get("GEMINI_MODELS") or config.get("GEMINI_MODEL") or ""
    return [name.strip() for name in names.split(",") if name.strip()]


async def _generate(key, models, image_bytes, mime):
    options = types.HttpOptions(
        timeout=int(REQUEST_SECONDS * 1000), retry_options=types.HttpRetryOptions(attempts=1),
        # Gemini rejects (HTTP 400) any server deadline under 10 s. Our own 4 s / 8 s limits
        # still decide how long we wait; this header only stops Google refusing the request.
        headers={"X-Server-Timeout": str(SERVER_DEADLINE_SECONDS)},
        async_client_args={"transport": httpx.AsyncHTTPTransport(retries=0)},
    )
    busy = rejected = False
    with genai.Client(api_key=key, vertexai=False, http_options=options) as client:
        async with client.aio as provider:
            for model in models:
                for attempt in range(2):  # 2 tries per model, only when it is busy
                    try:
                        response = await asyncio.wait_for(provider.models.generate_content(
                            model=model,
                            contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime), PROMPT],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json", max_output_tokens=1024,
                            ),
                        ), timeout=REQUEST_SECONDS)
                        return _check_answer(response.text)
                    except errors.APIError as exc:
                        if exc.code not in BUSY_CODES:
                            logger.warning("Gemini model %s rejected the request (HTTP %d)",
                                           model, exc.code)
                            rejected = True
                            break  # e.g. 404 wrong model name: go to the next model
                        logger.warning("Gemini model %s transient HTTP status %d", model, exc.code)
                    except (TimeoutError, httpx.TransportError):
                        logger.warning("Gemini model %s transport unavailable", model)
                    except (TypeError, ValueError, RecursionError):
                        logger.warning("Gemini model %s returned an invalid result", model)
                        break  # retrying the same model is unlikely to help
                    busy = True
                    if attempt == 0:
                        await asyncio.sleep(0.25)
    raise _NoAnswer(busy, rejected)


def analyse_photo(image_bytes, mime_type="image/jpeg"):
    """Recognise an image in a Flask app context. Invalid uploads raise ValueError.

    The legacy mime_type argument is accepted. The decoder determines the actual type.
    Models are tried in the order given by GEMINI_MODELS, all within PROVIDER_SECONDS.
    """
    deadline = time.monotonic() + PROVIDER_SECONDS
    mime = _validate_image(image_bytes)
    config = current_app.config
    mode = config["RECOGNITION_MODE"]
    if mode == "mock":
        return _demo(image_bytes)
    key, models = config["GEMINI_API_KEY"], _models(config)
    if mode not in ("gemini", "auto") or not key or not models:
        logger.warning("Gemini configuration missing or invalid")
        return _unavailable("Recognition configuration is incomplete.")
    try:
        return asyncio.run(asyncio.wait_for(
            _generate(key, models, image_bytes, mime), timeout=deadline - time.monotonic()
        ))
    except (TimeoutError, httpx.TransportError):
        failure = _NoAnswer(busy=True, rejected=False)
    except _NoAnswer as exc:
        failure = exc
    except Exception:
        logger.warning("Gemini client failure")
        return _unavailable("Recognition could not produce a usable result.")
    if failure.busy:
        logger.warning("Gemini unavailable after bounded attempts")
        if mode == "auto":
            return _outage_fallback(image_bytes)
        return _unavailable("Recognition is temporarily unavailable.")
    if failure.rejected:
        return _unavailable("The recognition service rejected the request. Check its configuration.")
    return _unavailable("Recognition could not produce a usable result.")


# ---------------- recycler matching ----------------

RECYCLERS_CSV = Path(__file__).resolve().parents[1] / "data" / "recyclers.csv"
WASTE_NAMES = {
    "coffee_grounds": "coffee grounds",
    "bread": "bread",
    "okara": "okara (soybean pulp)",
    "spent_grain": "spent grain",
    "fruit_veg": "fruit and vegetables",
    "cooked_mixed": "mixed cooked food",
}


def _number(value):
    """A finite float, or None for blanks and junk such as 'lots' or 'nan'."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _recycler_options(rows, waste_type):
    """Recyclers whose waste_type cell lists this type: smallest min_load_kg first.

    Each company appears once, with its smallest minimum for this type. Returns
    [{"company", "min_load_kg", "pickup_fee_sgd"}]; the fee is None if missing.
    """
    best = {}
    for row in rows:
        company = str(row.get("company") or "").strip()
        accepted = {part.strip() for part in re.split(r"[;|]", str(row.get("waste_type") or ""))}
        if not company or waste_type not in accepted:
            continue
        min_load = _number(row.get("min_load_kg"))
        if min_load is None or min_load <= 0:
            logger.warning("Skipping recycler row with an invalid min_load_kg")
            continue
        if company not in best or min_load < best[company]["min_load_kg"]:
            best[company] = {"company": company, "min_load_kg": min_load,
                             "pickup_fee_sgd": _number(row.get("pickup_fee_sgd"))}
    return sorted(best.values(), key=lambda option: (option["min_load_kg"], option["company"]))


def match_recyclers(waste_type) -> list[RecyclerMatch]:
    """Recyclers in recyclers.csv (NEA's list) that accept this waste type, smallest minimum load first.

    No AI call. Returns [] for not_food, unknown or a missing CSV.
    """
    name = WASTE_NAMES.get(waste_type)
    if name is None:
        return []
    try:
        with RECYCLERS_CSV.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
    except FileNotFoundError:
        logger.warning("Recycler list not found at %s", RECYCLERS_CSV)
        return []
    return [
        {"company": option["company"], "reason": f"Listed by NEA as accepting {name}."}
        for option in _recycler_options(rows, waste_type)
    ]


# ---------------- pooled collection ----------------

def _km(a, b):
    """Straight-line distance in km between two (lat, lon) points (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def _is_clean(value):
    """Accept True from code and 'True'/'true' straight from a CSV."""
    return value is True or str(value).strip().lower() == "true"


def build_pools(outlets, logs, recyclers, radius_km=1.0, window_days=7) -> list[BuiltPool]:
    """Group nearby outlets with the same waste type into shared pickups. No AI, deterministic.

    1. Clean logs from the last `window_days` (counting back from the latest date in
       `logs`) are summed per outlet and waste type. not_food/unknown are skipped.
    2. Each waste type uses the recycler with the smallest min_load_kg (same rule as
       match_recyclers) from `recyclers`. A type with no recycler is skipped.
    3. Greedy: the unassigned outlet with the most kg is the seed. Unassigned outlets
       within `radius_km` of the seed join, nearest first, until the pool reaches the
       minimum. Repeat until every outlet is in a pool. A big outlet can pool alone.
    4. Leftovers: a not-ready pool joins the nearest ready pool of the same waste type
       if ALL its outlets are within `radius_km` of that pool's seed. Others stay not-ready.
    `outlets` are outlet IDs (as d's impact.py expects); `outlet_names` are for display.
    `lat`/`lon` mark the pool area (kg-weighted centre) for the map, not a drop-off point:
    one shared booking, and the truck collects from each outlet in the pool.
    """
    if not isinstance(window_days, int) or window_days < 1:
        raise ValueError("window_days must be a whole number of days, at least 1")
    places = {}
    for outlet in outlets:
        lat, lon = _number(outlet.get("lat")), _number(outlet.get("lon"))
        if outlet.get("outlet_id") and lat is not None and lon is not None:
            places[str(outlet["outlet_id"])] = (str(outlet.get("name") or outlet["outlet_id"]), lat, lon)

    dated = []
    for log in logs:
        try:
            dated.append((date.fromisoformat(str(log["date"])), log))
        except (KeyError, ValueError):
            logger.warning("Skipping a log row without a valid date")
    if not dated:
        return []
    first_day = max(day for day, _ in dated) - timedelta(days=window_days - 1)

    kg_by_type = {}  # waste_type -> {outlet_id: kg}
    for day, log in dated:
        waste_type, outlet_id, kg = log.get("waste_type"), str(log.get("outlet_id")), _number(log.get("kg"))
        if day < first_day or not _is_clean(log.get("clean")) or waste_type not in WASTE_NAMES:
            continue
        if outlet_id not in places or kg is None or kg <= 0:
            logger.warning("Skipping a log row with an unknown outlet or invalid kg")
            continue
        per_outlet = kg_by_type.setdefault(waste_type, {})
        per_outlet[outlet_id] = per_outlet.get(outlet_id, 0.0) + kg

    pools = []
    for waste_type in WASTE_NAMES:  # fixed order, so the result is always the same
        per_outlet = kg_by_type.get(waste_type)
        options = _recycler_options(recyclers, waste_type) if per_outlet else []
        if not options:
            continue
        recycler = options[0]
        minimum = recycler["min_load_kg"]
        left = sorted(per_outlet, key=lambda o: (-per_outlet[o], o))  # most kg first
        groups = []  # each group is a list of outlet IDs; the first one is its seed
        while left:
            seed = left.pop(0)
            members, total = [seed], per_outlet[seed]
            nearby = sorted((_km(places[seed][1:], places[o][1:]), o) for o in left)
            for distance, other in nearby:
                if total >= minimum or distance > radius_km:
                    break
                members.append(other)
                left.remove(other)
                total += per_outlet[other]
            groups.append(members)

        def rounded_total(group):
            return round(sum(round(per_outlet[o], 1) for o in group), 1)

        def km_between(a, b):
            return _km(places[a][1:], places[b][1:])

        # Leftovers: a not-ready group joins the nearest ready group (seed to seed) if
        # ALL its outlets are within radius_km of that ready group's seed.
        ready = [group for group in groups if rounded_total(group) >= minimum]
        merged = []
        for group in groups:
            if group in ready:
                continue
            hosts = [host for host in ready
                     if all(km_between(o, host[0]) <= radius_km for o in group)]
            if hosts:
                min(hosts, key=lambda host: km_between(group[0], host[0])).extend(group)
                merged.append(group)
        groups = [group for group in groups if not any(group is m for m in merged)]

        for members in groups:
            total = sum(per_outlet[o] for o in members)
            outlet_kg = {o: round(per_outlet[o], 1) for o in members}
            total_kg = round(sum(outlet_kg.values()), 1)
            pools.append({
                "recycler": recycler["company"],
                "waste_type": waste_type,
                "outlets": members,
                "outlet_names": [places[o][0] for o in members],
                "outlet_kg": outlet_kg,
                "total_kg": total_kg,
                "min_load_kg": minimum,
                "pickup_fee_sgd": recycler["pickup_fee_sgd"],
                "ready": total_kg >= minimum,
                # Pool area: kg-weighted centre of the outlets, for the map only. Not a
                # drop-off point: the truck collects from each outlet on one shared booking.
                "lat": round(sum(places[o][1] * per_outlet[o] for o in members) / total, 5),
                "lon": round(sum(places[o][2] * per_outlet[o] for o in members) / total, 5),
            })
    return pools
