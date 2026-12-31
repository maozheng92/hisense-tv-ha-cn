"""Crop the TV volume OSD and classify RapidOCR text.

The volume pill sits in the top-center of a 1920×1080 frame. Built-in
speakers show a number (sometimes after HDMI3 / ATV / AV). HDMI eARC
shows ``HDMI eARC`` and a ``+`` or ``-`` with no level.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

from PIL import Image

AUDIO_SPEAKER = "内置音箱"
AUDIO_EARC = "HDMI eARC"
AUDIO_OUTPUTS = (AUDIO_SPEAKER, AUDIO_EARC)

# Measured on IMG_4950–IMG_4954 (1920×1080): the pill, including the
# source tag and the level, stays inside this band.
_BOX = (540 / 1920, 70 / 1080, 1380 / 1920, 190 / 1080)

_EARC_RE = re.compile(r"hdmi\s*e?\s*arc|e\s*arc", re.IGNORECASE)
_SOURCE_NUM_RE = re.compile(r"hdmi\s*\d+", re.IGNORECASE)
_LEVEL_RE = re.compile(r"(?<!\d)(\d{1,3})(?!\d)")

VOLUME_OCR_DELAY = 1.0
# Short coalesce window so rapid slider drags merge into the latest target.
SPEAKER_TARGET_COALESCE_DELAY = 0.12
# Speaker-mode moves smaller than this send a fixed burst, then calibrate.
SPEAKER_SMALL_DELTA = 3
SPEAKER_SMALL_BURST = 3


@dataclass(frozen=True)
class VolumeOcr:
    """One cropped volume OSD."""

    mode: str
    level: int | None
    saw_earc: bool
    saw_level: bool
    texts: tuple[str, ...]

    @property
    def missed(self) -> bool:
        """True when the crop has neither HDMI eARC nor a level."""
        return not self.saw_earc and not self.saw_level


def crop_volume_osd(image: bytes) -> bytes:
    """Return a JPEG of the top-center volume pill."""
    if not image:
        raise ValueError("empty screenshot")
    with Image.open(io.BytesIO(image)) as frame:
        rgb = frame.convert("RGB")
        width, height = rgb.size
        left = max(0, int(width * _BOX[0]))
        top = max(0, int(height * _BOX[1]))
        right = min(width, int(width * _BOX[2]))
        bottom = min(height, int(height * _BOX[3]))
        if right <= left or bottom <= top:
            raise ValueError("volume OSD crop is empty")
        cropped = rgb.crop((left, top, right, bottom))
        out = io.BytesIO()
        cropped.save(out, format="JPEG", quality=90)
        return out.getvalue()


def parse_volume_ocr(texts: list[str]) -> VolumeOcr:
    """Classify cropped OCR lines.

    HDMI eARC, or neither eARC nor a level, is HDMI eARC mode.
    A level with no eARC label is built-in speaker mode.
    """
    cleaned = tuple(text.strip() for text in texts if text and text.strip())
    blob = " ".join(cleaned)
    saw_earc = bool(_EARC_RE.search(blob))
    level = None if saw_earc else _speaker_level(cleaned)
    saw_level = level is not None
    if saw_earc or not saw_level:
        mode = AUDIO_EARC
    else:
        mode = AUDIO_SPEAKER
    return VolumeOcr(
        mode=mode,
        level=level if mode == AUDIO_SPEAKER else None,
        saw_earc=saw_earc,
        saw_level=saw_level,
        texts=cleaned,
    )


def speaker_adjust_kind(delta: int) -> str:
    """How a built-in speaker volume move should be sent.

    ``burst``: the change is under 3, so send 3 keys and then calibrate.
    ``exact``: the change is exactly 3, so send those 3 keys and calibrate.
    ``probe``: the change is over 3, so send one key, read the level, then
    send the rest and calibrate.
    ``none``: already at the target.
    """
    steps = abs(int(delta))
    if steps == 0:
        return "none"
    if steps < SPEAKER_SMALL_DELTA:
        return "burst"
    if steps == SPEAKER_SMALL_DELTA:
        return "exact"
    return "probe"


def _speaker_level(texts: tuple[str, ...]) -> int | None:
    """Last 0–100 value that is not the HDMI port number."""
    found: int | None = None
    for text in texts:
        stripped = _SOURCE_NUM_RE.sub(" ", text)
        for match in _LEVEL_RE.finditer(stripped):
            value = int(match.group(1))
            if 0 <= value <= 100:
                found = value
    return found
