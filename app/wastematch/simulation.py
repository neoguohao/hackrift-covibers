"""Weekly impact calculations from Divya's simulation and Wenzhuo's pooling."""

import csv
import math
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction

from .collection import build_pools, dated_contributions
from .contracts import WASTE_TYPES
from .impact import DATA_DIR, impact_summary, load_recyclers
from .matching import recycler_options
from .quantities import parse_kg


def read_csv(name, data_dir):
    with open(data_dir / name, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_outlets(data_dir=DATA_DIR):
    rows = read_csv("outlets.csv", data_dir)
    for r in rows:
        r["lat"], r["lon"] = float(r["lat"]), float(r["lon"])
    return rows


def load_logs(data_dir=DATA_DIR):
    rows = read_csv("logs.csv", data_dir)
    for r in rows:
        r["kg"] = parse_kg(r["kg"])
        if r["clean"] not in ("True", "False"):
            raise ValueError("Invalid clean flag in logs.csv")
        r["clean"] = r["clean"] == "True"
    return rows


def group_weeks(outlets, logs):
    """Validate source logs and group by ISO week, keeping log dates."""
    outlet_ids = {o["outlet_id"] for o in outlets}
    if len(outlet_ids) != len(outlets):
        raise ValueError("Simulation requires unique outlet IDs")
    weeks = defaultdict(list)
    for day, log in dated_contributions(logs, outlet_ids):
        if (log["waste_type"] not in WASTE_TYPES or not math.isfinite(log["kg"])
                or log["kg"] <= 0 or type(log["clean"]) is not bool):
            raise ValueError("Invalid waste contribution")
        weeks[day.isocalendar()[:2]].append((day, log))

    return weeks


def summarise_week(year, week, outlets, week_logs, recyclers):
    """Calculate qualifying loads and hypothetical costs for one ISO week."""
    # Separate and pooled opportunities use the same lowest-minimum recycler.
    own = defaultdict(Fraction)
    eligible_logs = [log for log in week_logs if log["clean"] and log["waste_type"] != "not_food"]
    for log in eligible_logs:
        own[(log["outlet_id"], log["waste_type"])] += Fraction(str(parse_kg(log["kg"])))
    kg_alone = Fraction(0)
    eligible_outlets = set()
    standalone_loads = 0
    for (outlet, waste_type), kg in own.items():
        options = recycler_options(recyclers, waste_type)
        if not options:
            raise ValueError(f"Missing recycler terms for {waste_type}")
        if kg >= Fraction(str(options[0]["min_load_kg"])):
            kg_alone += kg
            eligible_outlets.add(outlet)
            standalone_loads += 1

    pools = build_pools(outlets, eligible_logs, recyclers)
    assigned = set()
    for pool in pools:
        weights = pool.get("outlet_kg")
        if not isinstance(weights, dict):
            raise ValueError("Weekly pools require per-outlet weights")
        for outlet, weight in weights.items():
            key = outlet, pool["waste_type"]
            if key in assigned or key not in own or not math.isclose(weight, own[key], rel_tol=0, abs_tol=1e-8):
                raise ValueError("Pool contributions overlap or disagree with clean weekly logs")
            assigned.add(key)
    # Use the readiness established before pool totals were converted to floats.
    qualifying_pools = [pool for pool in pools if pool["ready"]]
    summary = impact_summary(qualifying_pools, recyclers)
    if summary["unpriced_pools"]:
        raise ValueError("Weekly pools require unambiguous category-specific recycler terms")
    clean_kg = sum(own.values())
    metrics = {
        "year": year,
        "week": week,
        "clean_kg_logged": float(round(clean_kg, 1)),
        "potential_kg_alone": float(round(kg_alone, 1)),
        "potential_kg_pooled": summary["kg_diverted"],
        "standalone_qualifying_loads": standalone_loads,
        "comparison_participants": summary["outlets_served"],
        "attempted_bookings": len(own),
        "pickups_pooled": summary["pickups_pooled"],
        "hypothetical_separate_cost_sgd": summary["cost_alone"],
        "cost_pooled_sgd": summary["cost_pooled"],
        "potential_saving_sgd": summary["saving_sgd"],
    }
    return metrics, qualifying_pools, len(eligible_outlets)


def cost_comparison(separate, pooled, participants):
    """Compare costs for the same population of qualifying contributions."""
    saving = separate - pooled
    return {
        "avg_separate_cost_per_participant_sgd": round(separate / participants, 2) if participants else 0.0,
        "avg_pooled_cost_per_participant_sgd": round(pooled / participants, 2) if participants else 0.0,
        "potential_saving_sgd": round(saving, 2),
        "saving_pct": round(100 * saving / separate, 1) if separate else 0.0,
    }


def latest_complete_week():
    """Use the latest Monday-to-Sunday period with source logs on all seven days."""
    outlets, logs = load_outlets(), load_logs()
    weeks = group_weeks(outlets, logs)
    for (year, week), entries in sorted(weeks.items(), reverse=True):
        if len({day for day, _ in entries}) == 7:
            metrics, _, eligible_outlets = summarise_week(
                year, week, outlets, [log for _, log in entries], load_recyclers(),
            )
            start = date.fromisocalendar(year, week, 1)
            return {
                **metrics,
                **cost_comparison(metrics["hypothetical_separate_cost_sgd"], metrics["cost_pooled_sgd"],
                                  metrics["comparison_participants"]),
                "outlets": len(outlets),
                "outlets_eligible_individually": eligible_outlets,
                "start": start,
                "end": start + timedelta(days=6),
            }
    return None
