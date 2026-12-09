"""Backup models, saved demo answers and CSV recycler matching (owner: wz)."""

import json

import pytest

from app.wastematch import ai
from test_recognition import CLEAN, DEMO, config, photo, wire  # noqa: F401  (pytest fixtures)


def requested_models(calls):
    return [request.url.path.rsplit("/", 1)[-1].split(":")[0] for request in calls]


@pytest.fixture
def two_models(wire, config):
    config["GEMINI_MODELS"] = " first-model , backup-model "
    return wire


@pytest.fixture
def saved(monkeypatch, tmp_path):
    """A temporary demo_answers.json holding one saved answer for photo()."""
    answers = {ai._photo_id(photo()): {**CLEAN, "tip": "Recorded tip."}}
    path = tmp_path / "demo_answers.json"
    path.write_text(json.dumps(answers))
    monkeypatch.setattr(ai, "DEMO_FILE", path)
    return path


def test_models_setting_falls_back_to_single_model(config):
    config.update(GEMINI_MODELS="a, b,,", GEMINI_MODEL="ignored")
    assert ai._models(config) == ["a", "b"]
    config.update(GEMINI_MODELS="", GEMINI_MODEL="only")
    assert ai._models(config) == ["only"]


def test_busy_model_is_tried_twice_then_backup_answers(two_models):
    pending, calls = two_models
    pending.extend([429, 503, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert requested_models(calls) == ["first-model", "first-model", "backup-model"]


@pytest.mark.parametrize("status", [400, 404])
def test_wrong_model_skips_straight_to_backup(two_models, status):
    pending, calls = two_models
    pending.extend([status, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert requested_models(calls) == ["first-model", "backup-model"]


def test_all_models_rejected_is_configuration_error_not_demo(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].extend([404, 404])
    result = ai.analyse_photo(photo())
    assert result["source"] == "unavailable" and "configuration" in result["tip"]


def test_saved_answer_used_only_after_all_models_busy_in_auto(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    pending, calls = two_models
    pending.extend([429, 429, 404])
    result = ai.analyse_photo(photo())
    assert len(calls) == 3
    assert result == {**CLEAN, "tip": "Saved demo answer (not live): Recorded tip.",
                      "ai_ok": False, "source": "mock"}


def test_saved_answer_not_used_when_gemini_answers(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].append({**CLEAN, "tip": "Live tip."})
    assert ai.analyse_photo(photo())["tip"] == "Live tip."


def test_saved_answer_never_used_in_gemini_or_mock_mode(two_models, config, saved):
    two_models[0].extend([429, 429, 429, 429])
    assert ai.analyse_photo(photo())["source"] == "unavailable"
    config["RECOGNITION_MODE"] = "mock"
    assert ai.analyse_photo(photo())["source"] == "unavailable"


def test_kitchen_fixture_still_works_after_outage(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].extend([503, 503, 503, 503])
    result = ai.analyse_photo(DEMO)
    assert result["source"] == "mock" and "Simulated" in result["tip"]


def test_invalid_or_missing_saved_answers_are_ignored(config, monkeypatch, tmp_path):
    path = tmp_path / "demo_answers.json"
    monkeypatch.setattr(ai, "DEMO_FILE", path)
    assert ai._saved_answer(photo()) is None
    path.write_text(json.dumps({ai._photo_id(photo()): {**CLEAN, "waste_type": "plastic"}}))
    assert ai._saved_answer(photo()) is None
    path.write_text("not json")
    assert ai._saved_answer(photo()) is None


def test_shipped_saved_answers_are_valid():
    answers = json.loads(ai.DEMO_FILE.read_text(encoding="utf-8"))
    assert answers
    for answer in answers.values():
        ai._check_answer(json.dumps(answer))


@pytest.fixture
def recyclers_csv(monkeypatch, tmp_path):
    path = tmp_path / "recyclers.csv"
    path.write_text(
        "﻿company,waste_type,min_load_kg,pickup_fee_sgd,lat,lon\n"
        "Big Co,bread;okara,150,90,1.3,103.8\n"
        "Small Co,bread | spent_grain,40,60,1.3,103.8\n"
        "Bad Co,bread,lots,60,1.3,103.8\n"
        "Other Co,okara,10,60,1.3,103.8\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ai, "RECYCLERS_CSV", path)
    return path


def test_match_recyclers_reads_csv_sorted_by_min_load(recyclers_csv):
    assert ai.match_recyclers("bread") == [
        {"company": "Small Co", "reason": "Listed by NEA as accepting bread."},
        {"company": "Big Co", "reason": "Listed by NEA as accepting bread."},
    ]
    assert [m["company"] for m in ai.match_recyclers("okara")] == ["Other Co", "Big Co"]
    assert ai.match_recyclers("okara")[0]["reason"] == "Listed by NEA as accepting okara (soybean pulp)."


@pytest.mark.parametrize("waste_type", ["not_food", "unknown", "plastic", None])
def test_match_recyclers_empty_for_non_food(recyclers_csv, waste_type):
    assert ai.match_recyclers(waste_type) == []


def test_match_recyclers_missing_csv_returns_empty(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(ai, "RECYCLERS_CSV", tmp_path / "nope.csv")
    assert ai.match_recyclers("bread") == []
    assert "Recycler list not found" in caplog.text


def test_match_recyclers_real_data():
    matches = ai.match_recyclers("coffee_grounds")
    assert matches[0] == {"company": "A1 Environment Pte Ltd",
                          "reason": "Listed by NEA as accepting coffee grounds."}
    assert all(ai.match_recyclers(t) for t in ai.WASTE_NAMES)


def test_server_deadline_meets_gemini_minimum(wire):
    """Gemini returns HTTP 400 for server deadlines under 10 s, even though we wait only 4 s."""
    pending, calls = wire
    pending.append(CLEAN)
    ai.analyse_photo(photo())
    assert calls[0].headers["x-server-timeout"] == "10"
    assert calls[0].extensions["timeout"]["read"] == ai.REQUEST_SECONDS
