"""Authorized chat image validation, caching, selection, and delivery helpers.

This module uses the Python 3.11+ standard library only so it can be bundled
inside ``byoh-agent.pyz`` with zero third-party dependencies.

Strict invariants:
- Only chat message attachments bound to visible, non-hidden room events may be
  fetched or delivered. Avatars and desktop backgrounds never enter this path.
- Downloads always use the bridge's own authorized ``Server`` lease; tokens and
  private cache paths are never exposed to external tools or models.
- Delivery failures are explicit and never silently substituted with guesses or
  filename placeholders.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import stat
import time
from pathlib import Path

from . import client

MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_ATTACHMENTS_PER_MESSAGE = 6
MAX_INLINE_IMAGES = 6
MAX_INLINE_RAW_BYTES = 16 * 1024 * 1024
AUTO_IMAGE_WINDOW = 12
MAX_RECALL_PER_CALL = 4
MAX_RECALL_ROUNDS = 2
MAX_CACHE_FILES = 256
MAX_CACHE_BYTES = 128 * 1024 * 1024

ATTACHMENT_ID_RE = re.compile(r"^[0-9a-f]{24}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_KEY_RE = re.compile(r"^[0-9a-f]{64}$")

ALLOWED_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
MIME_ALIASES = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
}
NON_RETRYABLE_CODES = frozenset(
    {
        "model_no_vision",
        "path_no_vision",
        "unsupported_format",
        "forbidden",
        "not_found",
        "too_large",
        "corrupt",
        "invalid_id",
    }
)


class MediaError(client.BridgeError):
    """Structured multimodal media delivery failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "download_failed",
        retryable: bool | None = None,
        failed: list[dict] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.stage = "media"
        self.retryable = (
            code not in NON_RETRYABLE_CODES if retryable is None else bool(retryable)
        )
        self.failed = list(failed) if failed else []


def valid_attachment_id(value) -> bool:
    return isinstance(value, str) and bool(ATTACHMENT_ID_RE.fullmatch(value))


def normalize_mime(value) -> str | None:
    if not isinstance(value, str):
        return None
    mime = value.split(";", 1)[0].strip().lower()
    mime = MIME_ALIASES.get(mime, mime)
    return mime if mime in ALLOWED_MIMES else None


def extension_for_mime(mime: str) -> str:
    return ALLOWED_MIMES.get(normalize_mime(mime) or "", ".bin")


def sniff_image_mime(raw: bytes) -> str | None:
    """Detect supported raster image MIME from magic bytes only."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return None
    data = bytes(raw[:16])
    if len(raw) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(raw) >= 4 and data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 14 and data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_image_bytes(
    raw: bytes,
    *,
    expected_mime: str | None = None,
    content_type: str | None = None,
    expected_sha256: str | None = None,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
) -> tuple[str, str]:
    """Verify raw bytes match a supported raster image, size cap, and digest."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise MediaError("图片内容为空或损坏", code="corrupt", retryable=False)
    if len(raw) > max_bytes:
        raise MediaError(
            f"图片体积超过上限（>{max_bytes // (1024 * 1024)} MiB）",
            code="too_large",
            retryable=False,
        )
    if content_type is not None:
        raw_ct = content_type.split(";", 1)[0].strip().lower()
        if raw_ct and raw_ct != "application/octet-stream":
            if normalize_mime(raw_ct) is None:
                raise MediaError(
                    f"服务端返回了不支持的图片类型（{raw_ct}）",
                    code="unsupported_format",
                    retryable=False,
                )
    actual_mime = sniff_image_mime(raw)
    if actual_mime is None:
        raise MediaError(
            "图片格式不受支持（仅支持 PNG/JPEG/WebP/GIF）",
            code="unsupported_format",
            retryable=False,
        )
    if expected_mime is not None:
        norm_expected = normalize_mime(expected_mime)
        if norm_expected is None or norm_expected != actual_mime:
            raise MediaError(
                f"图片格式与声明不符（声明 {expected_mime}，实际 {actual_mime}）",
                code="unsupported_format",
                retryable=False,
            )
    if content_type is not None:
        raw_ct = content_type.split(";", 1)[0].strip().lower()
        norm_ct = normalize_mime(raw_ct)
        if norm_ct is not None and norm_ct != actual_mime:
            raise MediaError(
                f"图片内容类型与文件头不符（{raw_ct} vs {actual_mime}）",
                code="unsupported_format",
                retryable=False,
            )
    digest = hashlib.sha256(raw).hexdigest()
    if isinstance(expected_sha256, str) and SHA256_RE.fullmatch(expected_sha256.lower()):
        if digest != expected_sha256.lower():
            raise MediaError("图片 SHA-256 校验不一致", code="corrupt", retryable=False)
    return actual_mime, digest


def canonical_base64(raw: bytes) -> str:
    """RFC 4648 canonical base64 without whitespace or line breaks."""
    return base64.b64encode(raw).decode("ascii")


def _clean_name(value) -> str:
    if not isinstance(value, str):
        return ""
    # Strip control characters and path separators to keep metadata inert.
    cleaned = "".join(
        ch for ch in value if ch.isprintable() and ch not in "/\\:\r\n\t"
    ).strip()
    return cleaned[:120]


def sanitize_attachment_meta(att, *, ord_fallback: int = 0) -> dict | None:
    """Project safe non-secret attachment metadata (never URLs, avatars, or backgrounds)."""
    if not isinstance(att, dict):
        return None
    att_id = att.get("id")
    if not valid_attachment_id(att_id):
        return None
    kind = att.get("kind", "image")
    if kind != "image":
        return None
    ord_val = att.get("ord", ord_fallback)
    if type(ord_val) is not int or ord_val < 0:
        ord_val = ord_fallback
    item: dict = {"id": att_id, "ord": ord_val, "kind": "image"}
    mime = att.get("mime")
    if isinstance(mime, str) and mime.strip():
        item["mime"] = MIME_ALIASES.get(mime.strip().lower(), mime.strip().lower())
    for dim in ("width", "height", "size"):
        val = att.get(dim)
        if type(val) is int and val >= 0:
            item[dim] = val
    sha = att.get("sha256")
    if isinstance(sha, str) and SHA256_RE.fullmatch(sha.lower()):
        item["sha256"] = sha.lower()
    name = _clean_name(att.get("name"))
    if name:
        item["name"] = name
    return item


def sanitize_event_attachments(
    event,
    *,
    delivery_by_key: dict[tuple[str, str], dict] | None = None,
    include_paths: bool = False,
) -> list[dict]:
    """Return ordered safe attachment metadata for an event."""
    if not isinstance(event, dict) or event.get("hidden"):
        return []
    raw_list = event.get("attachments")
    if not isinstance(raw_list, list) or not raw_list:
        return []
    cleaned = []
    seen = set()
    for idx, raw in enumerate(raw_list):
        item = sanitize_attachment_meta(raw, ord_fallback=idx)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        cleaned.append((item["ord"], idx, item))
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))
    ev_id = str(event.get("id")) if event.get("id") is not None else ""
    result = []
    for _, _, item in cleaned:
        if delivery_by_key and ev_id:
            info = delivery_by_key.get((ev_id, item["id"]))
            if isinstance(info, dict):
                for field in ("slot", "status", "inlined", "error", "code"):
                    if field in info and info[field] is not None:
                        item[field] = info[field]
                if include_paths:
                    for field in ("localPath", "relPath"):
                        if field in info and info[field]:
                            item[field] = info[field]
        result.append(item)
    return result


def event_attachment_ids(event) -> tuple[str, ...]:
    if not isinstance(event, dict) or event.get("hidden"):
        return ()
    raw_list = event.get("attachments")
    if not isinstance(raw_list, list) or not raw_list:
        return ()
    items = []
    for idx, raw in enumerate(raw_list):
        if isinstance(raw, dict) and valid_attachment_id(raw.get("id")):
            ord_val = raw.get("ord", idx)
            if type(ord_val) is not int or ord_val < 0:
                ord_val = idx
            items.append((ord_val, idx, raw["id"]))
    items.sort(key=lambda t: (t[0], t[1]))
    return tuple(dict.fromkeys(t[2] for t in items))


def event_has_attachments(event) -> bool:
    return bool(event_attachment_ids(event))


def _event_sender(event) -> str:
    if not isinstance(event, dict):
        return "未知发送者"
    for field in ("identity", "name", "seat"):
        val = event.get(field)
        if isinstance(val, str) and val.strip():
            return val.strip()[:80]
    return "未知发送者"


def _event_text(event, fallback_text: str | None = None) -> str:
    raw = event.get("text") if isinstance(event, dict) else None
    if not isinstance(raw, str):
        raw = fallback_text if isinstance(fallback_text, str) else ""
    cleaned = raw.strip()
    if len(cleaned) > 240:
        cleaned = cleaned[:239] + "…"
    return cleaned


def _cache_dir(memory_root: Path) -> Path:
    root = Path(os.path.abspath(Path(memory_root))) / "media-cache"
    client.check_path(root)
    return root


def _cache_prefix(room_id: str, att_id: str) -> str:
    room_tag = hashlib.sha256(str(room_id).encode("utf-8")).hexdigest()[:12]
    return f"{room_tag}_{att_id}"


def _read_regular_bytes(path: Path, *, limit: int = MAX_ATTACHMENT_BYTES) -> bytes | None:
    try:
        client.check_path(path, file=True)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > limit
                or getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return None
            data = fh.read(limit + 1)
            return data if 0 < len(data) <= limit else None
    except (FileNotFoundError, OSError, client.BridgeError):
        return None


def _try_cache_read(
    memory_root: Path | None, room_id: str, att: dict
) -> tuple[bytes, str, str, Path] | None:
    if memory_root is None:
        return None
    cache = _cache_dir(memory_root)
    prefix = _cache_prefix(room_id, att["id"])
    meta_path = cache / (prefix + ".json")
    bin_path = cache / (prefix + ".bin")
    meta = client.load_json(meta_path, limit=16 * 1024)
    if (
        not isinstance(meta, dict)
        or meta.get("id") != att["id"]
        or meta.get("room") != room_id
    ):
        return None
    raw = _read_regular_bytes(bin_path, limit=MAX_ATTACHMENT_BYTES)
    if raw is None:
        return None
    try:
        actual_mime, digest = validate_image_bytes(
            raw,
            expected_mime=att.get("mime"),
            expected_sha256=att.get("sha256") or meta.get("sha256"),
        )
    except MediaError:
        return None
    return raw, actual_mime, digest, bin_path


def _write_cache(
    memory_root: Path | None,
    room_id: str,
    att_id: str,
    raw: bytes,
    mime: str,
    sha256: str,
) -> Path | None:
    if memory_root is None:
        return None
    cache = _cache_dir(memory_root)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = _cache_prefix(room_id, att_id)
    bin_path = cache / (prefix + ".bin")
    meta_path = cache / (prefix + ".json")
    with client.atomic_file(bin_path, binary=True) as fh:
        fh.write(raw)
    client.atomic_json(
        meta_path,
        {
            "id": att_id,
            "room": room_id,
            "mime": mime,
            "sha256": sha256,
            "size": len(raw),
        },
    )
    _enforce_cache_limits(cache)
    return bin_path


def _enforce_cache_limits(cache: Path) -> None:
    if not cache.is_dir():
        return
    entries = []
    total_bytes = 0
    for item in cache.iterdir():
        if not item.name.endswith(".bin"):
            continue
        try:
            info = item.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        entries.append((info.st_mtime_ns, info.st_size, item))
        total_bytes += info.st_size
    if len(entries) <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
        return
    entries.sort(key=lambda row: row[0])
    for _, size, bin_path in entries:
        if len(entries) <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
            break
        with contextlib.suppress(client.BridgeError, OSError):
            client.remove_file(bin_path)
        with contextlib.suppress(client.BridgeError, OSError):
            client.remove_file(bin_path.with_suffix(".json"))
        total_bytes -= size
        entries = entries[1:]


def prune_cache(memory_root: Path | None, visible_events: list[dict] | None) -> None:
    """Remove cached attachments that are no longer on any visible event."""
    if memory_root is None:
        return
    cache = _cache_dir(memory_root)
    try:
        if not cache.is_dir():
            return
        items = list(cache.iterdir())
    except (client.BridgeError, OSError):
        return
    keep_ids: set[str] = set()
    if isinstance(visible_events, list):
        for ev in visible_events:
            keep_ids.update(event_attachment_ids(ev))
    for item in items:
        if not item.name.endswith((".bin", ".json")):
            continue
        stem = item.stem
        _, _, att_id = stem.partition("_")
        if not valid_attachment_id(att_id) or att_id not in keep_ids:
            try:
                client.remove_file(item)
            except (client.BridgeError, OSError):
                continue


def fetch_attachment(
    server,
    memory_root: Path | None,
    room_id: str,
    att: dict,
    *,
    lease: str | None = None,
    retry_transient: bool = True,
    write_cache: bool = True,
) -> dict:
    """Fetch and verify one authorized chat attachment using the bridge's lease."""
    clean = sanitize_attachment_meta(att)
    if clean is None or not isinstance(room_id, str) or not room_id:
        raise MediaError("图片标识无效", code="invalid_id", retryable=False)
    att_id = clean["id"]
    declared_mime = clean.get("mime")
    if declared_mime is not None and normalize_mime(declared_mime) is None:
        raise MediaError(
            f"不支持的图片格式（{declared_mime}）",
            code="unsupported_format",
            retryable=False,
        )
    declared_size = clean.get("size")
    if type(declared_size) is int and declared_size > MAX_ATTACHMENT_BYTES:
        raise MediaError(
            f"图片超过 {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB 大小限制",
            code="too_large",
            retryable=False,
        )

    cached = _try_cache_read(memory_root, room_id, clean)
    if cached is not None:
        raw, actual_mime, digest, bin_path = cached
        return {
            **clean,
            "mime": actual_mime,
            "sha256": digest,
            "size": len(raw),
            "bytes": raw,
            "cachePath": str(bin_path),
            "cached": True,
        }

    download = getattr(server, "download_attachment", None)
    if not callable(download):
        raise MediaError(
            "当前桥接连接不支持下载聊天图片",
            code="download_failed",
            retryable=False,
        )

    attempts = 2 if retry_transient else 1
    last_error: MediaError | None = None
    raw = None
    content_type = None
    for attempt in range(attempts):
        try:
            raw, content_type = download(room_id, att_id, lease=lease)
            break
        except client.HTTPFailure as exc:
            if exc.status == 403:
                raise MediaError(
                    "无权访问该图片（HTTP 403）", code="forbidden", retryable=False
                ) from None
            if exc.status == 404:
                raise MediaError(
                    "图片不存在或已被隐藏（HTTP 404）", code="not_found", retryable=False
                ) from None
            if exc.status in (400, 415):
                raise MediaError(
                    f"图片格式不受支持（HTTP {exc.status}）",
                    code="unsupported_format",
                    retryable=False,
                ) from None
            if exc.status == 413:
                raise MediaError(
                    "图片体积超过限制（HTTP 413）", code="too_large", retryable=False
                ) from None
            last_error = MediaError(
                f"下载图片失败（HTTP {exc.status}），可重试",
                code="download_failed",
                retryable=True,
            )
        except TimeoutError:
            last_error = MediaError("下载图片超时，可重试", code="timeout", retryable=True)
        except (client.TransportError, OSError) as exc:
            is_timeout = "timeout" in str(exc).lower()
            last_error = MediaError(
                "下载图片超时，可重试" if is_timeout else "下载图片失败，可重试",
                code="timeout" if is_timeout else "download_failed",
                retryable=True,
            )
        except client.BridgeError as exc:
            msg = str(exc)
            if "too large" in msg.lower():
                raise MediaError(
                    "图片体积超过限制", code="too_large", retryable=False
                ) from None
            last_error = MediaError(
                f"下载图片失败：{msg}", code="download_failed", retryable=True
            )
        if attempt + 1 < attempts:
            time.sleep(0.25)
    if raw is None:
        raise last_error or MediaError(
            "下载图片失败，可重试", code="download_failed", retryable=True
        )

    actual_mime, digest = validate_image_bytes(
        raw,
        expected_mime=declared_mime,
        content_type=content_type,
        expected_sha256=clean.get("sha256"),
    )
    bin_path = (
        _write_cache(memory_root, room_id, att_id, raw, actual_mime, digest)
        if write_cache
        else None
    )
    return {
        **clean,
        "mime": actual_mime,
        "sha256": digest,
        "size": len(raw),
        "bytes": raw,
        **({"cachePath": str(bin_path)} if bin_path is not None else {}),
        "cached": False,
        **({"cachePending": True} if not write_cache else {}),
    }


def persist_cache_entry(
    memory_root: Path | None, room_id: str | None, item: dict
) -> Path | None:
    """Write a previously validated in-memory image into ``media-cache`` under lock."""
    if (
        memory_root is None
        or not isinstance(room_id, str)
        or not room_id
        or not isinstance(item, dict)
    ):
        return None
    att_id = item.get("id")
    raw = item.get("bytes")
    mime = normalize_mime(item.get("mime"))
    digest = item.get("sha256")
    if (
        not valid_attachment_id(att_id)
        or not isinstance(raw, (bytes, bytearray))
        or mime is None
        or not isinstance(digest, str)
        or not SHA256_RE.fullmatch(digest)
    ):
        return None
    return _write_cache(memory_root, room_id, att_id, bytes(raw), mime, digest)


def _scope_for_turn(job: dict, snapshot: dict):
    from . import turn_context, wake_transports

    channel, audience = turn_context._scope(job, snapshot)
    return channel, audience, wake_transports._safe_event


def can_recall_event(event: dict, channel: str, audience: set | None) -> bool:
    from . import wake_transports

    return wake_transports._safe_event(event, channel, audience) and (
        audience is None or event.get("channel") == channel
    )


def _visible_events_for_turn(
    job: dict,
    snapshot: dict,
    *,
    full_events: list[dict] | None = None,
) -> tuple[str, set | None, dict, list[dict]]:
    channel, audience, safe_event = _scope_for_turn(job, snapshot)
    source_events = full_events if isinstance(full_events, list) else snapshot.get("events", [])
    if not isinstance(source_events, list):
        source_events = []

    by_id: dict[str, dict] = {}
    visible: list[dict] = []
    for ev in source_events:
        if not isinstance(ev, dict) or ev.get("id") is None:
            continue
        by_id[str(ev["id"])] = ev
        if not safe_event(ev, channel, audience):
            continue
        if audience is not None and ev.get("channel") != channel:
            # Keep DM auto-context strictly scoped to this DM thread.
            continue
        if audience is None and ev.get("channel") not in ("ic", "system", channel):
            continue
        visible.append(ev)

    raw_trigger = job.get("event") if isinstance(job.get("event"), dict) else {}
    trigger = dict(raw_trigger)
    trigger.setdefault("channel", channel)
    trig_id = trigger.get("id")
    if trig_id is not None and str(trig_id) in by_id:
        refreshed = by_id[str(trig_id)]
        # A refreshed snapshot event supersedes job.event (e.g. hidden or edited).
        if refreshed.get("hidden") or not safe_event(refreshed, channel, audience):
            trigger = dict(refreshed, hidden=True, attachments=[])
        else:
            trigger = dict(refreshed)
    elif not safe_event(trigger, channel, audience):
        trigger = dict(trigger, hidden=True, attachments=[])

    return channel, audience, trigger, visible


def select_turn_attachments(
    job: dict,
    snapshot: dict,
    *,
    full_events: list[dict] | None = None,
    max_inline: int = MAX_INLINE_IMAGES,
    window: int = AUTO_IMAGE_WINDOW,
) -> dict:
    """Choose Tier 1 (trigger) and Tier 2 (recent context) attachments in chronological order."""
    channel, audience, trigger, visible = _visible_events_for_turn(
        job, snapshot, full_events=full_events
    )
    me = snapshot.get("me") if isinstance(snapshot.get("me"), dict) else {}
    my_seat = job.get("seat") or me.get("id")
    trig_id = trigger.get("id")
    trig_id_str = str(trig_id) if trig_id is not None else None

    # Build chronological index map across visible events; trigger goes at its position or end.
    event_order: dict[str, int] = {}
    for idx, ev in enumerate(visible):
        event_order[str(ev["id"])] = idx
    if trig_id_str is not None and trig_id_str not in event_order:
        event_order[trig_id_str] = len(visible)

    selected: list[dict] = []
    selected_keys: set[tuple[str, str]] = set()
    omitted: list[dict] = []

    # Tier 1: all images on the trigger message itself (up to max_inline).
    trigger_atts = sanitize_event_attachments(trigger)
    for att in trigger_atts:
        entry = {
            **att,
            "eventId": trig_id,
            "channel": trigger.get("channel", channel),
            "sender": _event_sender(trigger),
            "text": _event_text(trigger, job.get("text")),
            "tier": 1,
            "unseen": True,
            "_order": (event_order.get(trig_id_str, len(visible)), att["ord"]),
        }
        if len(selected) < max_inline:
            selected.append(entry)
            selected_keys.add((str(trig_id), att["id"]))
        else:
            omitted.append(
                {
                    "eventId": trig_id,
                    "id": att["id"],
                    "ord": att["ord"],
                    **({"name": att["name"]} if att.get("name") else {}),
                    "reason": "inline_limit",
                }
            )

    # Identify recent visible events (excluding trigger) for Tier 2.
    non_trigger = [
        ev for ev in visible if trig_id_str is None or str(ev.get("id")) != trig_id_str
    ]
    recent_slice = non_trigger[-window:] if window > 0 else []
    recent_ids = {str(ev["id"]) for ev in recent_slice}

    # Find AI's last reply index within recent_slice to prioritize unseen images.
    last_ai_idx = -1
    if isinstance(my_seat, str) and my_seat:
        for idx, ev in enumerate(recent_slice):
            if ev.get("seat") == my_seat and ev.get("channel") == channel:
                last_ai_idx = idx

    # Build Tier 2 candidates: unseen (after last AI reply) newest-first, then earlier newest-first.
    unseen_events = list(reversed(recent_slice[last_ai_idx + 1 :]))
    older_recent_events = list(reversed(recent_slice[: last_ai_idx + 1]))

    tier2_candidates: list[dict] = []
    for is_unseen, group in ((True, unseen_events), (False, older_recent_events)):
        for ev in group:
            atts = sanitize_event_attachments(ev)
            if not atts:
                continue
            ev_id = ev["id"]
            order_pos = event_order.get(str(ev_id), 0)
            # Keep attachment order within an event when picking slots.
            for att in atts:
                if (str(ev_id), att["id"]) in selected_keys:
                    continue
                tier2_candidates.append(
                    {
                        **att,
                        "eventId": ev_id,
                        "channel": ev.get("channel", channel),
                        "sender": _event_sender(ev),
                        "text": _event_text(ev),
                        "tier": 2,
                        "unseen": is_unseen,
                        "_order": (order_pos, att["ord"]),
                    }
                )

    for cand in tier2_candidates:
        if len(selected) < max_inline:
            selected.append(cand)
            selected_keys.add((str(cand["eventId"]), cand["id"]))
        else:
            omitted.append(
                {
                    "eventId": cand["eventId"],
                    "id": cand["id"],
                    "ord": cand["ord"],
                    **({"name": cand["name"]} if cand.get("name") else {}),
                    "reason": "inline_limit",
                }
            )

    # Also record older visible images outside the inline window so the agent knows they exist.
    for ev in non_trigger:
        if str(ev["id"]) in recent_ids:
            continue
        for att in sanitize_event_attachments(ev):
            if (str(ev["id"]), att["id"]) in selected_keys:
                continue
            omitted.append(
                {
                    "eventId": ev["id"],
                    "id": att["id"],
                    "ord": att["ord"],
                    **({"name": att["name"]} if att.get("name") else {}),
                    "reason": "outside_inline_window",
                }
            )

    # Sort selected items in strict chronological (event, ord) order!
    selected.sort(key=lambda item: item["_order"])
    return {
        "channel": channel,
        "audience": audience,
        "selected": selected,
        "omitted": omitted,
    }


def _safe_event_tag(event_id) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(event_id))
    return cleaned[:24] or "ev"


def materialize_image(
    exchange_dir: Path,
    turn_key: str,
    *,
    filename: str,
    raw: bytes,
) -> tuple[str, str]:
    """Write a verified image file under <exchange_dir>/media/<turn_key>/<filename>."""
    if not SAFE_KEY_RE.fullmatch(turn_key):
        raise MediaError("无效的回合媒体目录标识", code="invalid_id", retryable=False)
    if (
        not isinstance(filename, str)
        or not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or Path(filename).name != filename
    ):
        raise MediaError("无效的媒体文件名", code="invalid_id", retryable=False)
    media_root = Path(os.path.abspath(Path(exchange_dir))) / "media"
    turn_dir = media_root / turn_key
    client.check_path(media_root)
    client.check_path(turn_dir)
    turn_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = turn_dir / filename
    with client.atomic_file(target, binary=True) as fh:
        fh.write(raw)
    return str(target), f"media/{turn_key}/{filename}"


def cleanup_turn_media(exchange_dir: Path, active_keys: set[str] | list[str]) -> None:
    """Remove materialized media directories for turns that are no longer active."""
    media_root = Path(os.path.abspath(Path(exchange_dir))) / "media"
    try:
        client.check_path(media_root)
    except client.BridgeError:
        return
    if not media_root.is_dir():
        return
    keep = {k for k in active_keys if isinstance(k, str) and SAFE_KEY_RE.fullmatch(k)}
    for entry in list(media_root.iterdir()):
        if entry.name in keep:
            continue
        try:
            client.check_path(entry)
            if entry.is_dir():
                for child in list(entry.iterdir()):
                    if child.is_file():
                        client.remove_file(child)
                entry.rmdir()
            elif entry.is_file():
                client.remove_file(entry)
        except (OSError, client.BridgeError):
            continue
    try:
        if media_root.is_dir() and not any(media_root.iterdir()):
            media_root.rmdir()
    except OSError:
        pass


def prepare_turn_media(
    server,
    memory_root: Path | None,
    job: dict,
    snapshot: dict,
    *,
    lease: str | None = None,
    full_events: list[dict] | None = None,
    exchange_dir: Path | None = None,
    turn_key: str | None = None,
    prefetched: dict[str, dict] | None = None,
    include_bytes: bool = False,
) -> dict:
    """Resolve, fetch, validate, and optionally materialize all inline images for a turn.

    Returns a dictionary suitable for storing in turn context as ``_media``:
    - ``requested``: total inline candidates
    - ``delivered``: count successfully fetched & verified
    - ``slots``: chronologically ordered delivered image descriptors
    - ``failed``: explicit failure records for undelivered inline images
    - ``omitted``: recallable historical/overflow images not inlined
    - ``hasTriggerFailure``: True if any Tier 1 (current trigger message) image failed
    - ``triggerFailureRetryable``: True if all Tier 1 failures are retryable
    """
    room_id = snapshot.get("id")
    plan = select_turn_attachments(job, snapshot, full_events=full_events)
    selected = plan["selected"]
    omitted = list(plan["omitted"])
    if not selected and not omitted:
        return {
            "requested": 0,
            "delivered": 0,
            "slots": [],
            "failed": [],
            "omitted": [],
            "hasTriggerFailure": False,
            "triggerFailureRetryable": False,
        }

    # Fetch in priority order (Tier 1 first, then Tier 2 newest-first) to honor byte cap,
    # then assign final chronological slots 1..N.
    priority_list = sorted(
        selected,
        key=lambda item: (
            item["tier"],
            0 if item.get("unseen") else 1,
            -item["_order"][0] if item["tier"] == 2 else item["_order"][0],
            item["_order"][1],
        ),
    )

    fetched_items: list[dict] = []
    failed_items: list[dict] = []
    total_raw_bytes = 0

    for cand in priority_list:
        att_id = cand["id"]
        pre = prefetched.get(att_id) if isinstance(prefetched, dict) else None
        if isinstance(pre, dict) and pre.get("error"):
            failed_items.append(
                {
                    "eventId": cand["eventId"],
                    "id": att_id,
                    "ord": cand["ord"],
                    **({"name": cand["name"]} if cand.get("name") else {}),
                    "tier": cand["tier"],
                    "code": pre.get("code", "download_failed"),
                    "retryable": bool(pre.get("retryable", False)),
                    "error": pre["error"],
                }
            )
            continue
        try:
            if isinstance(pre, dict) and isinstance(pre.get("bytes"), (bytes, bytearray)):
                fetched = pre
                if pre.get("cachePending") and memory_root is not None:
                    with contextlib.suppress(client.BridgeError, OSError):
                        persist_cache_entry(memory_root, room_id, pre)
            else:
                fetched = fetch_attachment(
                    server, memory_root, room_id, cand, lease=lease
                )
        except MediaError as exc:
            failed_items.append(
                {
                    "eventId": cand["eventId"],
                    "id": att_id,
                    "ord": cand["ord"],
                    **({"name": cand["name"]} if cand.get("name") else {}),
                    "tier": cand["tier"],
                    "code": exc.code,
                    "retryable": exc.retryable,
                    "error": str(exc),
                }
            )
            continue

        raw = fetched["bytes"]
        # Enforce cumulative inline raw-byte cap; Tier 2 spills cleanly to omitted.
        if (
            cand["tier"] == 2
            and total_raw_bytes + len(raw) > MAX_INLINE_RAW_BYTES
        ):
            omitted.append(
                {
                    "eventId": cand["eventId"],
                    "id": att_id,
                    "ord": cand["ord"],
                    **({"name": cand["name"]} if cand.get("name") else {}),
                    "reason": "inline_byte_budget",
                }
            )
            continue
        total_raw_bytes += len(raw)
        fetched_items.append({**cand, **fetched})

    # Restore strict chronological order before assigning slot numbers.
    fetched_items.sort(key=lambda item: item["_order"])
    slots: list[dict] = []
    for slot_idx, item in enumerate(fetched_items, start=1):
        ext = extension_for_mime(item["mime"])
        slot_record = {
            "slot": slot_idx,
            "eventId": item["eventId"],
            "id": item["id"],
            "ord": item["ord"],
            **({"name": item["name"]} if item.get("name") else {}),
            "mime": item["mime"],
            **({"width": item["width"]} if "width" in item else {}),
            **({"height": item["height"]} if "height" in item else {}),
            "size": item["size"],
            "sha256": item["sha256"],
            "channel": item["channel"],
            "sender": item["sender"],
            "text": item["text"],
            "tier": item["tier"],
            "unseen": bool(item.get("unseen")),
            "status": "delivered",
            "inlined": True,
        }
        if exchange_dir is not None and turn_key is not None:
            ev_tag = _safe_event_tag(item["eventId"])
            filename = f"{slot_idx:02d}_e{ev_tag}_{item['id']}{ext}"
            local_path, rel_path = materialize_image(
                exchange_dir, turn_key, filename=filename, raw=item["bytes"]
            )
            slot_record["localPath"] = local_path
            slot_record["relPath"] = rel_path
        if include_bytes:
            slot_record["bytes"] = item["bytes"]
        slots.append(slot_record)

    tier1_failures = [f for f in failed_items if f.get("tier") == 1]
    has_tier1_fail = bool(tier1_failures)
    tier1_retryable = has_tier1_fail and all(f.get("retryable") for f in tier1_failures)

    return {
        "requested": len(selected),
        "delivered": len(slots),
        "slots": slots,
        "failed": failed_items,
        "omitted": omitted,
        "hasTriggerFailure": has_tier1_fail,
        "triggerFailureRetryable": tier1_retryable,
    }


def prefetch_state_media(
    server,
    memory_root: Path | None,
    state: dict,
    prior_events: list[dict] | None = None,
    *,
    lease: str | None = None,
    write_cache: bool = False,
) -> dict[str, dict]:
    """Prefetch inline images for all active jobs in ``state`` outside worker locks.

    By default ``write_cache=False`` keeps lock-free prefetch strictly in-memory so
    a concurrent ``reset_exchange()`` or room switch leaves zero cache residue.
    """
    jobs = state.get("jobs")
    view = state.get("view")
    if not isinstance(jobs, list) or not jobs or not isinstance(view, dict):
        return {}
    room_id = view.get("id")
    if not isinstance(room_id, str) or not room_id:
        return {}

    # Reconstruct merged visible event list without mutating snapshot on disk.
    merged: dict[str, dict] = {}
    if not view.get("eventsComplete") and isinstance(prior_events, list):
        for ev in prior_events:
            if (
                isinstance(ev, dict)
                and ev.get("id") is not None
                and not ev.get("hidden")
                and not str(ev.get("channel", "")).startswith(("terminal/", "control/"))
            ):
                merged[str(ev["id"])] = ev
    for ev in view.get("events", []):
        if not isinstance(ev, dict) or ev.get("id") is None:
            continue
        key = str(ev["id"])
        if ev.get("hidden") or str(ev.get("channel", "")).startswith(
            ("terminal/", "control/")
        ):
            merged.pop(key, None)
        else:
            merged[key] = ev
    snapshot = dict(view, events=list(merged.values()))

    prefetched: dict[str, dict] = {}
    for job in jobs:
        if not isinstance(job, dict):
            continue
        try:
            plan = select_turn_attachments(job, snapshot)
        except (ValueError, KeyError, TypeError):
            continue
        for cand in plan["selected"]:
            att_id = cand["id"]
            if att_id in prefetched:
                continue
            try:
                prefetched[att_id] = fetch_attachment(
                    server,
                    memory_root,
                    room_id,
                    cand,
                    lease=lease,
                    write_cache=write_cache,
                )
            except MediaError as exc:
                prefetched[att_id] = {
                    "id": att_id,
                    "code": exc.code,
                    "retryable": exc.retryable,
                    "error": str(exc),
                }
    return prefetched


def recall_turn_image(
    server,
    memory_root: Path | None,
    job: dict,
    snapshot: dict,
    event_id,
    att_id: str,
    *,
    full_events: list[dict] | None = None,
    lease: str | None = None,
    exchange_dir: Path | None = None,
    turn_key: str | None = None,
    include_bytes: bool = False,
    include_data: bool = False,
    write_cache: bool = True,
    materialize: bool = True,
) -> dict:
    """On-demand ACL-verified recall of any visible image in the turn's room/thread."""
    if not valid_attachment_id(att_id):
        raise MediaError("无效的图片 ID", code="invalid_id", retryable=False)
    if type(event_id) not in (int, str) or not str(event_id).strip():
        raise MediaError("无效的事件 ID", code="invalid_id", retryable=False)
    channel, audience, _ = _scope_for_turn(job, snapshot)
    target_id = str(event_id)
    room_id = snapshot.get("id")
    if not isinstance(room_id, str) or not room_id:
        raise MediaError("当前回合缺少房间标识", code="not_found", retryable=False)

    candidates = []
    if isinstance(full_events, list):
        candidates.extend(full_events)
    if isinstance(snapshot.get("events"), list):
        candidates.extend(snapshot["events"])
    trigger = job.get("event")
    if isinstance(trigger, dict):
        candidates.append(dict(trigger, channel=trigger.get("channel", channel)))

    # Prefer the freshest copy from snapshot/full_events over job.event.
    matched_event = None
    for ev in candidates:
        if isinstance(ev, dict) and str(ev.get("id")) == target_id:
            matched_event = ev
            break
    if matched_event is None or matched_event.get("hidden"):
        raise MediaError(
            f"事件 {target_id} 不存在或已被隐藏，无法读取图片",
            code="not_found",
            retryable=False,
        )
    if not can_recall_event(matched_event, channel, audience):
        raise MediaError(
            f"当前回合无权查看事件 {target_id} 的图片",
            code="forbidden",
            retryable=False,
        )
    atts = sanitize_event_attachments(matched_event)
    att = next((a for a in atts if a["id"] == att_id), None)
    if att is None:
        raise MediaError(
            f"事件 {target_id} 中不存在图片 {att_id}",
            code="not_found",
            retryable=False,
        )

    fetched = fetch_attachment(
        server, memory_root, room_id, att, lease=lease, write_cache=write_cache
    )
    raw = fetched["bytes"]
    ext = extension_for_mime(fetched["mime"])
    result = {
        "eventId": matched_event["id"],
        "id": att["id"],
        "ord": att["ord"],
        **({"name": att["name"]} if att.get("name") else {}),
        "mime": fetched["mime"],
        **({"width": att["width"]} if "width" in att else {}),
        **({"height": att["height"]} if "height" in att else {}),
        "size": fetched["size"],
        "sha256": fetched["sha256"],
        "channel": matched_event.get("channel", channel),
        "sender": _event_sender(matched_event),
        "text": _event_text(matched_event),
        **({"cachePending": True} if fetched.get("cachePending") else {}),
    }
    if materialize and exchange_dir is not None and turn_key is not None:
        ev_tag = _safe_event_tag(matched_event["id"])
        filename = f"recall_e{ev_tag}_{att['id']}{ext}"
        local_path, rel_path = materialize_image(
            exchange_dir, turn_key, filename=filename, raw=raw
        )
        result["localPath"] = local_path
        result["relPath"] = rel_path
    if include_bytes:
        result["bytes"] = raw
    if include_data:
        result["data"] = canonical_base64(raw)
    return result


def load_slot_bytes(slot: dict) -> bytes:
    """Read and re-validate bytes for a delivered inline slot."""
    if isinstance(slot.get("bytes"), (bytes, bytearray)):
        raw = bytes(slot["bytes"])
    else:
        path_str = slot.get("localPath")
        if not isinstance(path_str, str) or not path_str:
            raise MediaError(
                f"图片本地缓存缺失（event {slot.get('eventId')} / {slot.get('id')}），请重试",
                code="download_failed",
                retryable=True,
            )
        raw = _read_regular_bytes(Path(path_str), limit=MAX_ATTACHMENT_BYTES)
        if raw is None:
            raise MediaError(
                f"无法读取已下载图片（event {slot.get('eventId')} / {slot.get('id')}），请重试",
                code="download_failed",
                retryable=True,
            )
    validate_image_bytes(
        raw,
        expected_mime=slot.get("mime"),
        expected_sha256=slot.get("sha256"),
    )
    return raw


def delivery_lookup(media_state: dict | None) -> dict[tuple[str, str], dict]:
    """Build (str(eventId), att_id) -> delivery status dict for annotating events."""
    if not isinstance(media_state, dict):
        return {}
    lookup: dict[tuple[str, str], dict] = {}
    for slot in media_state.get("slots", []):
        if isinstance(slot, dict) and slot.get("id"):
            lookup[(str(slot.get("eventId")), slot["id"])] = {
                "slot": slot.get("slot"),
                "status": "delivered",
                "inlined": True,
                "localPath": slot.get("localPath"),
                "relPath": slot.get("relPath"),
            }
    for fail in media_state.get("failed", []):
        if isinstance(fail, dict) and fail.get("id"):
            lookup[(str(fail.get("eventId")), fail["id"])] = {
                "status": "failed",
                "inlined": False,
                "code": fail.get("code"),
                "error": fail.get("error"),
            }
    for omit in media_state.get("omitted", []):
        if isinstance(omit, dict) and omit.get("id"):
            lookup[(str(omit.get("eventId")), omit["id"])] = {
                "status": "omitted",
                "inlined": False,
                "error": omit.get("reason"),
            }
    return lookup


def public_delivery_summary(
    media_state: dict | None, *, include_paths: bool = False
) -> dict | None:
    """Project a clean ``_mediaDelivery`` summary safe for external consumers or prompts."""
    if not isinstance(media_state, dict):
        return None
    requested = media_state.get("requested", 0)
    delivered = media_state.get("delivered", 0)
    failed = media_state.get("failed") or []
    omitted = media_state.get("omitted") or []
    slots = media_state.get("slots") or []
    if not (requested or delivered or failed or omitted or slots):
        return None
    clean_slots = []
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        row = {
            k: slot[k]
            for k in (
                "slot",
                "eventId",
                "id",
                "ord",
                "name",
                "mime",
                "width",
                "height",
                "size",
                "sha256",
                "channel",
                "sender",
                "text",
                "tier",
            )
            if k in slot
        }
        if include_paths:
            for field in ("localPath", "relPath"):
                if slot.get(field):
                    row[field] = slot[field]
        clean_slots.append(row)
    clean_failed = [
        {
            k: item[k]
            for k in ("eventId", "id", "ord", "name", "tier", "code", "retryable", "error")
            if k in item
        }
        for item in failed
        if isinstance(item, dict)
    ]
    clean_omitted = [
        {
            k: item[k]
            for k in ("eventId", "id", "ord", "name", "reason")
            if k in item
        }
        for item in omitted
        if isinstance(item, dict)
    ]
    return {
        "requested": requested,
        "delivered": delivered,
        "slots": clean_slots,
        "failed": clean_failed,
        "omitted": clean_omitted,
    }


def format_image_anchor(slot: dict, *, slot_num: int | None = None) -> str:
    """Format an order-preserving multimodal anchor without leaking answer hints."""
    num = slot_num if slot_num is not None else slot.get("slot", 1)
    ev_id = slot.get("eventId", "?")
    channel = slot.get("channel", "")
    sender = slot.get("sender") or "未知发送者"
    text = slot.get("text") or ""
    text_part = f" | 原文: {text}" if text else " | 原文: （纯图消息）"
    return f"[图 #{num} | event {ev_id} | 频道: {channel} | 发送者: {sender}{text_part}]"


def _describe_failed_item(item: dict) -> str:
    ev_id = item.get("eventId", "?")
    ord_val = item.get("ord", 0)
    idx_label = ord_val + 1 if type(ord_val) is int else 1
    ident = item.get("name") or item.get("id") or "unknown"
    reason = item.get("error") or item.get("code") or "未送达"
    return f"event {ev_id} 第 {idx_label} 张（{ident}：{reason}）"


def format_failure_message(
    failed_items: list[dict],
    *,
    prefix: str | None = None,
    retry_hint: str | None = None,
) -> str:
    """Build an explicit Chinese failure description naming every undelivered image."""
    details = "；".join(_describe_failed_item(item) for item in failed_items[:6])
    head = prefix or "聊天图片未送达"
    hint = retry_hint or "请重试该回合或重新发送 PNG/JPEG/WebP/GIF 图片。"
    if details:
        return f"{head}：{details}。{hint}"
    return f"{head}。{hint}"


def retry_trigger_failures(media_state: dict | None, fetcher) -> dict | None:
    """Retry transiently failed Tier 1 trigger images via an authorized ``read_image`` callback."""
    if (
        not isinstance(media_state, dict)
        or not media_state.get("hasTriggerFailure")
        or not media_state.get("triggerFailureRetryable")
        or not callable(fetcher)
    ):
        return media_state
    slots = [dict(s) for s in media_state.get("slots", []) if isinstance(s, dict)]
    existing_keys = {(str(s.get("eventId")), s.get("id")) for s in slots}
    remaining_failed = []
    recovered = []
    for fail in media_state.get("failed", []):
        if not isinstance(fail, dict):
            continue
        if fail.get("tier") != 1 or not fail.get("retryable"):
            remaining_failed.append(dict(fail))
            continue
        ev_id = fail.get("eventId")
        att_id = fail.get("id")
        if (str(ev_id), att_id) in existing_keys:
            continue
        try:
            recalled = fetcher(ev_id, att_id)
            if not isinstance(recalled, dict) or not recalled.get("localPath"):
                raise MediaError(
                    "图片重试后本地缓存仍不可用", code="download_failed", retryable=True
                )
            load_slot_bytes(recalled)
        except MediaError as exc:
            remaining_failed.append(
                {
                    **fail,
                    "code": exc.code,
                    "retryable": exc.retryable,
                    "error": str(exc),
                }
            )
            continue
        except (client.BridgeError, ValueError, OSError, TypeError) as exc:
            remaining_failed.append({**fail, "retryable": True, "error": str(exc)})
            continue
        slot_rec = {
            "eventId": recalled.get("eventId", ev_id),
            "id": recalled.get("id", att_id),
            "ord": recalled.get("ord", fail.get("ord", 0)),
            **({"name": recalled["name"]} if recalled.get("name") else ({"name": fail["name"]} if fail.get("name") else {})),
            "mime": recalled["mime"],
            **({"width": recalled["width"]} if "width" in recalled else {}),
            **({"height": recalled["height"]} if "height" in recalled else {}),
            "size": recalled["size"],
            "sha256": recalled["sha256"],
            "channel": recalled.get("channel", ""),
            "sender": recalled.get("sender", ""),
            "text": recalled.get("text", ""),
            "tier": 1,
            "unseen": True,
            "status": "delivered",
            "inlined": True,
            "localPath": recalled["localPath"],
            **({"relPath": recalled["relPath"]} if recalled.get("relPath") else {}),
        }
        recovered.append(slot_rec)
        existing_keys.add((str(ev_id), att_id))

    if not recovered and remaining_failed == media_state.get("failed", []):
        return media_state

    tier2_slots = [s for s in slots if s.get("tier") != 1]
    tier1_slots = [s for s in slots if s.get("tier") == 1] + recovered
    tier1_slots.sort(key=lambda item: item.get("ord", 0))
    merged_slots = []
    for idx, slot in enumerate(tier2_slots + tier1_slots, start=1):
        merged_slots.append(dict(slot, slot=idx))

    tier1_failures = [f for f in remaining_failed if f.get("tier") == 1]
    has_tier1_fail = bool(tier1_failures)
    tier1_retryable = has_tier1_fail and all(f.get("retryable") for f in tier1_failures)
    return {
        **media_state,
        "delivered": len(merged_slots),
        "slots": merged_slots,
        "failed": remaining_failed,
        "hasTriggerFailure": has_tier1_fail,
        "triggerFailureRetryable": tier1_retryable,
    }


def require_trigger_media_delivered(media_state: dict | None, event=None) -> None:
    """Raise MediaError if the current trigger's images could not reach the model."""
    if not isinstance(media_state, dict):
        unavailable = [
            dict(att, eventId=event.get("id")) for att in sanitize_event_attachments(event)
        ]
        if unavailable:
            raise MediaError(
                format_failure_message(
                    unavailable,
                    prefix="当前桥接未提供本回合图片",
                    retry_hint="请更新桥接并重新领取回合。",
                ),
                code="path_no_vision",
                retryable=False,
                failed=unavailable,
            )
        return
    if not media_state.get("hasTriggerFailure"):
        return
    tier1 = [f for f in media_state.get("failed", []) if f.get("tier") == 1]
    retryable = bool(media_state.get("triggerFailureRetryable"))
    code = tier1[0].get("code", "download_failed") if tier1 else "download_failed"
    raise MediaError(
        format_failure_message(
            tier1,
            prefix="本回合聊天图片下载或校验失败，已中止静默猜图",
            retry_hint="可重试当前回合或重新发送图片。"
            if retryable
            else "请确认图片仍可见且为 5 MiB 以内的 PNG/JPEG/WebP/GIF 后重发。",
        ),
        code=code,
        retryable=retryable,
        failed=tier1,
    )


def has_unseen_images(media_state: dict | None) -> list[dict]:
    """Return trigger or unseen recent images (used to block non-vision paths from guessing)."""
    if not isinstance(media_state, dict):
        return []
    found = []
    for item in media_state.get("slots", []):
        if isinstance(item, dict) and (item.get("tier") == 1 or item.get("unseen")):
            found.append(item)
    for item in media_state.get("failed", []):
        if isinstance(item, dict) and item.get("tier") == 1:
            found.append(item)
    return found


def has_recallable_images(media_state: dict | None, job: dict, snapshot: dict) -> bool:
    """Return True if the turn can recall a visible image that is not inlined."""
    if isinstance(media_state, dict) and media_state.get("omitted"):
        return True
    if not isinstance(snapshot, dict):
        return False
    channel, audience, _ = _scope_for_turn(job, snapshot)
    inlined_ids = {
        (str(s.get("eventId")), s.get("id"))
        for s in (media_state.get("slots", []) if isinstance(media_state, dict) else [])
        if isinstance(s, dict)
    }
    return any(
        (str(ev.get("id")), att_id) not in inlined_ids
        for ev in snapshot.get("events", [])
        if can_recall_event(ev, channel, audience)
        for att_id in event_attachment_ids(ev)
    )
