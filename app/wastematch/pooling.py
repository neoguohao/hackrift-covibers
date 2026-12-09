"""Illustrative Pool data for the coffee-grounds Match demonstration."""

from typing import TypedDict

from .contracts import CollectionPool
from .matching import sample_matches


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
        "location": "Sample collection point, Tanjong Pagar",
        "waste_type": waste_type,
        "min_load_kg": _MIN_LOAD_KG,
        "ready": total_kg >= _MIN_LOAD_KG,
    }
