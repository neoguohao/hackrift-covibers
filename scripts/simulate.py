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
        r["clean"] = r["clean"] == "True"
    return rows


def km(a, b):
    """Distance in km between two {lat, lon} points (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def pick_recycler(recyclers, waste_type):
    """Same rule as the app: the recycler with the smallest minimum load (cheaper fee breaks ties)."""
    options = [r for r in recyclers if r["waste_type"] == waste_type]
    return min(options, key=lambda r: (r["min_load_kg"], r["pickup_fee_sgd"])) if options else None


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
        recycler = pick_recycler(recyclers, waste_type)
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

def week_of(day):
    return date.fromisoformat(day).isocalendar()[1]


def simulate():
    outlets, logs, recyclers = load_outlets(), load_logs(), load_recyclers()
    build_pools, pooling_source = pick_build_pools(outlets, logs, recyclers)

    weeks = defaultdict(list)
    for log in logs:
        weeks[week_of(log["date"])].append(log)

    weekly, all_pools = [], []
    for week, week_logs in sorted(weeks.items()):
        # Alone: each outlet books its own weekly pickup with the same recycler a pool would use
        own = defaultdict(float)
        for log in week_logs:
            if log["clean"] and log["waste_type"] != "not_food":
                own[(log["outlet_id"], log["waste_type"])] += log["kg"]
        kg_alone = cost_alone_all = 0.0
        outlets_alone = 0
        for (_outlet, waste_type), kg in own.items():
            r = pick_recycler(recyclers, waste_type)
            cost_alone_all += r["pickup_fee_sgd"]
            if kg >= r["min_load_kg"]:          # recycler only comes for a full load
                kg_alone += kg
                outlets_alone += 1

        pools = build_pools(outlets, week_logs, recyclers)
        summary = impact_summary(pools, recyclers)
        all_pools.extend(pools)
        clean_kg = sum(own.values())
        weekly.append({
            "week": week,
            "clean_kg_logged": round(clean_kg, 1),
            "kg_recycled_alone": round(kg_alone, 1),
            "kg_recycled_pooled": summary["kg_diverted"],
            "outlets_recycling_alone": outlets_alone,
            "outlets_recycling_pooled": summary["outlets_served"],
            "pickups_alone": len(own),
            "pickups_pooled": summary["pickups_pooled"],
            "cost_alone_sgd": summary["cost_alone"],
            "cost_pooled_sgd": summary["cost_pooled"],
        })

    def tot(key):
        return round(sum(w[key] for w in weekly), 1)

    n_weeks = len(weekly)
    cost_alone, cost_pooled = tot("cost_alone_sgd"), tot("cost_pooled_sgd")
    per_pickup_alone = cost_alone / max(tot("outlets_recycling_pooled"), 1)
    per_pickup_pooled = cost_pooled / max(tot("outlets_recycling_pooled"), 1)
    results = {
        "label": "Simulated data",
        "period": f"{min(l['date'] for l in logs)} to {max(l['date'] for l in logs)} ({n_weeks} weeks)",
        "pooling_used": pooling_source,
        "outlets": len(outlets),
        "clean_kg_logged": tot("clean_kg_logged"),
        "kg_recycled_alone": tot("kg_recycled_alone"),
        "kg_recycled_pooled": tot("kg_recycled_pooled"),
        "outlets_recycling_alone_per_week": round(tot("outlets_recycling_alone") / n_weeks, 1),
        "outlets_recycling_pooled_per_week": round(tot("outlets_recycling_pooled") / n_weeks, 1),
        "pickups_per_week_alone": round(tot("pickups_alone") / n_weeks, 1),
        "pickups_per_week_pooled": round(tot("pickups_pooled") / n_weeks, 1),
        "cost_alone_sgd": cost_alone,
        "cost_pooled_sgd": cost_pooled,
        "avg_cost_per_outlet_per_pickup_alone_sgd": round(per_pickup_alone, 2),
        "avg_cost_per_outlet_per_pickup_pooled_sgd": round(per_pickup_pooled, 2),
        "saving_pct": round(100 * (cost_alone - cost_pooled) / cost_alone, 1) if cost_alone else 0,
        "example_cost_split": cost_split(max(all_pools, key=lambda p: len(p["outlets"])), recyclers)
        if all_pools else [],
        "weekly": weekly,
    }

    # The app shows the last 7 days of logs, so the slides use that week too
    last = weekly[-1]
    week_logs = weeks[last["week"]]
    served = max(last["outlets_recycling_pooled"], 1)
    results["demo_week"] = {
        "dates": f"{min(l['date'] for l in week_logs)} to {max(l['date'] for l in week_logs)}",
        **last,
        "saving_sgd": round(last["cost_alone_sgd"] - last["cost_pooled_sgd"], 2),
        "saving_pct": round(100 * (last["cost_alone_sgd"] - last["cost_pooled_sgd"])
                            / last["cost_alone_sgd"], 1) if last["cost_alone_sgd"] else 0,
        "cost_per_outlet_alone_sgd": round(last["cost_alone_sgd"] / served, 2),
        "cost_per_outlet_pooled_sgd": round(last["cost_pooled_sgd"] / served, 2),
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
    week = results["demo_week"]
    panels = [
        ("Food waste recycled (kg)", "kg_recycled_alone", "kg_recycled_pooled", "{:,.0f} kg"),
        ("Pickup cost per outlet (SGD)", "cost_per_outlet_alone_sgd",
         "cost_per_outlet_pooled_sgd", "${:,.2f}"),
    ]
    for ax, (title, a_key, p_key, fmt) in zip(axes, panels):
        values = [week[a_key], week[p_key]]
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

    fig.suptitle(f"Pooling lets small outlets recycle, at a lower cost  "
                 f"(simulated, {results['outlets']} outlets, week of {week['dates'][:10]})",
                 fontsize=12.5, color=ink, x=0.02, ha="left")
    fig.text(0.02, 0.01, "Simulated data. Recycler names from NEA; loads, fees, volumes assumed. "
             "'Alone' = each outlet pays a full pickup fee itself. See ASSUMPTIONS.md.", fontsize=8.5, color=muted)
    fig.tight_layout(rect=(0, 0.04, 1, 0.94))
    out = ROOT / "docs" / "impact_chart.png"
    out.parent.mkdir(exist_ok=True)
    fig.savefig(out, facecolor="white")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    res = simulate()
    write_outputs(res)
    draw_chart(res)
    print(f"\nPooling used: {res['pooling_used']}")
    print(f"Both weeks: {res['kg_recycled_pooled']:,.1f} kg pooled, "
          f"{res['saving_pct']:g}% saving")
    w = res["demo_week"]
    print(f"\nSlide numbers = the week the app shows ({w['dates']}, simulated):")
    print(f"  recycled: {w['kg_recycled_alone']:,.0f} kg alone -> {w['kg_recycled_pooled']:,.0f} kg pooled")
    print(f"  outlets able to recycle: {w['outlets_recycling_alone']} alone "
          f"-> {w['outlets_recycling_pooled']} of {res['outlets']} pooled")
    print(f"  pickups: {w['pickups_alone']} separate -> {w['pickups_pooled']} pooled")
    print(f"  cost: S${w['cost_alone_sgd']:,.0f} separate -> S${w['cost_pooled_sgd']:,.0f} pooled "
          f"(S${w['saving_sgd']:,.0f} saved, {w['saving_pct']:g}% less)")
    print(f"  per outlet: S${w['cost_per_outlet_alone_sgd']:.2f} -> S${w['cost_per_outlet_pooled_sgd']:.2f}")