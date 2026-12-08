# app/wastematch/ai.py
# WasteMatch "brain" (owner: wz)
#   analyse_photo   -> REAL (Gemini vision AI)
#   match_recyclers -> stub for now
#   build_pools     -> stub for now

import json
import os
import time

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()  # on your laptop: reads GEMINI_API_KEY from .env. On Render: does nothing (key is set there).

# The model name lives in ONE place, so it's easy to change if Google retires it again.
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

# The ONLY waste labels allowed anywhere in WasteMatch (AI, CSVs, pages).
WASTE_TYPES = [
    "coffee_grounds", "bread", "okara", "spent_grain",
    "fruit_veg", "cooked_mixed", "not_food",
]

PROMPT = f"""You check photos of restaurant food-waste bins in Singapore.
Reply only in JSON with these keys:
  waste_type: one of {WASTE_TYPES}
  contaminants: list of non-food items you can see (e.g. plastic, napkin, foil, cardboard, paper, cups, cutlery, packaging). Empty list if none.
  clean_enough: false if ANY non-food item is visible, otherwise true
  tip: one short, friendly sentence for kitchen staff. If not clean, say exactly what to remove. Don't praise a bin that isn't clean."""

# What we return when the AI can't give a usable answer. Same shape as a normal answer.
FALLBACK = {
    "waste_type": "unknown",
    "contaminants": [],
    "clean_enough": False,
    "tip": "AI check unavailable right now. Please choose the waste type yourself.",
    "ai_ok": False,
}

_client = None


def _get_client():
    """Create the Gemini connection only when first needed.
    (So the website still starts, and gh's tests still run, on computers without a key.)"""
    global _client
    if _client is None:
        _client = genai.Client()  # reads GEMINI_API_KEY automatically
    return _client


def _check_answer(raw_text):
    """Taste the plate before it leaves the kitchen: make sure the AI's reply is usable."""
    data = json.loads(raw_text)

    waste_type = data.get("waste_type")
    if waste_type not in WASTE_TYPES:
        raise ValueError(f"unexpected waste_type: {waste_type!r}")

    contaminants = data.get("contaminants") or []
    if not isinstance(contaminants, list):
        contaminants = [str(contaminants)]
    contaminants = [str(c) for c in contaminants]

    # Our rule beats the AI's opinion: any contaminant means NOT clean.
    clean_enough = data.get("clean_enough") is True and not contaminants

    return {
        "waste_type": waste_type,
        "contaminants": contaminants,
        "clean_enough": clean_enough,
        "tip": str(data.get("tip", "")).strip()[:200],
        "ai_ok": True,
    }


def analyse_photo(image_bytes, mime_type="image/jpeg"):
    """Look at a bin photo. Returns:
    {waste_type, contaminants, clean_enough, tip, ai_ok}
    ai_ok is False when the AI couldn't help -> the page should ask staff to choose manually."""
    try:
        client = _get_client()
    except Exception as e:  # e.g. no API key set
        print(f"[analyse_photo] cannot start Gemini: {e}")
        return dict(FALLBACK)

    for attempt in range(1, 4):  # up to 3 tries
        try:
            response = client.models.generate_content(
                model=MODEL,
                contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), PROMPT],
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            return _check_answer(response.text)

        except errors.APIError as e:
            print(f"[analyse_photo] try {attempt}: Gemini error {e.code}")
            if e.code not in (429, 500, 503):  # not a "busy" error -> retrying won't help
                break
        except (ValueError, TypeError) as e:  # reply wasn't valid JSON or failed our check
            print(f"[analyse_photo] try {attempt}: bad answer ({e})")
        except Exception as e:  # e.g. no internet
            print(f"[analyse_photo] try {attempt}: {e}")

        time.sleep(2 * attempt)  # wait 2s, then 4s, before trying again

    return dict(FALLBACK)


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