import csv
from datetime import date
from math import isfinite
from pathlib import Path

from app.wastematch.contracts import WASTE_TYPES
from app.wastematch.impact import load_recyclers

DATA = Path(__file__).resolve().parents[1] / "app" / "data"


def _rows(filename):
    with (DATA / filename).open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def test_sample_outlets_have_stable_ids_and_valid_coordinates():
    outlets = _rows("outlets.csv")
    assert len(outlets) == 25
    assert {row["outlet_id"] for row in outlets} == {f"O{i:02}" for i in range(1, 26)}
    for row in outlets:
        assert all(row[key].strip() for key in ("name", "outlet_type", "area"))
        assert -90 <= float(row["lat"]) <= 90
        assert -180 <= float(row["lon"]) <= 180


def test_weekly_logs_reference_outlets_and_have_unique_daily_weights():
    outlets = {row["outlet_id"] for row in _rows("outlets.csv")}
    logs = _rows("logs.csv")
    assert len(logs) == len({(row["date"], row["outlet_id"]) for row in logs}) == 330
    assert {row["outlet_id"] for row in logs} == outlets
    days = {date.fromisoformat(row["date"]) for row in logs}
    assert len(days) == 14
    assert min(days) == date(2026, 11, 23)
    assert max(days) == date(2026, 12, 6)
    for row in logs:
        kg = float(row["kg"])
        assert isfinite(kg) and kg > 0
        assert row["clean"] in {"True", "False"}


def test_recycler_terms_cover_each_logged_category_and_preserve_coffee_terms():
    recyclers = load_recyclers()
    terms = {(row["company"], row["waste_type"]): row for row in recyclers}
    assert len(terms) == len(recyclers) == 20
    assert len({company for company, _ in terms}) == 10
    categories = {category for _, category in terms}
    assert categories == {row["waste_type"] for row in _rows("logs.csv")}
    assert categories == set(WASTE_TYPES) - {"not_food"}
    for row in recyclers:
        for field in ("min_load_kg", "pickup_fee_sgd"):
            assert isfinite(row[field]) and row[field] > 0
        assert -90 <= row["lat"] <= 90
        assert -180 <= row["lon"] <= 180
    coffee = terms["A1 Environment Pte Ltd", "coffee_grounds"]
    assert coffee["min_load_kg"] == 90
    assert coffee["pickup_fee_sgd"] == 85
