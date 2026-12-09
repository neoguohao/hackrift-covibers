"""Adapt the Pool walkthrough's sample collection to D's impact interface."""

from .impact import impact_summary, load_recyclers
from .pooling import SamplePool


def sample_summary(pool: SamplePool):
    if not pool["ready"]:
        return None
    terms = next((
        row for row in load_recyclers()
        if row["company"] == "A1 Environment Pte Ltd" and row["waste_type"] == pool["waste_type"]
    ), None)
    if terms is None:
        return None
    # Keep D's simulated fee and use the threshold from the Pool walkthrough.
    return impact_summary([pool], [{**terms, "min_load_kg": pool["min_load_kg"]}])
