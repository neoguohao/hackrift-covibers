"""Category-aware recycler matching and the legacy Pool walkthrough fixture."""

import csv
import logging
import math

from .contracts import RecyclerMatch
from .impact import RECYCLERS_CSV, _terms
from .quantities import parse_kg

logger = logging.getLogger(__name__)

# Category labels and minimum-load ordering adapted from Wenzhuo's matcher.
WASTE_NAMES = {
    "coffee_grounds": "coffee grounds",
    "bread": "bread",
    "okara": "okara (soybean pulp)",
    "spent_grain": "spent grain",
    "fruit_veg": "fruit and vegetables",
    "cooked_mixed": "mixed cooked food",
}


class MatchWithTerms(RecyclerMatch):
    min_load_kg: float
    pickup_fee_sgd: float


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def match_recyclers(waste_type: str) -> list[MatchWithTerms]:
    """List category matches with unambiguous terms, smallest minimum first."""
    if waste_type not in WASTE_NAMES:
        return []
    try:
        with RECYCLERS_CSV.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
    except (OSError, UnicodeError, csv.Error):
        logger.warning("Recycler list could not be read")
        return []

    return recycler_options(rows, waste_type)


def recycler_options(rows, waste_type):
    """Shared exact-category and unambiguous company terms, in accessibility order."""
    name = WASTE_NAMES.get(waste_type)
    if name is None:
        return []
    category_rows = []
    for row in rows:
        if row.get("waste_type") != waste_type:
            continue
        try:
            minimum = parse_kg(row.get("min_load_kg"))
        except ValueError:
            minimum = None
        category_rows.append({**row, "min_load_kg": minimum, "pickup_fee_sgd": _number(row.get("pickup_fee_sgd"))})

    matches = []
    for row in category_rows:
        if not isinstance(row.get("company"), str):
            continue
        company = row["company"].strip()
        fee, minimum = _terms({"recycler": company, "waste_type": waste_type}, category_rows)
        if fee is not None and minimum is not None:
            matches.append({
                "company": company,
                "reason": f"Listed by NEA as accepting {name}.",
                "min_load_kg": minimum,
                "pickup_fee_sgd": fee,
            })
    return sorted(matches, key=lambda match: (match["min_load_kg"], match["company"]))


def sample_matches(waste_type: str) -> list[RecyclerMatch]:
    """Expose the current fixed fixture only for its intended category."""
    if waste_type != "coffee_grounds":
        return []
    return [{
        "company": "A1 Environment",
        "reason": "Accepts used coffee grounds and turns them into new products.",
    }]
