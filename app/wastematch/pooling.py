"""Collection map data from Divya's fixtures and the separate coffee walkthrough."""

import csv
from datetime import timedelta
from typing import TypedDict

from .collection import build_pools, dated_contributions
from .contracts import CollectionPool
from .impact import DATA_DIR, cost_split, load_recyclers
from .matching import WASTE_NAMES, sample_matches


def dataset_pools(category):
    """Return the simulated seven-day period and its groups for the selected category."""
    if category not in WASTE_NAMES:
        return None, []
    with (DATA_DIR / "outlets.csv").open(encoding="utf-8", newline="") as file:
        outlets = list(csv.DictReader(file))
    with (DATA_DIR / "logs.csv").open(encoding="utf-8", newline="") as file:
        logs = list(csv.DictReader(file))
    if not logs:
        return None, []
    recyclers = load_recyclers()
    by_id = {outlet["outlet_id"]: outlet for outlet in outlets}
    dated = dated_contributions(logs, by_id)
    last = max(day for day, _ in dated)
    first = last - timedelta(days=6)
    groups = build_pools(outlets, [log for day, log in dated if day >= first], recyclers)
    period = f"{first} to {last}"
    scenarios = []
    for group in groups:
        if group["waste_type"] != category:
            continue
        details = []
        for share in cost_split(group, recyclers):
            oid = share["outlet"]
            outlet = by_id[oid]
            details.append({
                "id": oid, "name": outlet["name"], "area": outlet["area"],
                "lat": float(outlet["lat"]), "lon": float(outlet["lon"]),
                "kg": group["outlet_kg"][oid], "cost_sgd": share["cost_sgd"],
            })
        scenarios.append({
            **group, "outlet_details": details,
            "location": ", ".join(dict.fromkeys(outlet["area"] for outlet in details)),
        })
    return period, scenarios


class SampleOutlet(TypedDict):
    name: str
    area: str
    kg: float
    lat: float
    lon: float


class SamplePool(CollectionPool):
    outlet_details: tuple[SampleOutlet, ...]
    location: str
    waste_type: str
    min_load_kg: float
    ready: bool


_OUTLETS: tuple[SampleOutlet, ...] = (
    {"name": "Café A", "area": "Tanjong Pagar", "kg": 4.0, "lat": 1.2775, "lon": 103.8438},
    {"name": "Café B", "area": "Telok Ayer", "kg": 3.5, "lat": 1.2811, "lon": 103.8487},
    {"name": "Café C", "area": "Chinatown", "kg": 4.5, "lat": 1.2838, "lon": 103.8442},
)
_MIN_LOAD_KG = 10.0


def sample_pool(waste_type: str) -> SamplePool | None:
    """Return the presentation fixture rather than running a pooling algorithm."""
    if waste_type != "coffee_grounds":
        return None
    matches = sample_matches(waste_type)
    if not matches:
        return None
    total_kg = sum(outlet["kg"] for outlet in _OUTLETS)
    return {
        "recycler": matches[0]["company"],
        "outlets": [outlet["name"] for outlet in _OUTLETS],
        "total_kg": total_kg,
        "lat": 1.2764,
        "lon": 103.8446,
        "outlet_details": _OUTLETS,
        "location": "Tanjong Pagar",
        "waste_type": waste_type,
        "min_load_kg": _MIN_LOAD_KG,
        "ready": total_kg >= _MIN_LOAD_KG,
    }
