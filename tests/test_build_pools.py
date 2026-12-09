"""build_pools: greedy 1 km pooling of clean weekly waste (owner: wz)."""

import pytest

from app.wastematch import ai, contracts
from app.wastematch.impact import cost_split, impact_summary

# About 0.11 km per 0.001 degree of latitude in Singapore.
OUTLETS = [
    {"outlet_id": "A", "name": "Cafe A", "lat": 1.2800, "lon": 103.8400},
    {"outlet_id": "B", "name": "Cafe B", "lat": 1.2810, "lon": 103.8400},  # ~0.11 km from A
    {"outlet_id": "C", "name": "Cafe C", "lat": 1.2830, "lon": 103.8400},  # ~0.33 km from A
    {"outlet_id": "FAR", "name": "Far Cafe", "lat": 1.4000, "lon": 103.9000},  # ~15 km away
]
RECYCLERS = [
    {"company": "Bean Co", "waste_type": "coffee_grounds", "min_load_kg": 90, "pickup_fee_sgd": 85},
    {"company": "Big Bean Co", "waste_type": "coffee_grounds;bread", "min_load_kg": 200, "pickup_fee_sgd": 50},
]


def log(outlet, kg, day="2026-12-06", waste="coffee_grounds", clean=True):
    return {"date": day, "outlet_id": outlet, "waste_type": waste, "kg": kg, "clean": clean}


def test_three_nearby_outlets_reach_minimum_only_together():
    pools = ai.build_pools(OUTLETS, [log("A", 40), log("B", 30), log("C", 25)], RECYCLERS)
    assert pools == [{
        "recycler": "Bean Co", "waste_type": "coffee_grounds",
        "outlets": ["A", "B", "C"], "outlet_names": ["Cafe A", "Cafe B", "Cafe C"],
        "outlet_kg": {"A": 40.0, "B": 30.0, "C": 25.0}, "total_kg": 95.0,
        "min_load_kg": 90.0, "pickup_fee_sgd": 85.0, "ready": True,
        "lat": round((1.28 * 40 + 1.281 * 30 + 1.283 * 25) / 95, 5), "lon": 103.84,
    }]
    assert contracts.BuiltPool.__required_keys__ == pools[0].keys()


def test_far_outlet_forms_its_own_pool_that_is_not_ready():
    pools = ai.build_pools(OUTLETS, [log("A", 40), log("B", 30), log("C", 25), log("FAR", 20)], RECYCLERS)
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["A", "B", "C"], True), (["FAR"], False)]


def test_pool_stops_adding_once_minimum_is_reached_nearest_first():
    pools = ai.build_pools(OUTLETS, [log("A", 60), log("C", 35), log("B", 35)], RECYCLERS)
    # Seed A (most kg) takes B (nearest) and is then full; C starts its own pool.
    assert [p["outlets"] for p in pools] == [["A", "B"], ["C"]]


def test_big_outlet_pools_alone():
    pools = ai.build_pools(OUTLETS, [log("A", 120), log("B", 10)], RECYCLERS)
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["A"], True), (["B"], False)]


def test_dirty_logs_are_ignored():
    logs = [log("A", 40), log("B", 30), log("C", 25, clean=False), log("C", 25, clean="False")]
    pools = ai.build_pools(OUTLETS, logs, RECYCLERS)
    assert [(p["outlets"], p["total_kg"], p["ready"]) for p in pools] == [(["A", "B"], 70.0, False)]


@pytest.mark.parametrize("logs", [[], [log("A", 40, waste="not_food")], [log("A", 40, waste="unknown")]])
def test_empty_or_non_food_logs_give_no_pools(logs):
    assert ai.build_pools(OUTLETS, logs, RECYCLERS) == []


def test_only_the_last_window_days_count_back_from_latest_log():
    logs = [log("A", 50, day="2026-11-29"), log("A", 50, day="2026-11-30"), log("A", 50, day="2026-12-06")]
    assert ai.build_pools(OUTLETS, logs, RECYCLERS)[0]["outlet_kg"] == {"A": 100.0}
    assert ai.build_pools(OUTLETS, logs, RECYCLERS, window_days=1)[0]["outlet_kg"] == {"A": 50.0}
    with pytest.raises(ValueError):
        ai.build_pools(OUTLETS, logs, RECYCLERS, window_days=0)


def test_csv_style_strings_and_unknown_recycler_type():
    csv_rows = [{k: str(v) for k, v in row.items()} for row in RECYCLERS]
    logs = [{k: str(v) for k, v in log("A", 95.04).items()}, log("B", 30, waste="okara")]
    pools = ai.build_pools(OUTLETS, logs, csv_rows)
    assert [(p["waste_type"], p["total_kg"], p["ready"]) for p in pools] == [("coffee_grounds", 95.0, True)]


def test_radius_is_configurable_and_order_is_deterministic():
    logs = [log("A", 30), log("B", 30), log("C", 30)]
    assert [p["outlets"] for p in ai.build_pools(OUTLETS, logs, RECYCLERS, radius_km=0.05)] == [["A"], ["B"], ["C"]]
    assert ai.build_pools(OUTLETS, logs, RECYCLERS) == ai.build_pools(OUTLETS, logs[::-1], RECYCLERS)


def test_pools_work_with_ds_cost_split_and_impact_summary():
    pools = ai.build_pools(OUTLETS, [log("A", 40), log("B", 30), log("C", 25), log("FAR", 20)], RECYCLERS)
    split = cost_split(pools[0], RECYCLERS)
    assert [row["outlet"] for row in split] == ["A", "B", "C"]
    assert sum(row["cost_sgd"] for row in split) == pytest.approx(85)
    summary = impact_summary(pools, RECYCLERS)
    assert (summary["kg_diverted"], summary["pickups_pooled"], summary["unpriced_pools"]) == (95.0, 1, 0)


def test_real_csv_data_builds_valid_pools():
    from scripts import simulate

    pools = ai.build_pools(simulate.load_outlets(), simulate.load_logs(), simulate.load_recyclers())
    assert pools and any(p["ready"] for p in pools)
    for pool in pools:
        assert pool["recycler"] == ai.match_recyclers(pool["waste_type"])[0]["company"]
        assert sum(pool["outlet_kg"].values()) == pytest.approx(pool["total_kg"])
