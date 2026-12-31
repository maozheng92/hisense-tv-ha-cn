"""Volume OSD crop and RapidOCR classification, without Home Assistant."""

from __future__ import annotations

import io

from PIL import Image


def _jpeg(width: int = 1920, height: int = 1080) -> bytes:
    image = Image.new("RGB", (width, height), (12, 16, 24))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_crop_keeps_the_top_center_volume_band(proto_volume_ocr) -> None:
    cropped = proto_volume_ocr.crop_volume_osd(_jpeg())
    with Image.open(io.BytesIO(cropped)) as frame:
        assert frame.size == (840, 120)


def test_speaker_adjust_kind(proto_volume_ocr) -> None:
    assert proto_volume_ocr.speaker_adjust_kind(0) == "none"
    assert proto_volume_ocr.speaker_adjust_kind(1) == "burst"
    assert proto_volume_ocr.speaker_adjust_kind(-2) == "burst"
    assert proto_volume_ocr.speaker_adjust_kind(3) == "exact"
    assert proto_volume_ocr.speaker_adjust_kind(-3) == "exact"
    assert proto_volume_ocr.speaker_adjust_kind(4) == "probe"
    assert proto_volume_ocr.speaker_adjust_kind(-10) == "probe"


def test_speaker_level_and_earc_modes(proto_volume_ocr) -> None:
    speaker = proto_volume_ocr.parse_volume_ocr(["HDMI3", "4"])
    assert speaker.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert speaker.level == 4
    assert speaker.missed is False

    atv = proto_volume_ocr.parse_volume_ocr(["ATV", "10"])
    assert atv.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert atv.level == 10

    bare = proto_volume_ocr.parse_volume_ocr(["5"])
    assert bare.mode == proto_volume_ocr.AUDIO_SPEAKER
    assert bare.level == 5

    earc = proto_volume_ocr.parse_volume_ocr(["HDMI eARC", "+"])
    assert earc.mode == proto_volume_ocr.AUDIO_EARC
    assert earc.level is None
    assert earc.saw_earc is True
    assert earc.missed is False

    missed = proto_volume_ocr.parse_volume_ocr(["+"])
    assert missed.mode == proto_volume_ocr.AUDIO_EARC
    assert missed.missed is True

    empty = proto_volume_ocr.parse_volume_ocr([])
    assert empty.mode == proto_volume_ocr.AUDIO_EARC
    assert empty.missed is True
