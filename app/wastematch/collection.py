"""Wenzhuo's collection grouping from feature/wz-ai at 38fb8ba."""

from datetime import date, timedelta
from decimal import Decimal
import math

from .contracts import BuiltPool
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


def build_pools(outlets, logs, recyclers, radius_km=1.0, window_days=7) -> list[BuiltPool]:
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
