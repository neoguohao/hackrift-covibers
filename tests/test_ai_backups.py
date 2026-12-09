"""Backup models, saved demo answers (owner: wz)."""

import json
import time
from types import SimpleNamespace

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


def test_busy_primary_then_backup_answers(two_models):
    pending, calls = two_models
    pending.extend([429, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert requested_models(calls) == ["first-model", "backup-model"]


def test_missing_model_skips_straight_to_backup(two_models):
    pending, calls = two_models
    pending.extend([404, CLEAN])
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
    pending.extend([429, 503, 503])
    result = ai.analyse_photo(photo())
    assert len(calls) == 3
    assert result == {**CLEAN, "tip": "Saved demo answer (not live): Recorded tip.",
                      "ai_ok": False, "source": "mock"}


def test_saved_answer_not_used_when_gemini_answers(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].append({**CLEAN, "tip": "Live tip."})
    assert ai.analyse_photo(photo())["tip"] == "Live tip."


def test_saved_answer_never_used_in_gemini_or_mock_mode(two_models, config, saved):
    two_models[0].extend([429, 429, 429])
    assert ai.analyse_photo(photo())["source"] == "unavailable"
    config["RECOGNITION_MODE"] = "mock"
    assert ai.analyse_photo(photo())["source"] == "unavailable"


def test_kitchen_fixture_still_works_after_outage(two_models, config, saved):
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].extend([503, 503, 503])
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


def test_provider_deadline_header_is_separate_from_client_timeout(wire):
    pending, calls = wire
    pending.append(CLEAN)
    ai.analyse_photo(photo())
    assert calls[0].headers["x-server-timeout"] == str(ai.REQUEST_SECONDS)
    assert calls[0].extensions["timeout"]["read"] == ai.REQUEST_SECONDS


def test_normalises_aliases_preserves_order_and_limits_total_calls(config, wire):
    config["GEMINI_MODELS"] = " models/a , ,a,b,models/b,c"
    assert ai._models(config) == ["a", "b", "c"]
    wire[0].extend([503, 429, 503])
    assert ai.analyse_photo(photo())["source"] == "unavailable"
    assert requested_models(wire[1]) == ["a", "b", "c"]


@pytest.mark.parametrize("value", ["a, bad name", "../model", "https://example.invalid/model"])
def test_invalid_configuration_stops_before_provider(config, wire, value):
    config.update(GEMINI_MODELS=value, RECOGNITION_MODE="auto")
    assert ai.analyse_photo(DEMO)["source"] == "unavailable"
    assert wire[1] == []


@pytest.mark.parametrize("outcomes", [
    [400], [401], [403], [503, 401], [429, 404], [503, "invalid-json"], [404, 429, 503],
])
def test_permanent_or_mixed_failures_never_replay(two_models, config, saved, outcomes):
    config["RECOGNITION_MODE"] = "auto"
    pending, calls = two_models
    pending.extend(outcomes)
    result = ai.analyse_photo(photo())
    assert result["source"] == "unavailable" and result["ai_ok"] is False
    assert len(calls) == len(outcomes)


def test_budget_rechecked_after_backoff(two_models, config, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ai, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def delayed_wakeup(delay):
        clock[0] = ai.PROVIDER_SECONDS - ai.REQUEST_SECONDS + delay

    monkeypatch.setattr(ai.asyncio, "sleep", delayed_wakeup)
    config["RECOGNITION_MODE"] = "auto"
    two_models[0].append(503)
    assert ai.analyse_photo(DEMO)["source"] == "mock"
    assert requested_models(two_models[1]) == ["first-model"]


def test_busy_twice_then_third_try_answers(two_models):
    pending, calls = two_models
    pending.extend([503, 503, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert requested_models(calls) == ["first-model", "backup-model", "first-model"]


def test_single_model_gets_three_tries(wire):
    wire[0].extend([503, 429, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert len(wire[1]) == 3


def test_missing_model_then_busy_backup_is_retried(two_models):
    pending, calls = two_models
    pending.extend([404, 503, CLEAN])
    assert ai.analyse_photo(photo())["source"] == "gemini"
    assert requested_models(calls) == ["first-model", "backup-model", "backup-model"]


def test_pauses_between_tries(two_models, monkeypatch):
    pauses = []

    async def record(delay):
        pauses.append(delay)

    monkeypatch.setattr(ai.asyncio, "sleep", record)
    two_models[0].extend([503, 503, 503])
    assert ai.analyse_photo(photo())["source"] == "unavailable"
    assert pauses == [ai.RETRY_DELAY, ai.RETRY_DELAY]


def test_recognition_has_a_bounded_attempt_budget():
    assert ai.MAX_ATTEMPTS == 3
    assert 10 <= ai.REQUEST_SECONDS < ai.PROVIDER_SECONDS <= 25


def test_overall_deadline_caps_every_try_together(config, wire, monkeypatch):
    # Google never answers. Scaled-down clock: 2 full tries fit, a 3rd must not start,
    # and the whole call ends by the overall deadline.
    monkeypatch.setattr(ai, "REQUEST_SECONDS", 0.4)
    monkeypatch.setattr(ai, "PROVIDER_SECONDS", 1.0)
    monkeypatch.setattr(ai, "RETRY_DELAY", 0.1)
    wire[0].extend(["slow", "slow"])
    start = time.monotonic()
    assert ai.analyse_photo(photo())["source"] == "unavailable"
    assert time.monotonic() - start < ai.PROVIDER_SECONDS + 0.2
    assert len(wire[1]) == 2


def test_first_attempt_needs_full_budget_after_preprocessing(config, wire, monkeypatch):
    clock = [0.0]
    prepare = ai._prepare_image

    def slow_prepare(image):
        clock[0] = ai.PROVIDER_SECONDS - ai.REQUEST_SECONDS + 0.1
        return prepare(image)

    monkeypatch.setattr(ai, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(ai, "_prepare_image", slow_prepare)
    config["RECOGNITION_MODE"] = "auto"
    assert ai.analyse_photo(DEMO)["source"] == "mock"
    assert wire[1] == []


def test_late_result_cannot_win_before_the_overall_deadline(two_models, monkeypatch):
    clock = [0.0]
    models = []

    async def request(_key, model, _image, _mime):
        models.append(model)
        if model == "first-model":
            clock[0] += ai.REQUEST_SECONDS + 0.1
            return ai._check_answer(json.dumps({**CLEAN, "tip": "Late primary"}))
        return ai._check_answer(json.dumps({**CLEAN, "tip": "Timely backup"}))

    async def pause(delay):
        clock[0] += delay

    monkeypatch.setattr(ai, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(ai, "_request_model", request)
    monkeypatch.setattr(ai.asyncio, "sleep", pause)
    result = ai.analyse_photo(photo())
    assert models == ["first-model", "backup-model"]
    assert result["source"] == "gemini" and result["tip"] == "Timely backup"


def test_real_settings_allow_two_slow_tries_within_the_cap():
    two_slow_tries = ai.REQUEST_SECONDS + ai.RETRY_DELAY + ai.REQUEST_SECONDS
    assert two_slow_tries + 0.5 <= ai.PROVIDER_SECONDS  # 0.5 s for photo preparation
