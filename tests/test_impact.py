import csv
from pathlib import Path

import pytest

from app.wastematch import impact
from app.wastematch.contracts import WASTE_TYPES, ImpactSummary

DATA = Path(impact.__file__).resolve().parent.parent / "data"
RECYCLERS = [
    {"company": "A1 Environment Pte Ltd", "waste_type": "coffee_grounds",
     "min_load_kg": 100.0, "pickup_fee_sgd": 90.0, "lat": 1.4, "lon": 103.7},
]


def rows(name):
    with open(DATA / name, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_csvs_use_agreed_columns_and_labels():
    assert list(rows("recyclers.csv")[0]) == [
        "company", "waste_type", "min_load_kg", "pickup_fee_sgd", "lat", "lon"]
    assert list(rows("outlets.csv")[0]) == ["outlet_id", "name", "outlet_type", "area", "lat", "lon"]
    assert list(rows("logs.csv")[0]) == ["date", "outlet_id", "waste_type", "kg", "clean"]
    outlet_ids = {r["outlet_id"] for r in rows("outlets.csv")}
    for name in ("recyclers.csv", "logs.csv"):
        assert {r["waste_type"] for r in rows(name)} <= set(WASTE_TYPES)
    assert {r["outlet_id"] for r in rows("logs.csv")} <= outlet_ids


def test_summary_has_contract_fields_and_saves_money():
    pool = {"recycler": "A1 Environment", "waste_type": "coffee_grounds",
            "outlets": ["O01", "O02", "O03"], "total_kg": 120.0}
    summary = impact.impact_summary([pool], RECYCLERS)
    assert ImpactSummary.__required_keys__ <= summary.keys()
    assert summary["kg_diverted"] == 120.0
    assert summary["cost_alone"] == 270.0   # three outlets, one fee each
    assert summary["cost_pooled"] == 90.0   # one shared pickup


def test_pools_below_minimum_or_without_price_are_not_counted():
    small = {"recycler": "A1 Environment", "waste_type": "coffee_grounds", "outlets": ["O01"], "total_kg": 20.0}
    unknown = {"recycler": "Nobody Pte Ltd", "outlets": ["O02"], "total_kg": 500.0, "ready": True}
    summary = impact.impact_summary([small, unknown], RECYCLERS)
    assert summary["kg_diverted"] == 0
    assert summary["unpriced_pools"] == 1


def test_cost_split_by_kg_adds_up_to_the_fee():
    pool = {"recycler": "A1 Environment Pte Ltd", "waste_type": "coffee_grounds",
            "outlets": ["O01", "O02", "O03"], "total_kg": 100.0,
            "outlet_kg": {"O01": 50.0, "O02": 30.0, "O03": 20.0}}
    split = impact.cost_split(pool, RECYCLERS)
    assert [r["cost_sgd"] for r in split] == [45.0, 27.0, 18.0]
    assert sum(r["cost_sgd"] for r in split) == pytest.approx(90.0)


def test_cost_split_without_kg_is_even_and_says_so():
    pool = {"recycler": "A1 Environment", "waste_type": "coffee_grounds", "outlets": ["a", "b", "c"], "total_kg": 100.0}
    split = impact.cost_split(pool, RECYCLERS)
    assert {r["basis"] for r in split} == {"equal"}
    assert sum(r["cost_sgd"] for r in split) == pytest.approx(90.0)