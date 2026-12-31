"""Call a local OpenCV matcher and treat a mute-icon hit as muted.

After mute or unmute, the integration screenshots the TV and POSTs it like::

    curl -X POST "http://host:9004/match" \\
      -F "file=@screenshot.jpeg" \\
      -F "template_name=mute.jpeg" \\
      -F "threshold=0.8"

A hit means the mute OSD icon is on screen, so ``is_volume_muted`` is true.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen

DEFAULT_MATCH_TEMPLATE = "mute.jpeg"
DEFAULT_MATCH_THRESHOLD = 0.8
DEFAULT_MATCH_DELAY = 1.0
MAX_MATCH_DELAY = 30.0
MATCH_HTTP_TIMEOUT = 30.0
_BOUNDARY = "----HisenseE7nMuteMatch9c2e"
_MATCH_BOOL_KEYS = (
    "matched",
    "match",
    "found",
    "hit",
    "is_match",
    "is_matched",
    "muted",
    "result",
)
_SCORE_KEYS = (
    "score",
    "max_val",
    "maxVal",
    "confidence",
    "similarity",
    "value",
    "best_score",
)
_NEST_KEYS = ("data", "result", "results", "best", "match")


class MatchError(Exception):
    """OpenCV matcher HTTP or payload failure."""


@dataclass(frozen=True)
class MatchResult:
    """Whether the mute template was found, plus the raw score when present."""

    matched: bool
    score: float | None = None


def parse_match_delay(raw: Any, default: float) -> float:
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value < 0:
        return 0.0
    if value > MAX_MATCH_DELAY:
        return MAX_MATCH_DELAY
    return value


def parse_match_threshold(raw: Any, default: float = DEFAULT_MATCH_THRESHOLD) -> float:
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value < 0:
        return 0.0
    if value > 1:
        return 1.0
    return value


def normalize_match_template(raw: Any) -> str:
    if raw is None:
        return DEFAULT_MATCH_TEMPLATE
    text = str(raw).strip()
    return text or DEFAULT_MATCH_TEMPLATE


def normalize_match_url(raw: Any) -> str | None:
    """Return an OpenCV ``/match`` URL, or ``None`` when matching is disabled.

    Raises ``ValueError`` when the field is non-empty but not an http(s) URL.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("match_url_invalid")
    text = raw.strip()
    if not text:
        return None
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("match_url_invalid")
    path = parsed.path or "/"
    if path in {"", "/"}:
        parsed = parsed._replace(path="/match")
    return urlunparse(parsed)


def saved_match_options(draft: dict[str, Any]) -> dict[str, Any]:
    """Persist OpenCV match URL, template, threshold, and delay."""
    try:
        url = normalize_match_url(draft.get("match_url"))
    except ValueError:
        return {}
    if not url:
        return {}
    return {
        "match_url": url,
        "match_template": normalize_match_template(draft.get("match_template")),
        "match_threshold": parse_match_threshold(draft.get("match_threshold")),
        "match_delay": parse_match_delay(draft.get("match_delay"), DEFAULT_MATCH_DELAY),
    }


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        folded = value.strip().casefold()
        if folded in {"1", "true", "yes", "on", "matched", "found", "hit"}:
            return True
        if folded in {"0", "false", "no", "off", "unmatched", "not_found", "miss"}:
            return False
    return None


def _as_score(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    if score != score:  # NaN
        return None
    return score


def _lookup(payload: dict[str, Any], keys: tuple[str, ...]) -> Any:
    folded = {str(key).casefold(): value for key, value in payload.items()}
    for key in keys:
        if key.casefold() in folded:
            return folded[key.casefold()]
    return None


def match_result_from_payload(
    payload: Any, threshold: float = DEFAULT_MATCH_THRESHOLD
) -> MatchResult:
    """Read a mute-icon hit from common OpenCV /match JSON shapes."""
    if payload is None:
        raise MatchError("empty match payload")
    if isinstance(payload, bool):
        return MatchResult(matched=payload)
    as_bool = _as_bool(payload) if not isinstance(payload, (dict, list, tuple)) else None
    if as_bool is not None and not isinstance(payload, (int, float)):
        return MatchResult(matched=as_bool)
    score = _as_score(payload)
    if score is not None and not isinstance(payload, (dict, list, tuple, bool)):
        return MatchResult(matched=score >= threshold, score=score)
    if isinstance(payload, dict):
        flag = _as_bool(_lookup(payload, _MATCH_BOOL_KEYS))
        nested_score = None
        for key in _SCORE_KEYS:
            nested_score = _as_score(_lookup(payload, (key,)))
            if nested_score is not None:
                break
        if flag is not None:
            return MatchResult(matched=flag, score=nested_score)
        if nested_score is not None:
            return MatchResult(matched=nested_score >= threshold, score=nested_score)
        for key in _NEST_KEYS:
            nested = payload.get(key)
            if nested is None or nested is payload:
                continue
            try:
                return match_result_from_payload(nested, threshold)
            except MatchError:
                continue
        raise MatchError("match payload has no matched flag or score")
    if isinstance(payload, (list, tuple)):
        if not payload:
            return MatchResult(matched=False)
        last_error: MatchError | None = None
        best: MatchResult | None = None
        for item in payload:
            try:
                result = match_result_from_payload(item, threshold)
            except MatchError as err:
                last_error = err
                continue
            if result.matched:
                return result
            if best is None or (
                result.score is not None
                and (best.score is None or result.score > best.score)
            ):
                best = result
        if best is not None:
            return best
        if last_error is not None:
            raise last_error
        raise MatchError("match payload has no matched flag or score")
    raise MatchError("unrecognized match payload")


def _image_headers(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg", "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    return "application/octet-stream", "bin"


def _multipart_body(
    image: bytes,
    filename: str,
    content_type: str,
    *,
    template_name: str,
    threshold: float,
) -> bytes:
    chunks: list[bytes] = [
        (
            f"--{_BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n"
            f"\r\n"
        ).encode("utf-8"),
        image,
        b"\r\n",
        (
            f"--{_BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="template_name"\r\n'
            f"\r\n"
            f"{template_name}\r\n"
        ).encode("utf-8"),
        (
            f"--{_BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="threshold"\r\n'
            f"\r\n"
            f"{threshold}\r\n"
        ).encode("utf-8"),
        f"--{_BOUNDARY}--\r\n".encode("utf-8"),
    ]
    return b"".join(chunks)


def _post_match(url: str, body: bytes, content_type: str, timeout: float) -> bytes:
    request = Request(url, data=body, method="POST")
    request.add_header("Content-Type", content_type)
    request.add_header("Accept", "application/json")
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 — user-configured LAN matcher
            return response.read()
    except HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:400]
        raise MatchError(f"OpenCV match HTTP {err.code}: {detail}") from err
    except URLError as err:
        raise MatchError(f"OpenCV match unreachable: {err.reason}") from err
    except TimeoutError as err:
        raise MatchError("OpenCV match timed out") from err


def match_image(
    api_url: str,
    image: bytes,
    *,
    template_name: str = DEFAULT_MATCH_TEMPLATE,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
    timeout: float = MATCH_HTTP_TIMEOUT,
) -> MatchResult:
    """POST the screenshot as the user's curl ``/match`` example."""
    url = normalize_match_url(api_url)
    if not url:
        raise MatchError("match URL is empty")
    if not image:
        raise MatchError("empty screenshot")
    image_type, ext = _image_headers(image)
    filename = f"screenshot.{ext}"
    body = _multipart_body(
        image,
        filename,
        image_type,
        template_name=normalize_match_template(template_name),
        threshold=parse_match_threshold(threshold),
    )
    raw = _post_match(
        url, body, f"multipart/form-data; boundary={_BOUNDARY}", timeout
    )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        text = raw.decode("utf-8", "replace").strip()
        flag = _as_bool(text)
        if flag is not None:
            return MatchResult(matched=flag)
        score = _as_score(text)
        if score is not None:
            cut = parse_match_threshold(threshold)
            return MatchResult(matched=score >= cut, score=score)
        raise MatchError("OpenCV match returned non-JSON") from err
    return match_result_from_payload(payload, parse_match_threshold(threshold))
