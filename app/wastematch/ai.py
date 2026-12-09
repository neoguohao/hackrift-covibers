"""Photo recognition for WasteMatch, with explicit demo and provider modes."""

import asyncio
import hashlib
from io import BytesIO
import json
import logging
import time

from flask import current_app
from google import genai
from google.genai import errors, types
import httpx
from PIL import Image

from .contracts import WASTE_TYPES as AGREED_WASTE_TYPES, RecognitionResult

logger = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_EDGE = 4096
MAX_PIXELS = 12_000_000
PROVIDER_SECONDS = 8
REQUEST_SECONDS = 4
# Exact shipped kitchen-produce.jpg demo fixture.
DEMO_SHA256 = "27c6bf54c67bcfb29b44b95525d7b59cf4d15a3dfff32e7676456a36e829ad57"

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


def _demo(image_bytes) -> RecognitionResult:
    if hashlib.sha256(image_bytes).hexdigest() != DEMO_SHA256:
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


async def _generate(key, model, image_bytes, mime):
    options = types.HttpOptions(
        timeout=int(REQUEST_SECONDS * 1000), retry_options=types.HttpRetryOptions(attempts=1),
        async_client_args={"transport": httpx.AsyncHTTPTransport(retries=0)},
    )
    with genai.Client(api_key=key, vertexai=False, http_options=options) as client:
        async with client.aio as provider:
            for attempt in range(2):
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
                    if exc.code not in (408, 429, 500, 502, 503, 504):
                        raise
                    logger.warning("Gemini transient HTTP status %d", exc.code)
                except (TimeoutError, httpx.TransportError):
                    logger.warning("Gemini transport unavailable")
                if attempt == 0:
                    await asyncio.sleep(0.25)
    raise TimeoutError


def analyse_photo(image_bytes, mime_type="image/jpeg"):
    """Recognise an image in a Flask app context. Invalid uploads raise ValueError.

    The legacy mime_type argument is accepted. The decoder determines the actual type.
    """
    deadline = time.monotonic() + PROVIDER_SECONDS
    mime = _validate_image(image_bytes)
    config = current_app.config
    mode = config["RECOGNITION_MODE"]
    if mode == "mock":
        return _demo(image_bytes)
    key, model = config["GEMINI_API_KEY"], config["GEMINI_MODEL"]
    if mode not in ("gemini", "auto") or not key or not model:
        logger.warning("Gemini configuration missing or invalid")
        return _unavailable("Recognition configuration is incomplete.")
    try:
        return asyncio.run(asyncio.wait_for(
            _generate(key, model, image_bytes, mime), timeout=deadline - time.monotonic()
        ))
    except (TimeoutError, httpx.TransportError):
        logger.warning("Gemini unavailable after bounded attempts")
        if mode == "auto":
            return _demo(image_bytes)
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


def build_pools(outlets, logs, recyclers):
    """Group nearby outlets with the same waste type into shared pickups."""
    return [
        {
            "recycler": "A1 Environment",
            "waste_type": "coffee_grounds",
            "outlets": ["Café A", "Café B", "Café C"],
            "total_kg": 12.0,
            "min_load_kg": 10.0,
            "ready": True,
            "lat": 1.2764,
            "lon": 103.8446,
        }
    ]
