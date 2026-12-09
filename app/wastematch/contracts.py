"""Shared output shapes for WasteMatch features."""

from typing import Literal, TypedDict, get_args

WasteType = Literal[
    "coffee_grounds", "bread", "okara", "spent_grain", "fruit_veg", "cooked_mixed", "not_food",
]
WASTE_TYPES = get_args(WasteType)
RecognitionWasteType = WasteType | Literal["unknown"]
RecognitionSource = Literal["gemini", "mock", "unavailable"]


class RecognitionResult(TypedDict):
    waste_type: RecognitionWasteType
    contaminants: list[str]
    clean_enough: bool
    tip: str
    ai_ok: bool
    source: RecognitionSource


class RecyclerMatch(TypedDict):
    company: str
    reason: str


class CollectionPool(TypedDict):
    recycler: str
    outlets: list[str]
    total_kg: float
    lat: float
    lon: float


class BuiltPool(CollectionPool):
    """A pool from build_pools. outlets holds outlet IDs, matching the outlet_kg keys."""
    waste_type: WasteType
    outlet_names: list[str]
    outlet_kg: dict[str, float]
    min_load_kg: float
    pickup_fee_sgd: float | None
    ready: bool


class ImpactSummary(TypedDict):
    kg_diverted: float
    cost_alone: float
    cost_pooled: float
