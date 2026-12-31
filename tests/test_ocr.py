"""Offline tests for RapidOCR payload parsing and source-name matching."""

from __future__ import annotations

import io
import json
from urllib.error import HTTPError
from urllib.request import Request


def test_normalize_url_appends_ocr_path(proto_ocr) -> None:
    assert proto_ocr.normalize_ocr_url("") is None
    assert proto_ocr.normalize_ocr_url(None) is None
    assert proto_ocr.normalize_ocr_url("http://192.168.1.10:9003") == (
        "http://192.168.1.10:9003/ocr"
    )
    assert proto_ocr.normalize_ocr_url(" http://192.168.1.10:9003/ocr ") == (
        "http://192.168.1.10:9003/ocr"
    )
    try:
        proto_ocr.normalize_ocr_url("not-a-url")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid URL should raise")


def test_match_hdmi_osd_and_keywords(proto_ocr) -> None:
    names = ["HDMI 1", "HDMI 11", "AV"]
    assert proto_ocr.match_source(names, ["HDMI1"]) == "HDMI 1"
    assert proto_ocr.match_source(names, ["HDMI 11"]) == "HDMI 11"
    texts = ["HDMI3暂无发现信号源", "切换信号源"]
    assert proto_ocr.match_source(["HDMI 1", "HDMI 2", "HDMI 3", "AV"], texts) == "HDMI 3"
    assert (
        proto_ocr.match_source_labels(
            [("机顶盒", ["HDMI3", "暂无发现信号源"], True)], texts
        )
        == "机顶盒"
    )
    cleaned = proto_ocr.clean_ocr_texts(["screenshot.jpg", "image", "ocr", *texts])
    assert "screenshot.jpg" not in cleaned
    assert cleaned[0] == "HDMI3暂无发现信号源"


def test_saved_ocr_options_omits_when_empty(proto_ocr) -> None:
    assert proto_ocr.saved_ocr_options({}) == {}
    assert proto_ocr.saved_ocr_options({"ocr_url": "http://127.0.0.1:9003"}) == {
        "ocr_url": "http://127.0.0.1:9003/ocr",
        "ocr_delay": proto_ocr.DEFAULT_OCR_DELAY,
        "ocr_power_on_delay": proto_ocr.DEFAULT_OCR_POWER_ON_DELAY,
    }


def test_recognize_image_posts_multipart(proto_ocr) -> None:
    captured: dict[str, Request] = {}

    class _Resp:
        def read(self) -> bytes:
            return json.dumps({"0": {"rec_txt": "HDMI 1", "score": 0.9}}).encode()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_urlopen(request: Request, timeout: float = 0) -> _Resp:
        captured["req"] = request
        return _Resp()

    original = proto_ocr.urlopen
    proto_ocr.urlopen = fake_urlopen  # type: ignore[method-assign]
    try:
        texts = proto_ocr.recognize_image(
            "http://127.0.0.1:9003/ocr", b"\x89PNG\r\n\x1a\nxxxx"
        )
    finally:
        proto_ocr.urlopen = original  # type: ignore[method-assign]
    assert texts == ["HDMI 1"]
    request = captured["req"]
    assert request.full_url == "http://127.0.0.1:9003/ocr"
    data = request.data or b""
    assert b'name="file"' in data
    assert b"screenshot.png" in data


def test_recognize_image_retries_missing_field(proto_ocr) -> None:
    calls: list[Request] = []

    class _Resp:
        def read(self) -> bytes:
            return json.dumps({"0": {"rec_txt": "AV", "score": 0.9}}).encode()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_urlopen(request: Request, timeout: float = 0) -> _Resp:
        calls.append(request)
        data = request.data or b""
        if b'name="upload"' not in data:
            raise HTTPError(
                request.full_url,
                422,
                "Unprocessable Entity",
                None,
                io.BytesIO(
                    b'{"detail":[{"type":"missing","loc":["body","upload"],'
                    b'"msg":"Field required","input":null}]}'
                ),
            )
        return _Resp()

    original = proto_ocr.urlopen
    proto_ocr.urlopen = fake_urlopen  # type: ignore[method-assign]
    try:
        texts = proto_ocr.recognize_image(
            "http://127.0.0.1:9003/ocr", b"\x89PNG\r\n\x1a\nxxxx"
        )
    finally:
        proto_ocr.urlopen = original  # type: ignore[method-assign]
    assert texts == ["AV"]
    assert len(calls) == 2
    assert b'name="upload"' in (calls[1].data or b"")
