"""Call a local RapidOCR API and match OSD text to configured source names.

VIDAA MQTT may report a sourcename that does not match the user's custom
HDMI labels. After MQTT connects or ``select_source``, the integration
screenshots the OSD and POSTs it like::

    curl -X POST "http://host:9003/ocr" -F "file=@screenshot.jpeg"

A 422 listing another field (``image_file``, ``image_data``) retries once.
Matched names become ``media_player.source``.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

DEFAULT_OCR_DELAY = 2.0
DEFAULT_OCR_POWER_ON_DELAY = 5.0
MAX_OCR_DELAY = 30.0
OCR_HTTP_TIMEOUT = 30.0
_BOUNDARY = "----HisenseE7nRapidOcr7a3f"
# curl -X POST .../ocr -F "file=@a.jpeg"
OCR_FILE_FIELDS = ("file",)
_HDMI_RE = re.compile(r"hdmi\s*(\d+)", re.IGNORECASE)
_SKIP_PAYLOAD_KEYS = frozenset(
    {
        "filename",
        "file",
        "content_type",
        "contenttype",
        "media_type",
        "mediatype",
        "mimetype",
        "mime",
        "url",
        "path",
        "name",
        "message",
        "detail",
        "error",
        "code",
        "status",
        "success",
        "elapsed",
        "cost_ms",
    }
)
_NOISE_VALUES = frozenset(
    {
        "image",
        "ocr",
        "file",
        "jpeg",
        "jpg",
        "png",
        "gif",
        "webp",
        "success",
        "ok",
        "true",
        "false",
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/gif",
        "image/webp",
    }
)


class OcrError(Exception):
    """RapidOCR HTTP or payload failure."""


def parse_ocr_delay(raw: Any, default: float) -> float:
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value < 0:
        return 0.0
    if value > MAX_OCR_DELAY:
        return MAX_OCR_DELAY
    return value


def normalize_ocr_url(raw: Any) -> str | None:
    """Return a RapidOCR ``/ocr`` URL, or ``None`` when OCR is disabled.

    Raises ``ValueError`` when the field is non-empty but not an http(s) URL.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("ocr_url_invalid")
    text = raw.strip()
    if not text:
        return None
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("ocr_url_invalid")
    path = parsed.path or "/"
    if path in {"", "/"}:
        parsed = parsed._replace(path="/ocr")
    return urlunparse(parsed)


def fold_label(text: str) -> str:
    """Lowercase alphanumerics so ``HDMI 1`` matches ``hdmi1``."""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def is_ocr_noise(text: str) -> bool:
    """Drop upload metadata that FastAPI OCR wrappers put in JSON."""
    stripped = text.strip()
    if not stripped:
        return True
    folded = stripped.casefold()
    if folded in _NOISE_VALUES:
        return True
    if folded.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bin")):
        return True
    return False


def clean_ocr_texts(texts: list[str]) -> list[str]:
    """Dedupe OSD lines and drop filename / content-type leftovers."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        text = raw.strip()
        if is_ocr_noise(text) or text in seen:
            continue
        parts = [part.strip() for part in text.splitlines() if part.strip()]
        if len(parts) > 1 and parts and all(part in seen for part in parts):
            continue
        seen.add(text)
        for part in parts:
            if not is_ocr_noise(part):
                seen.add(part)
        out.append(text)
    return out


def hdmi_tokens(text: str) -> set[str]:
    """``HDMI3暂无发现信号源`` → ``hdmi3``."""
    return {f"hdmi{match.group(1)}" for match in _HDMI_RE.finditer(text)}


def texts_from_payload(payload: Any) -> list[str]:
    """Extract recognition strings from RapidOCRAPI JSON (and common forks)."""
    if payload is None:
        return []
    if isinstance(payload, str):
        text = payload.strip()
        return [text] if text else []
    if isinstance(payload, dict):
        if "rec_txt" in payload:
            text = str(payload.get("rec_txt") or "").strip()
            return [text] if text else []
        numbered: list[tuple[int, str]] = []
        leftover: list[str] = []
        for key, value in payload.items():
            if str(key).casefold() in _SKIP_PAYLOAD_KEYS:
                continue
            chunk = texts_from_payload(value)
            if not chunk:
                continue
            try:
                numbered.append((int(key), chunk[0]))
                leftover.extend(chunk[1:])
            except (TypeError, ValueError):
                leftover.extend(chunk)
        if numbered:
            numbered.sort()
            return [text for _, text in numbered] + leftover
        for key in ("data", "result", "results", "texts", "text"):
            if key in payload:
                return texts_from_payload(payload[key])
        return leftover
    if isinstance(payload, (list, tuple)):
        out: list[str] = []
        for item in payload:
            if isinstance(item, str):
                text = item.strip()
                if text:
                    out.append(text)
            elif isinstance(item, (list, tuple)) and item:
                if isinstance(item[0], str):
                    text = item[0].strip()
                    if text:
                        out.append(text)
                elif len(item) >= 2 and isinstance(item[1], str):
                    text = item[1].strip()
                    if text:
                        out.append(text)
                else:
                    out.extend(texts_from_payload(item))
            else:
                out.extend(texts_from_payload(item))
        return out
    return []


def _label_rank(
    label: str,
    folded_lines: list[str],
    hdmi_hits: set[str],
    *,
    allow_substring: bool,
) -> tuple[int, int] | None:
    key = fold_label(label)
    if not key:
        return None
    if key in folded_lines:
        return (4, len(key))
    if key in hdmi_hits:
        return (3, len(key))
    if any(
        line.startswith(key) and (len(line) == len(key) or not line[len(key)].isdigit())
        for line in folded_lines
    ):
        return (2, len(key))
    if allow_substring and len(key) >= 2 and any(key in line for line in folded_lines):
        return (1, len(key))
    return None


def match_source_labels(
    entries: list[tuple[str, list[str], bool]], texts: list[str]
) -> str | None:
    """Map OSD text onto a source name using per-source labels.

    Each entry is ``(source_name, labels, allow_substring)``. Custom OCR
    keywords set ``allow_substring``; empty keywords keep the source name
    and the built-in HDMI / exact-line rules. Longer labels win so
    ``HDMI 1`` does not steal a hit meant for ``HDMI 11``.
    """
    cleaned = clean_ocr_texts(texts)
    folded_lines = [fold_label(text) for text in cleaned if fold_label(text)]
    hdmi_hits: set[str] = set()
    for text in cleaned:
        hdmi_hits |= hdmi_tokens(text)
    best: tuple[int, int, str] | None = None
    for name, labels, allow_substring in entries:
        for label in labels:
            rank = _label_rank(
                label, folded_lines, hdmi_hits, allow_substring=allow_substring
            )
            if rank is None:
                continue
            scored = (rank[0], rank[1], name)
            if best is None or scored[:2] > best[:2]:
                best = scored
    return None if best is None else best[2]


def match_source(names: list[str], texts: list[str]) -> str | None:
    """Map OSD text onto a configured source name (HomeKit needs that exact string).

    ``HDMI3暂无发现信号源`` matches ``HDMI 3``. Longer names win so ``HDMI 1``
    does not steal a hit meant for ``HDMI 11``.
    """
    return match_source_labels([(name, [name], False) for name in names], texts)


def missing_body_fields(detail: str) -> list[str]:
    """Parse FastAPI 422 JSON for required multipart / form field names."""
    try:
        payload: Any = json.loads(detail)
    except json.JSONDecodeError:
        return []
    items = payload.get("detail", payload) if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    names: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "missing" not in str(item.get("type") or ""):
            continue
        loc = item.get("loc")
        if not isinstance(loc, list) or not loc:
            continue
        name = loc[-1]
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return names


def _image_headers(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg", "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    return "application/octet-stream", "bin"


def saved_ocr_options(draft: dict[str, Any]) -> dict[str, Any]:
    """Persist RapidOCR URL and delays; omit the section when OCR is off."""
    try:
        url = normalize_ocr_url(draft.get("ocr_url"))
    except ValueError:
        return {}
    if not url:
        return {}
    return {
        "ocr_url": url,
        "ocr_delay": parse_ocr_delay(draft.get("ocr_delay"), DEFAULT_OCR_DELAY),
        "ocr_power_on_delay": parse_ocr_delay(
            draft.get("ocr_power_on_delay"), DEFAULT_OCR_POWER_ON_DELAY
        ),
    }


def _multipart_body(
    image: bytes, filename: str, content_type: str, field_names: tuple[str, ...]
) -> bytes:
    chunks: list[bytes] = []
    for name in field_names:
        chunks.append(
            (
                f"--{_BOUNDARY}\r\n"
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n"
                f"\r\n"
            ).encode("utf-8")
        )
        chunks.append(image)
        chunks.append(b"\r\n")
    chunks.append(f"--{_BOUNDARY}--\r\n".encode("utf-8"))
    return b"".join(chunks)


def _post_ocr(url: str, body: bytes, content_type: str, timeout: float) -> bytes:
    request = Request(url, data=body, method="POST")
    request.add_header("Content-Type", content_type)
    request.add_header("Accept", "application/json")
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 — user-configured LAN OCR
            return response.read()
    except HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:400]
        raise OcrError(f"RapidOCR HTTP {err.code}: {detail}") from err
    except URLError as err:
        raise OcrError(f"RapidOCR unreachable: {err.reason}") from err
    except TimeoutError as err:
        raise OcrError("RapidOCR timed out") from err


def _parse_ocr_json(raw: bytes) -> list[str]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise OcrError("RapidOCR returned non-JSON") from err
    return texts_from_payload(payload)


def recognize_image(api_url: str, image: bytes, *, timeout: float = OCR_HTTP_TIMEOUT) -> list[str]:
    """POST the screenshot as ``curl -F file=@image`` and return strings."""
    url = normalize_ocr_url(api_url)
    if not url:
        return []
    if not image:
        raise OcrError("empty screenshot")
    image_type, ext = _image_headers(image)
    filename = f"screenshot.{ext}"
    field_names: tuple[str, ...] = OCR_FILE_FIELDS
    tried: set[tuple[str, ...]] = set()
    last_error: OcrError | None = None
    for _ in range(3):
        if field_names in tried:
            break
        tried.add(field_names)
        if field_names == ("image_data",):
            body = urlencode(
                {"image_data": base64.b64encode(image).decode("ascii")}
            ).encode("ascii")
            content_type = "application/x-www-form-urlencoded"
        else:
            body = _multipart_body(image, filename, image_type, field_names)
            content_type = f"multipart/form-data; boundary={_BOUNDARY}"
        try:
            return clean_ocr_texts(
                _parse_ocr_json(_post_ocr(url, body, content_type, timeout))
            )
        except OcrError as err:
            last_error = err
            text = str(err)
            marker = "RapidOCR HTTP 422: "
            if marker not in text:
                raise
            missing = [
                name
                for name in missing_body_fields(text.split(marker, 1)[1])
                if name not in field_names
            ]
            if not missing:
                raise
            field_names = tuple(missing)
    if last_error is not None:
        raise last_error
    return []
