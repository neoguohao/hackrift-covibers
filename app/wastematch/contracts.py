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
    pickup_fee_sgd: float
    ready: bool


class PoolOutlet(TypedDict):
    area: str
    id: str
    name: str
    lat: float
    lon: float
    kg: float


class PoolCost(TypedDict):
    """One outlet's share of a pooled pickup vs booking the recycler by itself."""
    outlet_id: str
    name: str
    kg: float
    pooled_sgd: float
    alone_sgd: float


class PoolDetail(BuiltPool):
    outlets_detail: list[PoolOutlet]
    kg_to_go: float
    is_mine: bool
    costs: list[PoolCost]


class PoolRecycler(TypedDict):
    company: str
    min_load_kg: float
    pickup_fee_sgd: float


class PoolSnapshot(TypedDict):
    total_kg: float
    ready: bool


class PoolView(TypedDict):
    """pool_view(): one waste type's pools from the real CSVs, plus the user's pool."""
    waste_type: str
    recycler: PoolRecycler | None
    pools: list[PoolDetail]
    my_pool: PoolDetail | None
    before: PoolSnapshot | None
    after: PoolSnapshot | None


class ImpactSummary(TypedDict):
    kg_diverted: float
    cost_alone: float
    cost_pooled: float
