import pytest
from datetime import date

from app.wastematch import simulation
from app.wastematch.impact import cost_split, impact_summary
from scripts import simulate


def coffee_pool(**changes):
    return {
        "recycler": "A1 Environment", "waste_type": "coffee_grounds",
        "outlets": ["O01"], "total_kg": 90, "outlet_kg": {"O01": 90}, **changes,
    }


def test_readiness_uses_recycler_minimum_and_clean_weight():
    small = coffee_pool(total_kg=12, outlet_kg={"O01": 12}, ready=True, min_load_kg=10)
    assert impact_summary([small])["kg_diverted"] == 0
    assert impact_summary([coffee_pool(clean=False)])["kg_diverted"] == 0
    result = impact_summary([coffee_pool(ready=False)])
    assert (result["kg_diverted"], result["cost_pooled"]) == (90, 85)


def test_terms_require_one_company_category_pair():
    terms = {"company": "A1 Environment Pte Ltd", "waste_type": "coffee_grounds",
             "min_load_kg": 90, "pickup_fee_sgd": 85}
    for category, records in [("bread", [terms]), (None, [terms]), ("coffee_grounds", [terms, terms])]:
        pool = coffee_pool(waste_type=category)
        assert impact_summary([pool], records)["unpriced_pools"] == 1
        with pytest.raises(ValueError):
            cost_split(pool, records)


@pytest.mark.parametrize("changes", [
    {"total_kg": 0}, {"total_kg": -1}, {"total_kg": float("inf")},
    {"outlet_kg": {"O01": float("nan")}}, {"outlet_kg": {"O01": 91}},
    {"outlet_kg": {"O02": 90}}, {"outlets": ["O01", "O01"]},
])
def test_invalid_pool_weights_cannot_affect_costs(changes):
    for calculate in (lambda p: impact_summary([p]), cost_split):
        with pytest.raises(ValueError):
            calculate(coffee_pool(**changes))


def test_repeated_pool_is_rejected():
    with pytest.raises(ValueError, match="multiple qualifying pools"):
        impact_summary([coffee_pool(), coffee_pool()])


def test_duplicate_daily_log_is_rejected(monkeypatch):
    logs = simulate.load_logs()
    monkeypatch.setattr(simulate, "load_logs", lambda: logs + [logs[0]])
    with pytest.raises(ValueError, match="Duplicate daily contribution"):
        simulate.simulate()


@pytest.mark.parametrize("last_weight, eligible", [
    (25.7999, 0), (25.799999999999997, 0), (25.8, 1), (25.8001, 1),
])
def test_weekly_standalone_and_pooled_use_the_same_strict_minimum(last_weight, eligible):
    outlets = [{"outlet_id": "O01", "lat": 1.28, "lon": 103.84}]
    weights = [0.1, 64.1, last_weight]
    logs = [
        {"date": f"2026-12-0{day}", "outlet_id": "O01", "waste_type": "coffee_grounds",
         "kg": weight, "clean": True}
        for day, weight in enumerate(weights, start=1)
    ]
    terms = [{"company": "A1 Environment", "waste_type": "coffee_grounds",
              "min_load_kg": 90, "pickup_fee_sgd": 85}]

    metrics, pools, eligible_outlets = simulation.summarise_week(2026, 49, outlets, logs, terms)

    assert (metrics["standalone_qualifying_loads"], metrics["pickups_pooled"]) == (eligible, eligible)
    assert len(pools) == eligible_outlets == eligible


@pytest.mark.parametrize(("kg", "eligible"), [
    ("89.9999", 0), ("90.0000", 1), ("90.0001", 1),
])
def test_weekly_csv_preserves_supported_threshold_weights(tmp_path, kg, eligible):
    (tmp_path / "logs.csv").write_text(
        f"date,outlet_id,waste_type,kg,clean\n2026-12-01,O01,coffee_grounds,{kg},True\n",
        encoding="utf-8",
    )
    outlets = [{"outlet_id": "O01", "lat": 1.28, "lon": 103.84}]
    terms = [{"company": "A1 Environment", "waste_type": "coffee_grounds",
              "min_load_kg": 90, "pickup_fee_sgd": 85}]
    metrics, _, _ = simulation.summarise_week(2026, 49, outlets, simulation.load_logs(tmp_path), terms)
    assert (metrics["standalone_qualifying_loads"], metrics["pickups_pooled"]) == (eligible, eligible)


def test_weekly_stays_below_minimum_with_a_tiny_exact_shortfall():
    outlets = [{"outlet_id": "O01", "lat": 1.28, "lon": 103.84}]
    weights = [89.99999999999999, 9.9999999999999e-15]
    logs = [
        {"date": f"2026-12-0{day}", "outlet_id": "O01", "waste_type": "coffee_grounds",
         "kg": weight, "clean": True}
        for day, weight in enumerate(weights, start=1)
    ]
    terms = [{"company": "A1 Environment", "waste_type": "coffee_grounds",
              "min_load_kg": 90, "pickup_fee_sgd": 85}]

    metrics, pools, _ = simulation.summarise_week(2026, 49, outlets, logs, terms)

    assert (metrics["standalone_qualifying_loads"], metrics["pickups_pooled"]) == (0, 0)
    assert not pools


@pytest.mark.parametrize("kg", ["89.99999999999999999", "NaN", "inf", "1e999", "invalid"])
def test_weekly_csv_rejects_a_weight_that_would_round_up_to_minimum(tmp_path, kg):
    (tmp_path / "logs.csv").write_text(
        "date,outlet_id,waste_type,kg,clean\n"
        f"2026-12-01,O01,coffee_grounds,{kg},True\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid waste quantity"):
        simulation.load_logs(tmp_path)


def test_weekly_weights_must_agree_with_clean_logs(monkeypatch):
    def inflated(outlets, logs, recyclers):
        assert all(log["clean"] and log["waste_type"] != "not_food" for log in logs)
        return [coffee_pool(total_kg=1000, outlet_kg={"O01": 1000})]

    monkeypatch.setattr(simulate.simulation, "build_pools", inflated)
    with pytest.raises(ValueError, match="clean weekly logs"):
        simulate.simulate()


def test_weekly_comparison_and_reproducible_exports(tmp_path, monkeypatch):
    source = simulate.DATA
    for name in ("outlets.csv", "logs.csv"):
        (tmp_path / name).write_bytes((source / name).read_bytes())
    monkeypatch.setattr(simulate, "DATA", tmp_path)
    reports = []
    for _ in range(2):
        result = simulate.simulate()
        simulate.write_outputs(result)
        reports.append([(tmp_path / name).read_bytes() for name in
                        ("simulation_weekly.csv", "simulation_results.json")])
    assert reports[0] == reports[1]
    week = result["weekly"][1]
    assert (week["week"], week["attempted_bookings"], week["comparison_participants"]) == (49, 25, 23)
    assert (week["standalone_qualifying_loads"], week["pickups_pooled"]) == (1, 6)
    assert (week["potential_kg_alone"], week["potential_kg_pooled"]) == (185.3, 1088.8)
    assert (week["hypothetical_separate_cost_sgd"], week["cost_pooled_sgd"],
            week["potential_saving_sgd"]) == (2165, 585, 1580)
    assert (result["potential_kg_alone"], result["potential_kg_pooled"]) == (185.3, 2242.8)
    participants = sum(w["comparison_participants"] for w in result["weekly"])
    assert participants == 48
    assert result["avg_separate_cost_per_participant_sgd"] == round(4490 / participants, 2)
    assert result["avg_pooled_cost_per_participant_sgd"] == round(1250 / participants, 2)
    assert result["saving_pct"] == round(100 * (4490 - 1250) / 4490, 1)


def test_latest_complete_week_skips_partial_later_data_and_reproduces_metrics(monkeypatch):
    logs = simulation.load_logs()
    monkeypatch.setattr(simulation, "load_logs", lambda: [*logs, {**logs[-1], "date": "2026-12-07"}])
    week = simulation.latest_complete_week()
    assert (week["start"], week["end"]) == (date(2026, 11, 30), date(2026, 12, 6))
    assert (week["outlets"], week["attempted_bookings"], week["outlets_eligible_individually"],
            week["comparison_participants"], week["pickups_pooled"]) == (25, 25, 1, 23, 6)
    assert (week["potential_kg_alone"], week["potential_kg_pooled"]) == (185.3, 1088.8)
    assert (week["hypothetical_separate_cost_sgd"], week["cost_pooled_sgd"],
            week["potential_saving_sgd"], week["saving_pct"]) == (2165, 585, 1580, 73.0)
    assert week["avg_separate_cost_per_participant_sgd"] == round(2165 / 23, 2) == 94.13
    assert week["avg_pooled_cost_per_participant_sgd"] == round(585 / 23, 2) == 25.43


def test_weekly_simulation_with_no_full_period(monkeypatch):
    logs = simulation.load_logs()
    for sample in ([], logs[-1:]):
        monkeypatch.setattr(simulation, "load_logs", lambda: sample)
        assert simulation.latest_complete_week() is None
