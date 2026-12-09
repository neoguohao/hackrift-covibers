"""Sample recycler matches for the documented coffee-grounds demonstration."""

from . import ai
from .contracts import RecyclerMatch


def sample_matches(waste_type: str) -> list[RecyclerMatch]:
    """Expose the current fixed fixture only for its intended category."""
    if waste_type != "coffee_grounds":
        return []
    return ai.match_recyclers(waste_type)
