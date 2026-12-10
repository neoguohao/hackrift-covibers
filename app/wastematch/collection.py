"""Wenzhuo's collection grouping from feature/wz-ai at 38fb8ba."""

import csv
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
import math
from pathlib import Path

from .contracts import BuiltPool, PoolDetail, PoolView
from .matching import WASTE_NAMES, _number, recycler_options


def _km(a, b):
    """Straight-line distance in km between two (lat, lon) points (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def _is_clean(value):
    """Accept True from code and 'True'/'true' straight from a CSV."""
    return value is True or str(value).strip().lower() == "true"


def dated_contributions(logs, outlet_ids):
    """Validate daily contribution identities before any grouping or filtering."""
    seen = set()
    dated = []
    for log in logs:
        day = date.fromisoformat(str(log.get("date", "")))
        key = day, log.get("outlet_id")
        if key in seen:
            raise ValueError("Duplicate daily contribution")
        if key[1] not in outlet_ids:
            raise ValueError("Unknown outlet in waste logs")
        if str(log.get("clean")).strip().lower() not in ("false", "true"):
            raise ValueError("Invalid clean flag")
        seen.add(key)
        dated.append((day, log))
    return dated


def build_pools(outlets, logs, recyclers, radius_km=1.0, window_days=7, extra=None) -> list[BuiltPool]:
    """Group nearby outlets with the same waste type into shared pickups. No AI, deterministic.

    1. Clean logs from the last `window_days` (counting back from the latest date in
       `logs`) are summed per outlet and waste type. not_food/unknown are skipped.
    2. Each waste type uses the recycler with the smallest min_load_kg (same rule as
       match_recyclers) from `recyclers`. A type with no recycler is skipped.
    3. Greedy: the unassigned outlet with the most kg is the seed. Unassigned outlets
       within `radius_km` of the seed join, nearest first, until the pool reaches the
       minimum. Repeat until every outlet is in a pool. A big outlet can pool alone.
    4. Leftovers: a not-ready pool joins the nearest ready pool of the same waste type
       if ALL its outlets are within `radius_km` of that pool's seed. Others stay not-ready.
    `extra` (optional) is {(outlet_id, waste_type): kg} added to those totals before
    grouping, e.g. the kg just confirmed on Snap. It is never saved anywhere.
    `outlets` are outlet IDs (as d's impact.py expects); `outlet_names` are for display.
    `lat`/`lon` mark the pool area (kg-weighted centre) for the map, not a drop-off point:
    one shared booking, and the truck collects from each outlet in the pool.
    """
    if not isinstance(window_days, int) or window_days < 1:
        raise ValueError("window_days must be a whole number of days, at least 1")
    if not math.isfinite(radius_km) or radius_km <= 0:
        raise ValueError("Invalid pool radius")
    places = {}
    for outlet in outlets:
        lat, lon = _number(outlet.get("lat")), _number(outlet.get("lon"))
        oid = outlet.get("outlet_id")
        if (not isinstance(oid, str) or not oid.strip() or oid in places
                or lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180):
            raise ValueError("Invalid or duplicate outlet")
        places[oid] = (str(outlet.get("name") or oid), lat, lon)

    dated = dated_contributions(logs, places)
    if not dated:
        return []
    first_day = max(day for day, _ in dated) - timedelta(days=window_days - 1)

    kg_by_type = {}  # waste_type -> {outlet_id: kg}
    for day, log in dated:
        waste_type = log.get("waste_type")
        if day < first_day or not _is_clean(log.get("clean")) or waste_type not in WASTE_NAMES:
            continue
        outlet_id, kg = log["outlet_id"], _number(log.get("kg"))
        if kg is None or kg <= 0:
            raise ValueError("Invalid clean waste quantity")
        per_outlet = kg_by_type.setdefault(waste_type, {})
        per_outlet[outlet_id] = per_outlet.get(outlet_id, 0) + Decimal(str(kg))
    for (outlet_id, waste_type), kg in (extra or {}).items():
        kg = _number(kg)
        if outlet_id not in places or waste_type not in WASTE_NAMES or kg is None or kg < 0:
            raise ValueError("Invalid extra contribution")
        if kg:
            per_outlet = kg_by_type.setdefault(waste_type, {})
            per_outlet[outlet_id] = per_outlet.get(outlet_id, 0) + Decimal(str(kg))

    pools = []
    for waste_type in WASTE_NAMES:  # fixed order, so the result is always the same
        per_outlet = kg_by_type.get(waste_type)
        options = recycler_options(recyclers, waste_type) if per_outlet else []
        if not options:
            continue
        recycler = options[0]
        minimum = Decimal(str(recycler["min_load_kg"]))
        left = sorted(per_outlet, key=lambda o: (-per_outlet[o], o))  # most kg first
        groups = []  # each group is a list of outlet IDs; the first one is its seed
        while left:
            seed = left.pop(0)
            members, total = [seed], per_outlet[seed]
            nearby = sorted((_km(places[seed][1:], places[o][1:]), o) for o in left)
            for distance, other in nearby:
                if total >= minimum or distance > radius_km:
                    break
                members.append(other)
                left.remove(other)
                total += per_outlet[other]
            groups.append(members)

        def group_total(group):
            return sum(per_outlet[o] for o in group)

        def km_between(a, b):
            return _km(places[a][1:], places[b][1:])

        # Leftovers: a not-ready group joins the nearest ready group (seed to seed) if
        # ALL its outlets are within radius_km of that ready group's seed.
        ready = [group for group in groups if group_total(group) >= minimum]
        merged = []
        for group in groups:
            if group in ready:
                continue
            hosts = [host for host in ready
                     if all(km_between(o, host[0]) <= radius_km for o in group)]
            if hosts:
                min(hosts, key=lambda host: km_between(group[0], host[0])).extend(group)
                merged.append(group)
        groups = [group for group in groups if not any(group is m for m in merged)]

        for members in groups:
            total = sum(per_outlet[o] for o in members)
            outlet_kg = {o: float(per_outlet[o]) for o in members}
            total_kg = float(total)
            pools.append({
                "recycler": recycler["company"],
                "waste_type": waste_type,
                "outlets": members,
                "outlet_names": [places[o][0] for o in members],
                "outlet_kg": outlet_kg,
                "total_kg": total_kg,
                "min_load_kg": recycler["min_load_kg"],
                "pickup_fee_sgd": recycler["pickup_fee_sgd"],
                "ready": total >= minimum,
                # Pool area: kg-weighted centre of the outlets, for the map only. Not a
                # drop-off point: the truck collects from each outlet on one shared booking.
                "lat": round(sum(places[o][1] * outlet_kg[o] for o in members) / total_kg, 5),
                "lon": round(sum(places[o][2] * outlet_kg[o] for o in members) / total_kg, 5),
            })
    return pools


# ---------------------------------------------------------------- pool_view (for the Pool page)

# The demo café on the Pool page: "Teck Lim Juice Bar", whose fruit_veg pool is just
# short of the 80 kg minimum, so a Snap of ~10 kg visibly makes the pool ready.
DEMO_OUTLET_ID = "O20"
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@lru_cache(maxsize=1)
def _read_data():
    """Read outlets.csv, logs.csv and recyclers.csv once; later calls reuse them."""
    from .impact import load_recyclers  # imported here: impact.py is d's module

    def read(name):
        with (_DATA_DIR / name).open(encoding="utf-8-sig", newline="") as file:
            return tuple(csv.DictReader(file))

    return read("outlets.csv"), read("logs.csv"), tuple(load_recyclers())


def pool_recycler_terms():
    """Return the bundled recycler terms used to build dataset pools."""
    _, _, recyclers = _read_data()
    return recyclers


def pool_period():
    _, logs, _ = _read_data()
    if not logs:
        return None
    last = max(date.fromisoformat(log["date"]) for log in logs)
    return f"{last - timedelta(days=6)} to {last}"


def outlet_options() -> list[tuple[str, str]]:
    """[(outlet_id, name)] for a dropdown, in the order of outlets.csv."""
    outlets, _, _ = _read_data()
    return [(row["outlet_id"], row["name"]) for row in outlets]


def pool_view(waste_type, my_outlet_id=None, extra_kg=0.0, radius_km=1.0, window_days=7) -> PoolView:
    """Everything the Pool and Impact pages need for one waste type, from the real CSVs.

    extra_kg is the weight the user just confirmed on Snap. It is added to my_outlet_id's
    total for this waste type BEFORE pooling, only for this call (never saved).
    "before" is the pool that held my outlet without extra_kg; "after" is with it.
    Unknown types, or types with no recycler, return recycler=None and no pools.
    """
    extra = _number(extra_kg)
    if extra is None or extra < 0:
        raise ValueError("extra_kg must be a number of 0 or more")
    outlets, logs, recyclers = _read_data()
    known = {row["outlet_id"] for row in outlets}
    if my_outlet_id is not None and my_outlet_id not in known:
        raise ValueError("Unknown outlet")
    if extra and my_outlet_id is None:
        raise ValueError("extra_kg needs my_outlet_id")

    empty: PoolView = {"waste_type": waste_type, "recycler": None, "pools": [],
                       "my_pool": None, "before": None, "after": None}
    options = recycler_options(recyclers, waste_type)
    if not options:
        return empty
    empty["recycler"] = {key: options[0][key] for key in ("company", "min_load_kg", "pickup_fee_sgd")}

    def mine(pools):
        return next((pool for pool in pools if my_outlet_id in pool["outlets"]), None)

    def summary(pool):
        return None if pool is None else {"total_kg": pool["total_kg"], "ready": pool["ready"]}

    def of_type(pools):
        return [pool for pool in pools if pool["waste_type"] == waste_type]

    dated_contributions(logs, known)
    base = of_type(build_pools(outlets, logs, recyclers, radius_km, window_days))
    if extra:
        added = {(my_outlet_id, waste_type): extra}
        pools = of_type(build_pools(outlets, logs, recyclers, radius_km, window_days, added))
    else:
        pools = base
    detailed = [_detail(pool, outlets, recyclers, my_outlet_id) for pool in pools]
    return {**empty, "pools": detailed,
            "my_pool": next((pool for pool in detailed if pool["is_mine"]), None),
            "before": summary(mine(base)), "after": summary(mine(pools))}


def _detail(pool, outlets, recyclers, my_outlet_id) -> PoolDetail:
    """Add per-outlet places, kg to go, is_mine and d's cost split to one pool."""
    from .impact import cost_split  # d's rule: share of one fee, by kg

    by_id = {row["outlet_id"]: row for row in outlets}
    fee = pool["pickup_fee_sgd"]
    return {
        **pool,
        "outlets_detail": [
            {"id": oid, "name": by_id[oid]["name"], "lat": float(by_id[oid]["lat"]),
             "lon": float(by_id[oid]["lon"]), "area": by_id[oid]["area"], "kg": pool["outlet_kg"][oid]}
            for oid in pool["outlets"]
        ],
        "kg_to_go": 0.0 if pool["ready"] else round(pool["min_load_kg"] - pool["total_kg"], 1),
        "is_mine": my_outlet_id in pool["outlets"],
        # alone_sgd follows d's impact_summary: an outlet booking by itself pays the full fee.
        "costs": [
            {"outlet_id": row["outlet"], "name": by_id[row["outlet"]]["name"],
             "kg": pool["outlet_kg"][row["outlet"]], "pooled_sgd": row["cost_sgd"],
             "alone_sgd": fee}
            for row in cost_split(pool, list(recyclers))
        ],
    }
