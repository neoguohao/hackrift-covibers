"""Cost and impact numbers for WasteMatch pools (owner: d).

All prices and minimum loads come from app/data/recyclers.csv, which holds
SIMULATED values (see app/data/ASSUMPTIONS.md). Show "Simulated data" next to
anything this module returns.

Public functions
----------------
cost_split(pool)        -> [{outlet, kg, share, cost_sgd}]  who pays what in one pooled pickup
impact_summary(pools)   -> {kg_diverted, cost_alone, cost_pooled, ...}  dashboard totals
"""

import csv
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RECYCLERS_CSV = DATA_DIR / "recyclers.csv"


# ---------------------------------------------------------------- helpers

def _norm(name):
    """'A1 Environment Pte Ltd' and 'A1 Environment' both become 'a1 environment'."""
    name = re.sub(r"[^a-z0-9 ]", " ", str(name).lower())
    name = re.sub(r"\b(pte|ltd|limited|private)\b", " ", name)
    return " ".join(name.split())


def load_recyclers(path=RECYCLERS_CSV):
    """Read recyclers.csv into a list of dicts with numbers converted."""
    with open(path, newline="", encoding="utf-8") as handle:
        return [
            {
                "company": row["company"],
                "waste_type": row["waste_type"],
                "min_load_kg": float(row["min_load_kg"]),
                "pickup_fee_sgd": float(row["pickup_fee_sgd"]),
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
            }
            for row in csv.DictReader(handle)
        ]


def _terms(pool, recyclers):
    """Find (fee, min_load) for the pool's recycler, or (None, None) if unknown."""
    wanted = _norm(pool.get("recycler", ""))
    same_company = [r for r in recyclers if _norm(r["company"]) == wanted]
    waste_type = pool.get("waste_type")
    exact = [r for r in same_company if r["waste_type"] == waste_type]
    match = (exact or same_company or [None])[0]
    if match is None:
        return None, None
    return match["pickup_fee_sgd"], match["min_load_kg"]


def _is_ready(pool, min_load):
    """A pool counts only if the shared pickup actually happens."""
    if "ready" in pool:
        return bool(pool["ready"])
    limit = pool.get("min_load_kg", min_load)
    return limit is None or float(pool["total_kg"]) >= float(limit)


# ---------------------------------------------------------------- public API

def cost_split(pool, recyclers=None):
    """Split one pooled pickup fee between its outlets by their share of the kg.

    Uses pool["outlet_kg"] ({outlet: kg}) when build_pools provides it.
    Without it, the fee is split evenly and each row says basis="equal".
    Rounded to cents; any leftover cent goes to the biggest contributor,
    so the rows always add up to the fee exactly.
    """
    recyclers = recyclers if recyclers is not None else load_recyclers()
    fee, _ = _terms(pool, recyclers)
    if fee is None:
        raise ValueError(f"No pickup fee for recycler {pool.get('recycler')!r} in recyclers.csv")

    outlet_kg = pool.get("outlet_kg")
    if outlet_kg:
        basis = "kg"
        weights = {o: float(kg) for o, kg in outlet_kg.items()}
    else:
        basis = "equal"
        weights = {o: 1.0 for o in pool["outlets"]}

    total = sum(weights.values())
    rows = []
    for outlet, weight in weights.items():
        share = weight / total
        rows.append({
            "outlet": outlet,
            "kg": round(weight, 1) if basis == "kg" else None,
            "share": round(share, 4),
            "cost_sgd": round(fee * share, 2),
            "basis": basis,
        })

    leftover = round(fee - sum(r["cost_sgd"] for r in rows), 2)
    if rows and leftover:
        biggest = max(rows, key=lambda r: r["share"])
        biggest["cost_sgd"] = round(biggest["cost_sgd"] + leftover, 2)
    return rows


def impact_summary(pools, recyclers=None):
    """Totals for the dashboard, across every pool that is ready for pickup.

    kg_diverted  kg in ready pools: recycled instead of burned
    cost_alone   if every outlet in those pools booked its own pickup (one fee each)
    cost_pooled  what they pay sharing one pickup per pool (one fee per pool)
    """
    recyclers = recyclers if recyclers is not None else load_recyclers()
    kg_diverted = cost_alone = cost_pooled = 0.0
    pickups = outlets_served = unpriced = 0

    for pool in pools:
        fee, min_load = _terms(pool, recyclers)
        if not _is_ready(pool, min_load):
            continue
        if fee is None:
            unpriced += 1          # never invent a price: leave it out and count it
            continue
        n_outlets = len(pool["outlets"])
        kg_diverted += float(pool["total_kg"])
        cost_alone += fee * n_outlets
        cost_pooled += fee
        pickups += 1
        outlets_served += n_outlets

    saving = cost_alone - cost_pooled
    return {
        "kg_diverted": round(kg_diverted, 1),
        "cost_alone": round(cost_alone, 2),
        "cost_pooled": round(cost_pooled, 2),
        "saving_sgd": round(saving, 2),
        "saving_pct": round(100 * saving / cost_alone, 1) if cost_alone else 0.0,
        "pickups_pooled": pickups,
        "outlets_served": outlets_served,
        "unpriced_pools": unpriced,
        "simulated": True,
    }