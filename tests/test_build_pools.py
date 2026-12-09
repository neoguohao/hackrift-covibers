"""build_pools: greedy 1 km pooling of clean weekly waste (owner: wz)."""

import pytest

from app.wastematch import ai, contracts
from app.wastematch.matching import match_recyclers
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
    {"company": "Big Bean Co", "waste_type": "bread", "min_load_kg": 200, "pickup_fee_sgd": 50},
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
    pools = ai.build_pools(OUTLETS, [log("C", 95), log("A", 60), log("B", 35)], RECYCLERS)
    # Seed C (most kg) is full alone; then seed A takes B (nearest) and is full.
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["C"], True), (["A", "B"], True)]


def test_big_outlet_pools_alone():
    pools = ai.build_pools(OUTLETS, [log("A", 120), log("FAR", 10)], RECYCLERS)
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["A"], True), (["FAR"], False)]


# Two outlets 0.9 km apart along the same street, with small leftovers nearby.
LEFTOVER_OUTLETS = [
    {"outlet_id": "S1", "name": "Seed One", "lat": 1.3000, "lon": 103.8000},
    {"outlet_id": "N", "name": "Near", "lat": 1.3050, "lon": 103.8000},   # ~0.56 km from S1
    {"outlet_id": "X", "name": "Edge", "lat": 1.3081, "lon": 103.8000},   # ~0.90 km from S1
    {"outlet_id": "Y", "name": "Beyond", "lat": 1.3100, "lon": 103.8000}, # ~1.11 km from S1
]


def test_small_leftover_within_radius_joins_ready_pool():
    # S1 is ready alone. N (10 kg) can't reach 90 kg, but is 0.56 km from S1's seed.
    pools = ai.build_pools(LEFTOVER_OUTLETS, [log("S1", 100), log("N", 10)], RECYCLERS)
    assert len(pools) == 1
    pool = pools[0]
    assert pool["outlets"] == ["S1", "N"] and pool["outlet_names"] == ["Seed One", "Near"]
    assert pool["outlet_kg"] == {"S1": 100.0, "N": 10.0} and pool["total_kg"] == 110.0
    assert pool["ready"] is True
    assert pool["lat"] == round((1.3 * 100 + 1.305 * 10) / 110, 5)


def test_leftover_beyond_radius_stays_on_its_own():
    pools = ai.build_pools(LEFTOVER_OUTLETS, [log("S1", 100), log("Y", 10)], RECYCLERS)
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["S1"], True), (["Y"], False)]


def test_leftover_joins_only_if_all_its_outlets_are_within_radius():
    # X (seed, 0.90 km) and Y (1.11 km) form one leftover; Y is too far from S1, so neither joins.
    pools = ai.build_pools(LEFTOVER_OUTLETS, [log("S1", 100), log("X", 20), log("Y", 10)], RECYCLERS)
    assert [(p["outlets"], p["ready"]) for p in pools] == [(["S1"], True), (["X", "Y"], False)]


def test_leftover_never_joins_a_different_waste_type():
    logs = [log("S1", 100), log("N", 10, waste="bread")]
    pools = ai.build_pools(LEFTOVER_OUTLETS, logs, RECYCLERS)
    assert [(p["waste_type"], p["outlets"], p["ready"]) for p in pools] == [
        ("coffee_grounds", ["S1"], True), ("bread", ["N"], False)]


def test_leftover_joins_the_nearest_ready_pool():
    outlets = LEFTOVER_OUTLETS + [{"outlet_id": "S2", "name": "Seed Two", "lat": 1.3090, "lon": 103.8000}]
    # X is 0.90 km from S1 and 0.10 km from S2: it joins S2.
    pools = ai.build_pools(outlets, [log("S1", 100), log("S2", 95), log("X", 10)], RECYCLERS)
    assert [p["outlets"] for p in pools] == [["S1"], ["S2", "X"]]


def test_dirty_logs_are_ignored():
    logs = [log("A", 40), log("B", 30), log("C", 25, clean=False), log("C", 25, day="2026-12-05", clean="False")]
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
    assert [(p["waste_type"], p["total_kg"], p["ready"]) for p in pools] == [("coffee_grounds", 95.04, True)]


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
        assert pool["recycler"] == match_recyclers(pool["waste_type"])[0]["company"]
        assert sum(pool["outlet_kg"].values()) == pytest.approx(pool["total_kg"])


def test_duplicate_45_kg_cannot_qualify_and_conflicting_terms_are_excluded():
    contribution = log("A", 45)
    with pytest.raises(ValueError, match="Duplicate daily contribution"):
        ai.build_pools(OUTLETS, [contribution, contribution], RECYCLERS)
    assert not ai.build_pools(OUTLETS, [log("A", 90)], [
        RECYCLERS[0], {**RECYCLERS[0], "company": "Bean Co Pte Ltd", "pickup_fee_sgd": 1},
    ])


@pytest.mark.parametrize(("field", "value"), [
    ("min_load_kg", False), ("min_load_kg", "nan"), ("min_load_kg", 0),
    ("pickup_fee_sgd", -1), ("pickup_fee_sgd", "inf"), ("waste_type", " coffee_grounds"),
])
def test_ineligible_terms_cannot_be_used_for_a_pool(field, value):
    assert ai.build_pools(OUTLETS, [log("A", 120)], [{**RECYCLERS[0], field: value}]) == []


@pytest.mark.parametrize("record", [
    log("missing", 45), log("A", True), log("A", -1), log("A", "nan"),
    log("A", "inf"), log("A", 45, day="bad"), log("A", 45, clean="maybe"),
])
def test_invalid_contributions_fail_closed(record):
    with pytest.raises(ValueError):
        ai.build_pools(OUTLETS, [record], RECYCLERS)


def test_minimum_is_checked_before_display_rounding():
    pool, = ai.build_pools(OUTLETS, [log("A", 89.96)], RECYCLERS)
    assert pool["total_kg"] == 89.96 and not pool["ready"]
    assert impact_summary([pool], RECYCLERS)["pickups_pooled"] == 0


def test_dataset_rejects_duplicates_before_calling_grouping(tmp_path, monkeypatch):
    from app.wastematch import collection, pooling

    (tmp_path / "outlets.csv").write_text("outlet_id,name,area,lat,lon\nA,Cafe,Duxton,1.28,103.84\n")
    row = "2026-12-06,A,coffee_grounds,45,True\n"
    (tmp_path / "logs.csv").write_text("date,outlet_id,waste_type,kg,clean\n" + row + row)
    def source():
        import csv

        return tuple(
            tuple(csv.DictReader((tmp_path / name).read_text().splitlines()))
            for name in ("outlets.csv", "logs.csv")
        ) + (tuple(RECYCLERS),)

    monkeypatch.setattr(collection, "_read_data", source)
    monkeypatch.setattr(collection, "build_pools", lambda *args: pytest.fail("Duplicates reached grouping"))
    with pytest.raises(ValueError, match="Duplicate daily contribution"):
        pooling.dataset_pools("coffee_grounds")


@pytest.mark.parametrize("changes", [{"outlet_id": "B"}, {"lat": "nan"}, {"lon": 181}])
def test_invalid_outlet_records_rejected_before_grouping(changes):
    outlets = [{**OUTLETS[0], **changes}, OUTLETS[1]]
    with pytest.raises(ValueError, match="Invalid or duplicate outlet"):
        ai.build_pools(outlets, [log("B", 90)], RECYCLERS)
