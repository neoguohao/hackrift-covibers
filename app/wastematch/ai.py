# app/wastematch/ai.py
# STUBS: fake answers in the right shape, so gh can build pages now.
# wz will replace these with real AI and logic later. Same names, same shapes.


def analyse_photo(image_bytes):
    """Look at a bin photo.
    Returns: waste type, contaminants seen, whether it's clean enough, and a tip."""
    return {
        "waste_type": "coffee_grounds",
        "contaminants": ["plastic"],
        "clean_enough": False,
        "tip": "Remove the plastic liner before pickup.",
    }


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