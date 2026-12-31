"""Offline tests for OpenCV mute-icon /match requests and payload parsing."""

from __future__ import annotations

import json
from urllib.request import Request


def test_normalize_url_appends_match_path(proto_mute_match) -> None:
    assert proto_mute_match.normalize_match_url("") is None
    assert proto_mute_match.normalize_match_url(None) is None
    assert proto_mute_match.normalize_match_url("http://192.168.1.1:9004") == (
        "http://192.168.1.1:9004/match"
    )
    assert proto_mute_match.normalize_match_url(" http://192.168.1.1:9004/match ") == (
        "http://192.168.1.1:9004/match"
    )
    try:
        proto_mute_match.normalize_match_url("not-a-url")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid URL should raise")


def test_parse_match_payload_shapes(proto_mute_match) -> None:
    parse = proto_mute_match.match_result_from_payload
    assert parse({"matched": True, "score": 0.93}).matched is True
    assert parse({"matched": False, "score": 0.12}).matched is False
    assert parse({"match": True}).matched is True
    assert parse({"found": False}).matched is False
    assert parse({"max_val": 0.91}, 0.8).matched is True
    assert parse({"max_val": 0.41}, 0.8).matched is False
    assert parse({"data": {"score": 0.88}}, 0.8).matched is True
    assert parse({"best": {"value": 0.5}}, 0.8).matched is False
    assert parse({"match": {"result": True}}).matched is True
    assert parse(True).matched is True
    assert parse(0.81, 0.8).matched is True
    assert parse([{"score": 0.2}, {"score": 0.95}], 0.8).matched is True


def test_saved_match_options_omits_when_empty(proto_mute_match) -> None:
    assert proto_mute_match.saved_match_options({}) == {}
    assert proto_mute_match.saved_match_options(
        {"match_url": "http://192.168.1.1:9004"}
    ) == {
        "match_url": "http://192.168.1.1:9004/match",
        "match_template": proto_mute_match.DEFAULT_MATCH_TEMPLATE,
        "match_threshold": proto_mute_match.DEFAULT_MATCH_THRESHOLD,
        "match_delay": proto_mute_match.DEFAULT_MATCH_DELAY,
    }


def test_match_image_posts_curl_fields(proto_mute_match) -> None:
    captured: dict[str, Request] = {}

    class _Resp:
        def read(self) -> bytes:
            return json.dumps({"matched": True, "score": 0.91}).encode()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_urlopen(request: Request, timeout: float = 0) -> _Resp:
        captured["req"] = request
        return _Resp()

    original = proto_mute_match.urlopen
    proto_mute_match.urlopen = fake_urlopen  # type: ignore[method-assign]
    try:
        result = proto_mute_match.match_image(
            "http://192.168.1.1:9004/match",
            b"\xff\xd8xxxx",
            template_name="mute.jpeg",
            threshold=0.8,
        )
    finally:
        proto_mute_match.urlopen = original  # type: ignore[method-assign]
    assert result.matched is True
    assert result.score == 0.91
    request = captured["req"]
    assert request.full_url == "http://192.168.1.1:9004/match"
    body = request.data
    assert isinstance(body, (bytes, bytearray))
    text = body.decode("latin1")
    assert 'name="file"' in text
    assert 'filename="screenshot.jpg"' in text
    assert 'name="template_name"' in text
    assert "mute.jpeg" in text
    assert 'name="threshold"' in text
    assert "0.8" in text
