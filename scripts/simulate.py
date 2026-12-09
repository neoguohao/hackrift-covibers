"""Alone vs pooled simulation for WasteMatch (owner: d). All numbers are SIMULATED.

Run from the repository root:
    python scripts/simulate.py

For each simulated week it asks: if each outlet booked its own recycler pickup,
how much would be recycled and what would it cost? And if neighbours share one
pickup (wz's build_pools), how much and what cost?

Writes:
    app/data/simulation_results.json   dashboard + slide numbers (for gh and t)
    app/data/simulation_weekly.csv     the same numbers week by week
    docs/impact_chart.png              before/after bar chart (needs matplotlib)
"""

import csv
import json
import math
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.wastematch.contracts import WASTE_TYPES  # noqa: E402
from app.wastematch.impact import cost_split, impact_summary, load_recyclers  # noqa: E402

DATA = ROOT / "app" / "data"
POOL_RADIUS_KM = 1.0


# ---------------------------------------------------------------- data

def read_csv(name):
    with open(DATA / name, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_outlets():
    rows = read_csv("outlets.csv")
    for r in rows:
        r["lat"], r["lon"] = float(r["lat"]), float(r["lon"])
    return rows


def load_logs():
    rows = read_csv("logs.csv")
    for r in rows:
        r["kg"] = float(r["kg"])
        if r["clean"] not in ("True", "False"):
            raise ValueError("Invalid clean flag in logs.csv")
        r["clean"] = r["clean"] == "True"
    return rows


def km(a, b):
    """Distance in km between two {lat, lon} points (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def cheapest(recyclers, waste_type):
    options = [r for r in recyclers if r["waste_type"] == waste_type]
    return min(options, key=lambda r: (r["pickup_fee_sgd"], r["min_load_kg"])) if options else None


# ---------------------------------------------------------------- pooling

def reference_build_pools(outlets, logs, recyclers):
    """Fallback used ONLY while wz's build_pools is still the stub.

    Same idea as the plan: clean logs only, same waste type, group neighbours
    within 1 km until the recycler's minimum load is reached.
    """
    by_id = {o["outlet_id"]: o for o in outlets}
    kg = defaultdict(lambda: defaultdict(float))
    for log in logs:
        if log["clean"] and log["waste_type"] != "not_food":
            kg[log["waste_type"]][log["outlet_id"]] += log["kg"]

    pools = []
    for waste_type, per_outlet in kg.items():
        recycler = cheapest(recyclers, waste_type)
        if recycler is None:
            continue
        minimum = recycler["min_load_kg"]
        left = sorted(per_outlet, key=per_outlet.get, reverse=True)
        type_pools = []
        while left:
            seed = by_id[left.pop(0)]
            members = [seed["outlet_id"]]
            nearby = sorted((o for o in left if km(seed, by_id[o]) <= POOL_RADIUS_KM),
                            key=lambda o: km(seed, by_id[o]))
            for other in nearby:
                if sum(per_outlet[m] for m in members) >= minimum:
                    break
                members.append(other)
                left.remove(other)
            type_pools.append(members)

        # A group that cannot reach the minimum joins the nearest group that can
        def total(group):
            return sum(per_outlet[m] for m in group)
        ready = [g for g in type_pools if total(g) >= minimum]
        for group in [g for g in type_pools if total(g) < minimum]:
            near = [g for g in ready if km(by_id[group[0]], by_id[g[0]]) <= POOL_RADIUS_KM]
            if near:
                min(near, key=lambda g: km(by_id[group[0]], by_id[g[0]])).extend(group)
            else:
                ready.append(group)  # stays not ready

        for group in ready:
            t = total(group)
            pools.append({
                "recycler": recycler["company"],
                "waste_type": waste_type,
                "outlets": group,
                "outlet_kg": {o: round(per_outlet[o], 1) for o in group},
                "total_kg": round(t, 1),
                "min_load_kg": minimum,
                "ready": t >= minimum,
                "lat": round(sum(by_id[o]["lat"] * per_outlet[o] for o in group) / t, 5),
                "lon": round(sum(by_id[o]["lon"] * per_outlet[o] for o in group) / t, 5),
            })
    return pools


def pick_build_pools(outlets, logs, recyclers):
    """Use wz's build_pools if it is real; otherwise the reference version."""
    try:
        from app.wastematch.ai import build_pools
    except Exception as exc:  # app not importable (e.g. packages not installed)
        print(f"! could not import wz's build_pools ({exc.__class__.__name__}); using reference pooling")
        return reference_build_pools, "reference (d)"
    sample = build_pools(outlets, logs, recyclers)
    known = {o["outlet_id"] for o in outlets} | {o["name"] for o in outlets}
    if any(not set(p["outlets"]) <= known for p in sample):
        print("! wz's build_pools still returns fixed example data; using reference pooling")
        return reference_build_pools, "reference (d)"
    return build_pools, "wz build_pools"


# ---------------------------------------------------------------- simulation

def simulate():
    outlets, logs, recyclers = load_outlets(), load_logs(), load_recyclers()
    outlet_ids = {o["outlet_id"] for o in outlets}
    if len(outlet_ids) != len(outlets) or not logs:
        raise ValueError("Simulation requires unique outlet IDs and dated logs")
    seen = set()
    weeks = defaultdict(list)
    for log in logs:
        day = date.fromisoformat(log["date"])
        key = day, log["outlet_id"]
        if key in seen or key[1] not in outlet_ids:
            raise ValueError("Duplicate daily contribution or unknown outlet")
        seen.add(key)
        if (log["waste_type"] not in WASTE_TYPES or not math.isfinite(log["kg"])
                or log["kg"] <= 0 or type(log["clean"]) is not bool):
            raise ValueError("Invalid waste contribution")
        weeks[day.isocalendar()[:2]].append(log)

    build_pools, pooling_source = pick_build_pools(outlets, logs, recyclers)

    weekly, all_pools = [], []
    for (year, week), week_logs in sorted(weeks.items()):
        # Alone: each outlet books its own weekly pickup with the cheapest recycler
        own = defaultdict(float)
        eligible_logs = [log for log in week_logs if log["clean"] and log["waste_type"] != "not_food"]
        for log in eligible_logs:
            own[(log["outlet_id"], log["waste_type"])] += log["kg"]
        kg_alone = 0.0
        outlets_alone = 0
        for (_outlet, waste_type), kg in own.items():
            r = cheapest(recyclers, waste_type)
            if r is None:
                raise ValueError(f"Missing recycler terms for {waste_type}")
            if kg >= r["min_load_kg"]:          # recycler only comes for a full load
                kg_alone += kg
                outlets_alone += 1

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
        summary = impact_summary(pools, recyclers)
        if summary["unpriced_pools"]:
            raise ValueError("Weekly pools require unambiguous category-specific recycler terms")
        for pool in pools:
            if impact_summary([pool], recyclers)["pickups_pooled"]:
                all_pools.append(pool)
        clean_kg = sum(own.values())
        weekly.append({
            "year": year,
            "week": week,
            "clean_kg_logged": round(clean_kg, 1),
            "potential_kg_alone": round(kg_alone, 1),
            "potential_kg_pooled": summary["kg_diverted"],
            "standalone_qualifying_loads": outlets_alone,
            "comparison_participants": summary["outlets_served"],
            "attempted_bookings": len(own),
            "pickups_pooled": summary["pickups_pooled"],
            "hypothetical_separate_cost_sgd": summary["cost_alone"],
            "cost_pooled_sgd": summary["cost_pooled"],
            "potential_saving_sgd": summary["saving_sgd"],
        })

    def tot(key):
        return round(sum(w[key] for w in weekly), 2)

    n_weeks = len(weekly)
    cost_alone, cost_pooled = tot("hypothetical_separate_cost_sgd"), tot("cost_pooled_sgd")
    per_pickup_alone = cost_alone / max(tot("comparison_participants"), 1)
    per_pickup_pooled = cost_pooled / max(tot("comparison_participants"), 1)
    results = {
        "label": "Simulated data",
        "period": f"{min(l['date'] for l in logs)} to {max(l['date'] for l in logs)} ({n_weeks} weeks)",
        "pooling_used": pooling_source,
        "outlets": len(outlets),
        "clean_kg_logged": tot("clean_kg_logged"),
        "potential_kg_alone": tot("potential_kg_alone"),
        "potential_kg_pooled": tot("potential_kg_pooled"),
        "standalone_qualifying_loads_per_week": round(tot("standalone_qualifying_loads") / n_weeks, 1),
        "comparison_participants_per_week": round(tot("comparison_participants") / n_weeks, 1),
        "attempted_bookings_per_week": round(tot("attempted_bookings") / n_weeks, 1),
        "hypothetical_separate_pickups_per_week": round(tot("comparison_participants") / n_weeks, 1),
        "pickups_per_week_pooled": round(tot("pickups_pooled") / n_weeks, 1),
        "hypothetical_separate_cost_sgd": cost_alone,
        "cost_pooled_sgd": cost_pooled,
        "avg_separate_cost_per_participant_sgd": round(per_pickup_alone, 2),
        "avg_pooled_cost_per_participant_sgd": round(per_pickup_pooled, 2),
        "potential_saving_sgd": round(cost_alone - cost_pooled, 2),
        "saving_pct": round(100 * (cost_alone - cost_pooled) / cost_alone, 1) if cost_alone else 0,
        "example_cost_split": cost_split(max(all_pools, key=lambda p: len(p["outlets"])), recyclers)
        if all_pools else [],
        "weekly": weekly,
    }
    return results


# ---------------------------------------------------------------- outputs

def write_outputs(results):
    (DATA / "simulation_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    with open(DATA / "simulation_weekly.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(results["weekly"][0]))
        writer.writeheader()
        writer.writerows(results["weekly"])
    print("wrote app/data/simulation_results.json and app/data/simulation_weekly.csv")


def draw_chart(results):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("! matplotlib not installed: pip install matplotlib (chart skipped)")
        return

    alone, pooled = "#9c9c9c", "#257de0"
    ink, muted = "#191919", "#666666"
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.6), dpi=200)
    panels = [
        ("Potential diversion (kg)", "potential_kg_alone", "potential_kg_pooled", "{:,.0f} kg"),
        ("Simulated cost per participant (SGD)", "avg_separate_cost_per_participant_sgd",
         "avg_pooled_cost_per_participant_sgd", "${:,.2f}"),
    ]
    for ax, (title, a_key, p_key, fmt) in zip(axes, panels):
        values = [results[a_key], results[p_key]]
        bars = ax.bar(["Each outlet alone", "Pooled with WasteMatch"], values,
                      color=[alone, pooled], width=0.55, zorder=2)
        for bar, value in zip(bars, values):
            ax.annotate(fmt.format(value), (bar.get_x() + bar.get_width() / 2, value),
                        xytext=(0, 4), textcoords="offset points", ha="center",
                        fontsize=11, fontweight="bold", color=ink)
        ax.set_title(title, fontsize=12, color=ink, loc="left", pad=10)
        ax.set_ylim(0, max(values) * 1.18 or 1)
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8, zorder=0)
        ax.tick_params(colors=muted, labelsize=10, length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color("#cccccc")

    fig.suptitle(f"Potential diversion and illustrative collection costs  "
                 f"(simulated data, {results['outlets']} Tanjong Pagar outlets, 2 weeks)",
                 fontsize=12.5, color=ink, x=0.02, ha="left")
    fig.text(0.02, 0.01, "Simulated data. Recycler names from NEA's list; loads, fees and waste "
             "volumes are assumptions (app/data/ASSUMPTIONS.md).", fontsize=8.5, color=muted)
    fig.tight_layout(rect=(0, 0.04, 1, 0.94))
    out = ROOT / "docs" / "impact_chart.png"
    out.parent.mkdir(exist_ok=True)
    fig.savefig(out, facecolor="white")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    res = simulate()
    write_outputs(res)
    draw_chart(res)
    print("\nHeadline numbers for the slides (simulated):")
    print(f"  potential diversion: {res['potential_kg_alone']:,.0f} kg alone -> {res['potential_kg_pooled']:,.0f} kg pooled")
    print(f"  qualifying standalone loads and pooled participants per week: {res['standalone_qualifying_loads_per_week']:g} alone "
          f"-> {res['comparison_participants_per_week']:g} pooled")
    print(f"  hypothetical cost per comparison participant: ${res['avg_separate_cost_per_participant_sgd']:.2f} alone "
          f"-> ${res['avg_pooled_cost_per_participant_sgd']:.2f} pooled "
          f"({res['saving_pct']:g}% less)")