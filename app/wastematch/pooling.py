"""Collection map data from Divya's fixtures and the separate coffee walkthrough."""

from typing import TypedDict

from .collection import pool_period, pool_view
from .contracts import BuiltPool, CollectionPool
from .matching import WASTE_NAMES, sample_matches


def dataset_pools(category, outlet_id=None):
    period, scenarios, _ = dataset_pool_view(category, outlet_id)
    return period, scenarios


def dataset_pool_view(category, outlet_id=None, extra_kg=0):
    """Adapt Wenzhuo's shared view to the existing map and booking payload."""
    if category not in WASTE_NAMES:
        return None, [], None
    period = pool_period()
    view = pool_view(category, outlet_id, extra_kg)
    scenarios = []
    for pool in view["pools"]:
        fees = {row["outlet_id"]: row["pooled_sgd"] for row in pool["costs"]}
        details = [{**outlet, "cost_sgd": fees[outlet["id"]]} for outlet in pool["outlets_detail"]]
        scenario = {key: pool[key] for key in BuiltPool.__required_keys__}
        scenario.update(outlet_details=details,
                        location=", ".join(dict.fromkeys(outlet["area"] for outlet in details)))
        if outlet_id:
            scenario["is_mine"] = pool["is_mine"]
        scenarios.append(scenario)
    return period, scenarios, view["before"]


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
