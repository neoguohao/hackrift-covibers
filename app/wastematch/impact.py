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
import math
import re
from pathlib import Path

from .quantities import parse_kg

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
                "min_load_kg": parse_kg(row["min_load_kg"]),
                "pickup_fee_sgd": float(row["pickup_fee_sgd"]),
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
            }
            for row in csv.DictReader(handle)
        ]


def _terms(pool, recyclers):
    """Find (fee, min_load) for the pool's recycler, or (None, None) if unknown."""
    wanted = _norm(pool.get("recycler", ""))
    category = pool.get("waste_type")
    matches = [r for r in recyclers if wanted and category
               and _norm(r.get("company", "")) == wanted and r.get("waste_type") == category]
    if len(matches) != 1:
        return None, None
    row = matches[0]
    fee, minimum = row.get("pickup_fee_sgd"), row.get("min_load_kg")
    if not (_positive(fee) and _positive(minimum)):
        return None, None
    return fee, minimum


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _validate_weights(pool):
    total = pool.get("total_kg")
    outlets = pool.get("outlets")
    if not _positive(total) or not isinstance(outlets, (list, tuple)) or not outlets:
        raise ValueError("Pool requires positive finite weight and outlet IDs")
    if not all(isinstance(o, str) and o.strip() for o in outlets) or len(set(outlets)) != len(outlets):
        raise ValueError("Pool requires distinct outlet IDs")
    if "outlet_kg" in pool:
        weights = pool["outlet_kg"]
        if (not isinstance(weights, dict) or set(weights) != set(outlets)
                or not all(_positive(v) for v in weights.values())
                or not math.isclose(sum(weights.values()), total, rel_tol=0, abs_tol=1e-8)):
            raise ValueError("Outlet weights must reconcile with the pool total")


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

    _validate_weights(pool)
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

    kg_diverted  potential kg in qualifying pools during one simulation period
    cost_alone   if every outlet in those pools booked its own pickup (one fee each)
    cost_pooled  what they pay sharing one pickup per pool (one fee per pool)
    """
    recyclers = recyclers if recyclers is not None else load_recyclers()
    kg_diverted = cost_alone = cost_pooled = 0.0
    pickups = outlets_served = unpriced = 0

    counted = set()
    for pool in pools:
        fee, min_load = _terms(pool, recyclers)
        _validate_weights(pool)
        if fee is None:
            unpriced += 1          # never invent a price: leave it out and count it
            continue
        if pool["total_kg"] < min_load or pool.get("clean", True) is not True:
            continue
        contributions = {(outlet, pool["waste_type"]) for outlet in pool["outlets"]}
        if counted.intersection(contributions):
            raise ValueError("Outlet/category contribution appears in multiple qualifying pools")
        counted.update(contributions)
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