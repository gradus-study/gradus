"""``include_images``, size and count caps, fallbacks, log hygiene."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import logging

from tests.acceptance.figure_images.helpers import (
    FIG_ROUTE,
    StubImageSource,
    auth_headers,
    candidate,
    decode_image,
    figure_body,
    figure_client,
    noise_png_bytes,
    png_bytes,
    valid_grant,
)
from tests.adapters.test_tm_retrieval_endpoint import purpose_kb  # noqa: F401 - autouse fixture

ONE_MIB = 1024 * 1024


def _post(chosen, source, **overrides):
    client = figure_client(chosen, image_source=source)
    return client.post(
        FIG_ROUTE,
        headers=auth_headers(),
        json=figure_body(valid_grant(), include_images=True, **overrides),
    )


def test_image_object_has_the_five_fields_and_decodes_to_encoded_size() -> None:
    source = StubImageSource({"a1": png_bytes(640, 480)})
    payload = _post((candidate("a1"),), source).json()
    image = payload["figures"][0]["image"]
    assert set(image) == {"format", "data_base64", "width", "height", "encoded_size"}
    assert image["format"] in {"png", "jpg"}
    assert image["width"] == 640 and image["height"] == 480
    assert len(decode_image(image)) == image["encoded_size"]
    assert source.calls == [("kb-a", "a1")]


def test_image_is_clamped_to_image_max_side() -> None:
    source = StubImageSource({"a1": png_bytes(1200, 800)})
    image = _post((candidate("a1"),), source, image_max_side=256).json()["figures"][0]["image"]
    assert max(image["width"], image["height"]) <= 256


def test_at_most_two_images_per_response() -> None:
    source = StubImageSource(
        {"a1": png_bytes(300, 300), "b1": png_bytes(300, 300), "c1": png_bytes(300, 300)}
    )
    payload = _post((candidate("a1"), candidate("b1"), candidate("c1")), source).json()
    images = [figure["image"] for figure in payload["figures"]]
    assert sum(1 for image in images if image is not None) == 2
    assert images[2] is None
    assert payload.get("image_fallbacks", 0) == 0


def test_normalizer_failure_gives_null_and_counts_one_fallback() -> None:
    source = StubImageSource({"a1": b"not an image", "b1": png_bytes(300, 300)})
    payload = _post((candidate("a1"), candidate("b1")), source).json()
    assert payload["figures"][0]["image"] is None
    assert payload["figures"][1]["image"] is not None
    assert payload["image_fallbacks"] == 1


def test_oversize_image_is_jpeg_retried_under_one_mib() -> None:
    source = StubImageSource({"a1": noise_png_bytes(1024)})
    payload = _post((candidate("a1"),), source).json()
    image = payload["figures"][0]["image"]
    assert image["format"] == "jpg"
    assert image["encoded_size"] <= ONE_MIB
    assert len(decode_image(image)) == image["encoded_size"]
    assert max(image["width"], image["height"]) <= 1024
    assert payload["image_fallbacks"] == 0


def test_missing_image_source_counts_each_attempted_figure() -> None:
    client = figure_client((candidate("a1"), candidate("b1")))
    payload = client.post(
        FIG_ROUTE,
        headers=auth_headers(),
        json=figure_body(valid_grant(), include_images=True),
    ).json()
    assert [figure["image"] for figure in payload["figures"]] == [None, None]
    assert payload["image_fallbacks"] == 2


def test_base64_is_never_logged(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    raw = png_bytes(320, 240)
    source = StubImageSource({"a1": raw})
    payload = _post((candidate("a1"),), source).json()
    encoded = base64.b64encode(raw).decode("ascii")
    image_b64 = payload["figures"][0]["image"]["data_base64"]
    assert image_b64
    assert image_b64 not in caplog.text
    assert encoded not in caplog.text
    for record in caplog.records:
        assert image_b64 not in record.getMessage()
