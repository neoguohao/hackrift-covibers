"""CSV matcher tests adapted from Wenzhuo's feature/wz-ai branch."""

import pytest

from app.wastematch import matching


def test_match_recyclers_reads_csv_sorted_by_minimum(monkeypatch, tmp_path):
    path = tmp_path / "recyclers.csv"
    path.write_text(
        "\ufeffcompany,waste_type,min_load_kg,pickup_fee_sgd\n"
        "Big Co,bread,150,90\n"
        "Small Co,bread,40,60\n"
        "Small Co,okara,25,75\n"
        "Multi Co,bread;okara,20,30\n"
        "Bad Min,bread,nan,60\n"
        "Bad Fee,bread,25,\n"
        "Zero Fee,bread,25,0\n"
        "Duplicate Pte Ltd,bread,25,60\n"
        "Duplicate,bread,30,65\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(matching, "RECYCLERS_CSV", path)
    assert matching.match_recyclers("bread") == [
        {"company": "Small Co", "reason": "Listed by NEA as accepting bread.",
         "min_load_kg": 40, "pickup_fee_sgd": 60},
        {"company": "Big Co", "reason": "Listed by NEA as accepting bread.",
         "min_load_kg": 150, "pickup_fee_sgd": 90},
    ]
    assert matching.match_recyclers("okara")[0]["pickup_fee_sgd"] == 75


@pytest.mark.parametrize("category", ["not_food", "unknown", "plastic", None])
def test_match_recyclers_empty_for_non_food(category):
    assert matching.match_recyclers(category) == []


def test_match_recyclers_missing_csv_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(matching, "RECYCLERS_CSV", tmp_path / "missing.csv")
    assert matching.match_recyclers("bread") == []


@pytest.mark.parametrize(("category", "company"), [
    ("coffee_grounds", "A1 Environment Pte Ltd"),
    ("bread", "Chuan Huat Poultry Farm Pte Ltd"),
    ("okara", "Ento Industries Ltd"),
    ("spent_grain", "800 Super Waste Management Pte Ltd"),
    ("fruit_veg", "Envcares Pte Ltd"),
    ("cooked_mixed", "BioEnergy Pte Ltd"),
])
def test_match_recyclers_real_data(category, company):
    assert matching.match_recyclers(category)[0]["company"] == company
