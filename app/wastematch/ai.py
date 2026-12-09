"""Photo recognition for WasteMatch, with explicit demo and provider modes."""

import asyncio
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import time

from flask import current_app
from google import genai
from google.genai import errors, types
import httpx
from PIL import Image, ImageOps

from .collection import build_pools
from .contracts import WASTE_TYPES as AGREED_WASTE_TYPES, RecognitionResult

logger = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# Large JPEGs are subsampled before decoding. PNG keeps its original safety limits.
MAX_EDGE = 10_000
MAX_PIXELS = 50_000_000
MAX_DECODED_PIXELS = 12_000_000
MAX_PNG_EDGE = 4096
# Every photo is re-encoded to this before it is sent to Gemini.
SEND_EDGE = 1600
SEND_QUALITY = 85
SEND_MIME = "image/jpeg"
# Patience with Gemini: Google is sometimes briefly busy (503) or slow. Up to 3 tries,
# taking turns between the models, 11 s each, with a 1 s pause between tries.
# PROVIDER_SECONDS is a hard cap on the whole of analyse_photo (photo preparation
# included): the clock starts before the photo is prepared, and a try only starts
# if a full try still fits. Busy replies come back fast, so all 3 tries usually fit;
# if Google is just slow, 2 full tries fit (11 + 1 + 11 = 23 s, plus preparation).
# 24 s leaves room under gunicorn's 30 s worker timeout for the rest of the request.
MAX_ATTEMPTS = 3
PROVIDER_SECONDS = 24
REQUEST_SECONDS = 11
RETRY_DELAY = 1.0
BUSY_CODES = (408, 429, 500, 502, 503, 504)
DEMO_FILE = Path(__file__).with_name("demo_answers.json")
# Exact shipped kitchen-produce.jpg demo fixture.
DEMO_SHA256 = "27c6bf54c67bcfb29b44b95525d7b59cf4d15a3dfff32e7676456a36e829ad57"

WASTE_TYPES = list(AGREED_WASTE_TYPES)

PROMPT = f"""You check photos of restaurant food-waste bins in Singapore.
Reply only in JSON with these keys:
  waste_type: one of {WASTE_TYPES}
  contaminants: list of non-food items you can see (e.g. plastic, napkin, foil, cardboard, paper, cups, cutlery, packaging). Empty list if none.
  clean_enough: false if ANY non-food item is visible, otherwise true
  tip: one short, friendly sentence for kitchen staff. If not clean, say exactly what to remove. Don't praise a bin that isn't clean."""

def _prepare_image(image_bytes) -> bytes:
    """Check an upload and return a small, upright, plain JPEG of it for Gemini.

    Accepts JPEG and PNG, including two-frame phone JPEGs (MPO: HDR gain
    map or depth), of which only the first frame is used. Rotation from the phone's EXIF
    is applied, the image becomes RGB with its longest side at most SEND_EDGE, and all
    metadata (including GPS location) is dropped. Raises ValueError for anything else.
    """
    if not isinstance(image_bytes, bytes) or not 0 < len(image_bytes) <= MAX_IMAGE_BYTES:
        raise ValueError("Choose an image up to 5 MiB.")
    try:
        with Image.open(BytesIO(image_bytes), formats=("JPEG", "PNG")) as image:
            edge_limit, pixel_limit = ((MAX_PNG_EDGE, MAX_DECODED_PIXELS)
                                       if image.format == "PNG" else (MAX_EDGE, MAX_PIXELS))
            too_big = max(image.size) > edge_limit or image.width * image.height > pixel_limit
            frames = getattr(image, "n_frames", 1)
            unsupported_frames = frames != 1 and (image.format, frames) != ("MPO", 2)
            if not too_big:
                image.verify()  # cheap structure check (e.g. PNG checksums) before decoding
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError("Choose a readable JPEG or PNG image.") from None
    if too_big:
        raise ValueError("Image dimensions exceed the limit.")
    if unsupported_frames:
        raise ValueError("Choose a single-frame JPEG or PNG image.")
    try:
        with Image.open(BytesIO(image_bytes), formats=("JPEG", "PNG")) as image:
            image.seek(0)
            pixels = image.width * image.height
            if pixels > MAX_DECODED_PIXELS:
                scale = 4 if pixels > 4 * MAX_DECODED_PIXELS else 2
                image.draft("RGB", (image.width // scale, image.height // scale))
            if image.width * image.height > MAX_DECODED_PIXELS:
                raise ValueError("Image dimensions exceed the decode limit.")
            upright = ImageOps.exif_transpose(image)  # decodes the frame; truncated files fail here
            if upright.mode in ("RGBA", "LA", "PA") or "transparency" in upright.info:
                rgba = upright.convert("RGBA")     # transparent PNG: put it on white, not black
                upright = Image.new("RGB", rgba.size, "white")
                upright.paste(rgba, mask=rgba.getchannel("A"))
            upright = upright.convert("RGB")
            upright.thumbnail((SEND_EDGE, SEND_EDGE), Image.Resampling.LANCZOS)  # only shrinks
            output = BytesIO()
            upright.save(output, format="JPEG", quality=SEND_QUALITY)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError("Choose a readable JPEG or PNG image.") from None
    return output.getvalue()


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
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError, RecursionError):
        logger.warning("Saved demo answers could not be read")
        return None
    if saved is None:
        return None
    try:
        checked = _check_answer(json.dumps(saved))
    except (TypeError, ValueError, RecursionError):
        logger.warning("Ignoring an invalid saved demo answer")
        return None
    # Not a live answer for this request, so it must not be labelled "gemini".
    return {**checked, "tip": f"Saved demo answer (not live): {checked['tip']}"[:200],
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
    _prepare_image(image_bytes)
    return _demo(image_bytes)  # fingerprint of the ORIGINAL bytes


def _models(config):
    """Return distinct model IDs in configured order. Invalid settings fail closed."""
    configured = config.get("GEMINI_MODELS") or ""
    entries = [item.strip() for item in configured.split(",") if item.strip()]
    if not entries:
        entries = [(config.get("GEMINI_MODEL") or "").strip()]
    models = []
    for entry in entries:
        model = entry.removeprefix("models/")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model):
            return []
        if model not in models:
            models.append(model)
    return models


async def _request_model(key, model, image_bytes, mime):
    options = types.HttpOptions(
        timeout=int(REQUEST_SECONDS * 1000), retry_options=types.HttpRetryOptions(attempts=1),
        # Ask Google to keep working as long as we wait (it refuses anything under 10 s).
        headers={"X-Server-Timeout": str(max(10, REQUEST_SECONDS))},
        async_client_args={"transport": httpx.AsyncHTTPTransport(retries=0)},
    )
    with genai.Client(api_key=key, vertexai=False, http_options=options) as client:
        async with client.aio as provider:
            response = await provider.models.generate_content(
                model=model,
                contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime), PROMPT],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json", max_output_tokens=1024,
                ),
            )
            return _check_answer(response.text)


async def _generate(key, models, image_bytes, mime, deadline):
    """Try Gemini up to MAX_ATTEMPTS times, taking turns: main, backup, main...

    Busy (429/5xx) or slow answers get a short pause and another try, while time is left.
    A missing model (404) on the very first try is dropped and the others are used.
    Any other rejection (bad key, bad request) stops straight away: retrying won't help.
    """
    plan = [models[i % len(models)] for i in range(MAX_ATTEMPTS)]
    missing_model = None
    attempt = 0
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            while plan:
                model = plan.pop(0)
                remaining = deadline - time.monotonic()
                if remaining <= 0 or (attempt and remaining < REQUEST_SECONDS):
                    break
                try:
                    result = await asyncio.wait_for(
                        _request_model(key, model, image_bytes, mime), min(remaining, REQUEST_SECONDS)
                    )
                    if time.monotonic() >= deadline:
                        break
                    return result
                except errors.APIError as exc:
                    others = [m for m in models if m != model]
                    if exc.code == 404 and not attempt and others:
                        logger.warning("Primary Gemini model unavailable (HTTP 404)")
                        missing_model = exc
                        plan = [others[i % len(others)] for i in range(MAX_ATTEMPTS - 1)]
                        attempt += 1
                        continue
                    if exc.code not in BUSY_CODES:
                        raise
                    logger.warning("Gemini transient HTTP status %d", exc.code)
                except (TimeoutError, httpx.TransportError):
                    logger.warning("Gemini transport unavailable")
                attempt += 1
                if plan and deadline - time.monotonic() >= REQUEST_SECONDS + RETRY_DELAY:
                    await asyncio.sleep(RETRY_DELAY)
                else:
                    break
    except TimeoutError:
        logger.warning("Gemini overall deadline exhausted")
    if missing_model is not None:
        raise missing_model
    raise TimeoutError


def analyse_photo(image_bytes, mime_type="image/jpeg"):
    """Recognise an image in a Flask app context. Invalid uploads raise ValueError.

    The legacy mime_type argument is accepted but ignored: every photo is prepared by
    _prepare_image and sent as a plain JPEG. Demo fingerprints (the kitchen-produce
    fixture and demo_answers.json) always use the ORIGINAL uploaded bytes.
    """
    deadline = time.monotonic() + PROVIDER_SECONDS
    prepared = _prepare_image(image_bytes)
    config = current_app.config
    mode = config["RECOGNITION_MODE"]
    if mode == "mock":
        return _demo(image_bytes)
    key, models = config["GEMINI_API_KEY"], _models(config)
    if mode not in ("gemini", "auto") or not key or not models:
        logger.warning("Gemini configuration missing or invalid")
        return _unavailable("Recognition configuration is incomplete.")
    try:
        return asyncio.run(_generate(key, models, prepared, SEND_MIME, deadline))
    except (TimeoutError, httpx.TransportError):
        logger.warning("Gemini unavailable after bounded attempts")
        if mode == "auto":
            return _outage_fallback(image_bytes)
        return _unavailable("Recognition is temporarily unavailable.")
    except errors.APIError as exc:
        logger.warning("Gemini request rejected (HTTP %d)", exc.code)
        return _unavailable("The recognition service rejected the request. Check its configuration.")
    except (TypeError, ValueError, RecursionError):
        logger.warning("Gemini returned an invalid result or configuration")
    except Exception:
        logger.warning("Gemini client failure")
    return _unavailable("Recognition could not produce a usable result.")


# ---------------- still stubs (next steps) ----------------

def match_recyclers(waste_type):
    """Which real recyclers (from NEA's list) accept this waste type, and why."""
    return [
        {
            "company": "A1 Environment",
            "reason": "Accepts used coffee grounds and turns them into new products.",
        }
    ]
