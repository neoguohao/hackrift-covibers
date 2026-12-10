"""pool_view: real CSV data for the Pool and Impact pages."""

import math

import pytest

from app.wastematch.collection import DEMO_OUTLET_ID, outlet_options, pool_view


def test_demo_outlet_is_the_juice_bar():
    assert dict(outlet_options())[DEMO_OUTLET_ID] == "Teck Lim Juice Bar"


def test_juice_bar_plus_10_kg_makes_its_pool_ready():
    view = pool_view("fruit_veg", DEMO_OUTLET_ID, 10)
    assert view["before"] == {"total_kg": 72.9, "ready": False}
    assert view["after"] == {"total_kg": 82.9, "ready": True}
    mine = view["my_pool"]
    assert mine["is_mine"] and mine["ready"] and mine["kg_to_go"] == 0
    assert DEMO_OUTLET_ID in [outlet["id"] for outlet in mine["outlets_detail"]]
    assert view["recycler"] == {"company": "Envcares Pte Ltd", "min_load_kg": 80.0, "pickup_fee_sgd": 80.0}


def test_without_extra_the_pool_is_short():
    view = pool_view("fruit_veg", DEMO_OUTLET_ID)
    assert view["before"] == view["after"] == {"total_kg": 72.9, "ready": False}
    assert view["my_pool"]["kg_to_go"] == 7.1


def test_extra_kg_is_never_saved():
    pool_view("fruit_veg", DEMO_OUTLET_ID, 10)
    assert pool_view("fruit_veg", DEMO_OUTLET_ID)["after"]["total_kg"] == 72.9


@pytest.mark.parametrize("waste_type", ["not_food", "unknown", "plastic"])
def test_types_without_a_recycler_give_an_empty_result(waste_type):
    assert pool_view(waste_type, DEMO_OUTLET_ID, 5) == {
        "waste_type": waste_type, "recycler": None, "pools": [],
        "my_pool": None, "before": None, "after": None,
    }


@pytest.mark.parametrize("waste_type", ["coffee_grounds", "bread", "fruit_veg", "cooked_mixed"])
def test_costs_add_up_to_the_pool_fee(waste_type):
    view = pool_view(waste_type)
    assert view["pools"]
    for pool in view["pools"]:
        costs = pool["costs"]
        assert [c["outlet_id"] for c in costs] == pool["outlets"]
        assert math.isclose(sum(c["pooled_sgd"] for c in costs), pool["pickup_fee_sgd"], abs_tol=1e-9)
        assert all(c["alone_sgd"] == pool["pickup_fee_sgd"] for c in costs)
        assert pool["is_mine"] is False


def test_new_waste_type_for_an_outlet_goes_into_a_pool():
    # The juice bar logs no coffee grounds, so 5 kg starts a new contribution.
    view = pool_view("coffee_grounds", DEMO_OUTLET_ID, 5)
    assert view["before"] is None
    assert view["my_pool"]["outlet_kg"][DEMO_OUTLET_ID] == 5.0


@pytest.mark.parametrize("args", [("fruit_veg", "O20", -1), ("fruit_veg", "O20", float("nan")),
                                  ("fruit_veg", "NOPE", 1), ("fruit_veg", None, 3)])
def test_bad_input_is_rejected(args):
    with pytest.raises(ValueError):
        pool_view(*args)
