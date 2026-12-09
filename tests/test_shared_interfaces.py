from io import BytesIO
from pathlib import Path
from typing import get_args

from PIL import Image

from app.wastematch import ai, contracts


def test_recognition_uses_agreed_categories_and_keeps_unknown_separate():
    assert contracts.WASTE_TYPES == (
        "coffee_grounds", "bread", "okara", "spent_grain", "fruit_veg", "cooked_mixed", "not_food",
    )
    assert tuple(ai.WASTE_TYPES) == contracts.WASTE_TYPES
    assert "unknown" not in ai.WASTE_TYPES
    assert set(get_args(contracts.RecognitionSource)) == {"gemini", "mock", "unavailable"}


def test_mock_and_unavailable_results_share_the_output_contract(client):
    fixture = Path(client.application.static_folder) / "images/kitchen-produce.jpg"
    unknown_image = BytesIO()
    Image.new("RGB", (2, 2)).save(unknown_image, format="PNG")
    with client.application.app_context():
        demo = ai.analyse_photo(fixture.read_bytes())
        unavailable = ai.analyse_photo(unknown_image.getvalue())

    assert demo.keys() == unavailable.keys() == contracts.RecognitionResult.__required_keys__
    assert (demo["source"], demo["ai_ok"]) == ("mock", False)
    assert (unavailable["source"], unavailable["waste_type"], unavailable["clean_enough"]) == (
        "unavailable", "unknown", False,
    )


def test_existing_stubs_supply_the_required_output_fields():
    matches = ai.match_recyclers("coffee_grounds")
    outlets = [{"outlet_id": "O1", "name": "Cafe A", "lat": 1.28, "lon": 103.84},
               {"outlet_id": "O2", "name": "Cafe B", "lat": 1.281, "lon": 103.841}]
    logs = [{"date": "2026-12-01", "outlet_id": o, "waste_type": "coffee_grounds",
             "kg": 5, "clean": True} for o in ("O1", "O2")]
    recyclers = [{"company": "A1 Environment Pte Ltd", "waste_type": "coffee_grounds",
                  "min_load_kg": 10, "pickup_fee_sgd": 85}]
    pools = ai.build_pools(outlets, logs, recyclers)
    assert matches and pools
    for match in matches:
        assert contracts.RecyclerMatch.__required_keys__ <= match.keys()
        assert isinstance(match["company"], str)
        assert isinstance(match["reason"], str)
    for pool in pools:
        assert contracts.CollectionPool.__required_keys__ <= pool.keys()
        assert isinstance(pool["recycler"], str)
        assert isinstance(pool["outlets"], list)
        assert all(isinstance(outlet, str) for outlet in pool["outlets"])
        for field in ("total_kg", "lat", "lon"):
            assert type(pool[field]) in (int, float)
