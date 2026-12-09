import asyncio
from io import BytesIO
import json
from pathlib import Path
import time

import httpx
from PIL import Image
import pytest

from app import create_app
from app.wastematch import ai


DEMO = (Path(__file__).resolve().parents[1] / "app/static/images/kitchen-produce.jpg").read_bytes()
CLEAN = {"waste_type": "coffee_grounds", "contaminants": [], "clean_enough": True,
         "tip": "Keep the grounds separate."}


def photo(fmt="PNG", size=(12, 16)):
    stream = BytesIO()
    Image.new("RGB", size).save(stream, format=fmt)
    return stream.getvalue()


@pytest.fixture
def config(client, monkeypatch):
    def forbid_network(*args, **kwargs):
        pytest.fail("Unexpected provider transport")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", forbid_network)
    with client.application.app_context():
        yield client.application.config


@pytest.fixture
def wire(config, monkeypatch):
    """Exercise the installed Gemini SDK over an in-process HTTP transport."""
    pending, calls = [], []
    config.update(RECOGNITION_MODE="gemini", GEMINI_API_KEY="offline-test-key")
    monkeypatch.setattr(ai, "RETRY_DELAY", 0.01)  # keep the offline tests fast

    async def respond(request):
        calls.append(request)
        outcome = pending.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == "slow":
            await asyncio.sleep(20)
            pytest.fail("Provider exceeded deadline")
        if isinstance(outcome, int):
            return httpx.Response(outcome, json={"error": {"message": "private-provider-detail"}})
        return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [
            {"text": outcome if isinstance(outcome, str) else json.dumps(outcome)},
        ]}}]})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(respond))
    yield pending, calls
    assert not pending


@pytest.mark.parametrize("contaminants", [[], ["foil"]])
def test_genuine_results_and_detected_mime(wire, contaminants):
    pending, calls = wire
    pending.append({**CLEAN, "contaminants": contaminants})
    result = ai.analyse_photo(photo(), mime_type="image/jpeg")
    assert result == {**CLEAN, "contaminants": contaminants, "clean_enough": not contaminants,
                      "ai_ok": True, "source": "gemini"}
    part = json.loads(calls[0].content)["contents"][0]["parts"][0]
    assert part["inlineData"]["mimeType"] == "image/jpeg"  # every photo is re-encoded as JPEG
    assert calls[0].extensions["timeout"]["read"] == ai.REQUEST_SECONDS


@pytest.mark.parametrize("answer", [
    *[{k: v for k, v in CLEAN.items() if k != missing} for missing in CLEAN],
    {**CLEAN, "waste_type": "other"}, {**CLEAN, "contaminants": None},
    {**CLEAN, "contaminants": [1]}, {**CLEAN, "clean_enough": 1},
    {**CLEAN, "tip": []}, "private-provider-detail",
])
def test_invalid_answers_do_not_trigger_auto_fallback(config, wire, answer, caplog):
    config["RECOGNITION_MODE"] = "auto"
    wire[0].append(answer)
    result = ai.analyse_photo(DEMO)
    assert (result["source"], result["ai_ok"], result["clean_enough"]) == ("unavailable", False, False)
    assert "private-provider-detail" not in caplog.text


@pytest.mark.parametrize("mode", ["mock", "auto", "gemini"])
def test_invalid_uploads_stop_before_recognition(mode, config, monkeypatch):
    config.update(RECOGNITION_MODE=mode, GEMINI_API_KEY="offline-test-key")
    monkeypatch.setattr(ai, "_demo", lambda *_: pytest.fail("Unexpected demo fallback"))
    for invalid in (b"", bytes(ai.MAX_IMAGE_BYTES + 1), b"invalid", photo("GIF"),
                    photo(size=(ai.MAX_EDGE + 1, 1)), DEMO[:len(DEMO)//2]):
        with pytest.raises(ValueError):
            ai.analyse_photo(invalid)
    monkeypatch.setattr(ai, "MAX_DECODED_PIXELS", 100)
    with pytest.raises(ValueError):
        ai.analyse_photo(photo())


def test_default_mock_is_deterministic_and_fixture_only(config):
    first = ai.analyse_photo(DEMO)
    assert first == ai.analyse_photo(DEMO)
    assert first["source"] == "mock" and not first["ai_ok"]
    assert "Simulated" in first["tip"]
    assert ai.analyse_photo(photo())["source"] == "unavailable"


def test_recognition_configuration(isolated_env, monkeypatch):
    isolated_env.write_text("GEMINI_API_KEY=fixture\nGEMINI_MODEL=fixture-model\nRECOGNITION_MODE=auto\n")
    monkeypatch.setenv("RECOGNITION_MODE", "mock")
    settings = create_app().config
    assert (settings["GEMINI_API_KEY"], settings["GEMINI_MODEL"], settings["RECOGNITION_MODE"]) == (
        "fixture", "fixture-model", "mock")


def test_missing_key_is_configuration_failure(config):
    config["RECOGNITION_MODE"] = "auto"
    result = ai.analyse_photo(DEMO)
    assert result["source"] == "unavailable" and "configuration" in result["tip"]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_configuration_errors_are_not_retried_or_simulated(status, config, wire, caplog):
    config["RECOGNITION_MODE"] = "auto"
    wire[0].append(status)
    result = ai.analyse_photo(DEMO)
    assert result["source"] == "unavailable" and "configuration" in result["tip"]
    assert str(status) in caplog.text
    assert all(secret not in caplog.text for secret in ("private-provider-detail", "offline-test-key"))


@pytest.mark.parametrize(("mode", "known", "source"), [
    ("auto", True, "mock"), ("auto", False, "unavailable"), ("gemini", True, "unavailable"),
])
def test_transient_failure_is_retried(mode, known, source, config, wire, caplog):
    config["RECOGNITION_MODE"] = mode
    wire[0].extend([429, httpx.ReadTimeout("private-provider-detail"), 503])
    result = ai.analyse_photo(DEMO if known else photo())
    assert len(wire[1]) == 3
    assert result["source"] == source and not result["ai_ok"]
    assert "private-provider-detail" not in caplog.text


def test_retry_recovers(wire):
    wire[0].extend([503, CLEAN])
    assert ai.analyse_photo(DEMO)["source"] == "gemini"


def test_total_deadline_cancels_slow_provider(config, wire, monkeypatch):
    config["RECOGNITION_MODE"] = "auto"
    monkeypatch.setattr(ai, "PROVIDER_SECONDS", 1)
    monkeypatch.setattr(ai, "REQUEST_SECONDS", 0.8)
    wire[0].append("slow")
    start = time.monotonic()
    assert ai.analyse_photo(DEMO)["source"] == "mock"
    assert time.monotonic() - start < 3
    assert len(wire[1]) == 1
