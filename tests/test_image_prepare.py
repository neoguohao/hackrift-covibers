"""Phone photos are prepared (first frame, upright, RGB, <=1600 px JPEG) before Gemini."""

import base64
import hashlib
from io import BytesIO
import json

from PIL import Image
import pytest

from app.wastematch import ai
from test_recognition import CLEAN, DEMO, config, wire  # noqa: F401  (pytest fixtures)


def jpeg(size, color="green", **save):
    stream = BytesIO()
    Image.new("RGB", size, color).save(stream, format="JPEG", **save)
    return stream.getvalue()


def mpo(first=(400, 300), second=(200, 150)):
    """Like an iPhone JPEG: a main picture plus a hidden second frame (gain map/depth)."""
    stream = BytesIO()
    Image.new("RGB", first, "red").save(stream, format="MPO", save_all=True,
                                        append_images=[Image.new("RGB", second, "blue")])
    return stream.getvalue()


def sent_image(calls):
    part = json.loads(calls[0].content)["contents"][0]["parts"][0]["inlineData"]
    assert part["mimeType"] == "image/jpeg"
    image = Image.open(BytesIO(base64.urlsafe_b64decode(part["data"])))
    return image


def test_12mp_phone_photo_is_accepted_and_sent_resized(wire):
    pending, calls = wire
    pending.append(CLEAN)
    assert ai.analyse_photo(jpeg((4032, 3024)))["source"] == "gemini"
    image = sent_image(calls)
    assert image.format == "JPEG" and image.mode == "RGB"
    assert image.size == (1600, 1200)  # longest side 1600, aspect ratio kept


def test_large_jpeg_is_subsampled_before_full_decode(wire):
    pending, calls = wire
    pending.append(CLEAN)
    assert ai.analyse_photo(jpeg((8064, 6048)))["source"] == "gemini"
    assert sent_image(calls).size == (1600, 1200)


def test_two_frame_mpo_is_accepted_and_sent_as_one_frame(wire):
    original = mpo()
    assert getattr(Image.open(BytesIO(original)), "n_frames", 1) == 2
    pending, calls = wire
    pending.append(CLEAN)
    assert ai.analyse_photo(original)["source"] == "gemini"
    image = sent_image(calls)
    assert image.format == "JPEG" and getattr(image, "n_frames", 1) == 1
    assert image.size == (400, 300)  # the first (main) frame, not the hidden one
    assert image.getpixel((200, 150))[0] > 200  # red main picture, not the blue extra frame


def test_animated_png_is_rejected_before_provider(config):
    stream = BytesIO()
    Image.new("RGB", (20, 20), "red").save(
        stream, format="PNG", save_all=True, append_images=[Image.new("RGB", (20, 20), "blue")],
    )
    with pytest.raises(ValueError, match="single-frame"):
        ai.analyse_photo(stream.getvalue())


def test_small_image_still_works_and_is_not_enlarged(wire):
    pending, calls = wire
    pending.append(CLEAN)
    assert ai.analyse_photo(jpeg((120, 90)))["source"] == "gemini"
    assert sent_image(calls).size == (120, 90)


def test_phone_rotation_is_applied(wire):
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90 degrees": how phones store portrait photos
    pending, calls = wire
    pending.append(CLEAN)
    ai.analyse_photo(jpeg((400, 200), exif=exif))
    assert sent_image(calls).size == (200, 400)


def test_prepared_jpeg_discards_exif_and_gps():
    exif = Image.Exif()
    exif[315] = "Synthetic metadata marker"
    exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0)}
    with Image.open(BytesIO(ai._prepare_image(jpeg((16, 12), exif=exif)))) as image:
        assert not image.getexif()


def test_transparent_png_is_sent_on_white(wire):
    stream = BytesIO()
    Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(stream, format="PNG")
    pending, calls = wire
    pending.append(CLEAN)
    ai.analyse_photo(stream.getvalue())
    assert min(sent_image(calls).getpixel((25, 25))) > 240


@pytest.mark.parametrize("size", [(ai.MAX_EDGE + 1, 1), (9000, 6000)])
def test_absurdly_large_images_are_still_rejected(config, size):
    stream = BytesIO()
    Image.new("1", size).save(stream, format="PNG")  # tiny file, huge picture
    assert len(stream.getvalue()) <= ai.MAX_IMAGE_BYTES
    with pytest.raises(ValueError, match="dimensions"):
        ai.analyse_photo(stream.getvalue())


def test_upload_size_limit_is_unchanged(config):
    with pytest.raises(ValueError, match="5 MiB"):
        ai.analyse_photo(bytes(ai.MAX_IMAGE_BYTES + 1))


def test_demo_fingerprints_use_original_bytes(config, wire, monkeypatch, tmp_path):
    original = jpeg((4032, 3024))
    assert ai._photo_id(original) == hashlib.sha256(original).hexdigest()
    assert ai._photo_id(original) != ai._photo_id(ai._prepare_image(original))
    saved = tmp_path / "demo_answers.json"
    saved.write_text(json.dumps({hashlib.sha256(original).hexdigest(): CLEAN}))
    monkeypatch.setattr(ai, "DEMO_FILE", saved)
    config["RECOGNITION_MODE"] = "auto"
    wire[0].extend([503, 503, 503])  # Gemini busy: fall back to the saved answer for this photo
    result = ai.analyse_photo(original)
    assert (result["source"], result["waste_type"]) == ("mock", CLEAN["waste_type"])


def test_kitchen_fixture_still_recognised_in_mock_mode(config):
    config["RECOGNITION_MODE"] = "mock"
    assert ai.analyse_photo(DEMO)["source"] == "mock"
    assert ai.analyse_mock_photo(DEMO)["source"] == "mock"
