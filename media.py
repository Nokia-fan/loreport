"""Validated image storage, authorization, avatars, and per-campaign backgrounds."""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

import game
import room as rooms
from storage import combat_state, load_room, npc_aliases, public_user, uid


MAX_CHAT_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 6
MAX_STAGED_PER_SEAT = 30
STAGED_TTL_MS = 2 * 3600 * 1000
MAX_ROOM_ATTACHMENTS = 1000
MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_AVATAR_DIM = 512
MAX_THUMB_DIM = 480
MAX_BACKGROUND_BYTES = 6 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_ANIMATED_TOTAL_PIXELS = 64_000_000
MAX_IMAGE_EDGE = 8192
MAX_ANIMATED_FRAMES = 300
MAX_NPCS_PER_ROOM = 100

ALLOWED_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
FORMAT_TO_MIME = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}
_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_CTRL_BIDI_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def avatar_url(avatar_id):
    return f"/api/avatars/{avatar_id}" if avatar_id else None


def attachment_url(rid, attachment_id):
    return f"/api/rooms/{rid}/attachments/{attachment_id}"


def background_asset_url(rid, asset_id):
    return f"/api/rooms/{rid}/background/assets/{asset_id}" if asset_id else None


def image_headers(etag):
    tag = etag if etag.startswith('"') else f'"{etag}"'
    return {
        "ETag": tag,
        "Vary": "Cookie, Authorization",
        "Cache-Control": "private, no-cache",
        "Content-Disposition": "inline",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox",
    }


def sanitize_filename(name):
    if not isinstance(name, str):
        return ""
    cleaned = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _CTRL_BIDI_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lstrip(".")
    if not cleaned:
        return ""
    if len(cleaned) <= 120:
        return cleaned
    stem, dot, ext = cleaned.rpartition(".")
    if dot and 0 < len(ext) <= 12 and stem:
        return stem[: 120 - len(ext) - 1].rstrip(" .") + "." + ext
    return cleaned[:120]


def _sniff_format(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if raw.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "WEBP"
    return None


def _check_dimensions(width, height):
    if (
        width <= 0
        or height <= 0
        or width > MAX_IMAGE_EDGE
        or height > MAX_IMAGE_EDGE
        or width * height > MAX_IMAGE_PIXELS
    ):
        raise ValueError("图片尺寸或总像素超出限制")


def _encode_static(image, fmt, max_bytes):
    def _save(img, target_fmt, **kwargs):
        buf = io.BytesIO()
        img.save(buf, format=target_fmt, **kwargs)
        return buf.getvalue()

    if fmt == "PNG":
        if image.mode == "P":
            work = image.convert("RGBA" if "transparency" in image.info else "RGB")
        elif image.mode not in ("RGB", "RGBA", "L", "LA"):
            work = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        else:
            work = image.copy()
        work.info.clear()
        data = _save(work, "PNG", optimize=True)
        if len(data) > max_bytes:
            data = _save(work, "PNG", compress_level=9)
        return data, "image/png"
    if fmt == "JPEG":
        work = image.convert("RGB") if image.mode != "RGB" else image.copy()
        work.info.clear()
        data = _save(work, "JPEG", quality=92, optimize=True)
        if len(data) > max_bytes:
            data = _save(work, "JPEG", quality=85, optimize=True)
        return data, "image/jpeg"
    if fmt == "WEBP":
        work = (
            image.convert("RGBA")
            if "A" in image.getbands() or "transparency" in image.info
            else image.convert("RGB")
        )
        work.info.clear()
        data = _save(work, "WEBP", quality=90)
        if len(data) > max_bytes:
            data = _save(work, "WEBP", quality=80)
        return data, "image/webp"
    if fmt == "GIF":
        # Pillow selects the transparent palette entry when encoding RGBA.
        work = image.copy()
        work.info.clear()
        data = _save(work, "GIF", comment=b"")
        return data, "image/gif"
    raise ValueError("不支持的图片格式")


def _encode_animated(frames, durations, loop, fmt, max_bytes):
    def _save(target_fmt, **kwargs):
        buf = io.BytesIO()
        frames[0].save(
            buf,
            format=target_fmt,
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=loop,
            **kwargs,
        )
        return buf.getvalue()

    if fmt == "GIF":
        data = _save("GIF", disposal=2, comment=b"")
        return data, "image/gif"
    if fmt == "WEBP":
        data = _save("WEBP", quality=85)
        if len(data) > max_bytes:
            data = _save("WEBP", quality=75)
        return data, "image/webp"
    if fmt == "PNG":
        data = _save("PNG", disposal=1, blend=0)
        return data, "image/png"
    raise ValueError("不支持的动图格式")


def _make_thumbnail(frame):
    thumb = frame.copy()
    has_alpha = "A" in thumb.getbands() or "transparency" in thumb.info
    thumb = thumb.convert("RGBA" if has_alpha else "RGB")
    thumb.info.clear()
    thumb.thumbnail((MAX_THUMB_DIM, MAX_THUMB_DIM), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    if has_alpha:
        thumb.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), "image/png"
    thumb.save(buf, format="JPEG", quality=82, optimize=True)
    return buf.getvalue(), "image/jpeg"


def validate_image(raw, *, max_bytes, max_dim=None, make_thumb=False, static_only=False):
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("图片内容不能为空")
    raw = bytes(raw)
    if len(raw) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise ValueError(f"图片大小超过 {limit_mb} MB 限制")
    magic_fmt = _sniff_format(raw)
    if static_only and magic_fmt not in ("JPEG", "PNG", "WEBP"):
        raise ValueError("战棋素材仅支持静态 PNG、JPEG 或 WebP 图片")
    if magic_fmt is None:
        raise ValueError("仅支持 PNG、JPEG、WebP 或 GIF 位图文件")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as probe:
                fmt = (probe.format or "").upper()
                if fmt != magic_fmt or fmt not in FORMAT_TO_MIME:
                    raise ValueError("图片文件头与内容格式不一致")
                _check_dimensions(probe.width, probe.height)
                probe.verify()
            with Image.open(io.BytesIO(raw)) as img:
                fmt = (img.format or "").upper()
                if fmt != magic_fmt:
                    raise ValueError("图片文件头与内容格式不一致")
                _check_dimensions(img.width, img.height)
                n_frames = getattr(img, "n_frames", 1)
                if static_only and (n_frames != 1 or getattr(img, "is_animated", False)):
                    raise ValueError("战棋素材不支持动图")
                is_animated = bool(getattr(img, "is_animated", False)) and n_frames > 1
                if is_animated:
                    if n_frames > MAX_ANIMATED_FRAMES:
                        raise ValueError("动图帧数超出限制")
                    if img.width * img.height * n_frames > MAX_ANIMATED_TOTAL_PIXELS:
                        raise ValueError("动图总像素超出限制")
                    raw_loop = img.info.get("loop", 0)
                    loop = (
                        raw_loop
                        if isinstance(raw_loop, int) and not isinstance(raw_loop, bool) and raw_loop >= 0
                        else 0
                    )
                    frames = []
                    durations = []
                    total_pixels = 0
                    for idx in range(n_frames):
                        img.seek(idx)
                        _check_dimensions(img.width, img.height)
                        total_pixels += img.width * img.height
                        if total_pixels > MAX_ANIMATED_TOTAL_PIXELS:
                            raise ValueError("动图总像素超出限制")
                        img.load()
                        raw_dur = img.info.get("duration", 100)
                        try:
                            dur = max(0, min(60000, int(raw_dur)))
                        except (TypeError, ValueError):
                            dur = 100
                        durations.append(dur)
                        if max_dim is None or idx == 0:
                            frame = img.convert("RGBA")
                            frame.info.clear()
                            frames.append(frame)
                    first_frame = frames[0]
                    if max_dim is not None:
                        resized = first_frame.copy()
                        resized.info.clear()
                        if resized.width > max_dim or resized.height > max_dim:
                            resized.thumbnail(
                                (max_dim, max_dim), Image.Resampling.LANCZOS
                            )
                        out_bytes, out_mime = _encode_static(resized, "PNG", max_bytes)
                        if len(out_bytes) > max_bytes:
                            raise ValueError("处理后的图片体积超出限制")
                        width, height = resized.size
                    else:
                        out_bytes, out_mime = _encode_animated(
                            frames, durations, loop, fmt, max_bytes
                        )
                        if len(out_bytes) > max_bytes:
                            raise ValueError("处理后的图片体积超出限制")
                        width, height = first_frame.size
                    thumb_bytes, thumb_mime = (
                        _make_thumbnail(first_frame) if make_thumb else (None, None)
                    )
                else:
                    img.load()
                    transposed = ImageOps.exif_transpose(img)
                    _check_dimensions(transposed.width, transposed.height)
                    # Resolve format-specific transparency keys before resizing
                    # and removing metadata, including GIF palette index zero.
                    if "transparency" in transposed.info:
                        transposed = transposed.convert("RGBA")
                    if max_dim is not None and (
                        transposed.width > max_dim or transposed.height > max_dim
                    ):
                        transposed.thumbnail(
                            (max_dim, max_dim), Image.Resampling.LANCZOS
                        )
                    width, height = transposed.size
                    out_bytes, out_mime = _encode_static(transposed, fmt, max_bytes)
                    if len(out_bytes) > max_bytes:
                        raise ValueError("处理后的图片体积超出限制")
                    thumb_bytes, thumb_mime = (
                        _make_thumbnail(transposed) if make_thumb else (None, None)
                    )
    except (ValueError, PermissionError):
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
    ) as exc:
        raise ValueError("图片已损坏或不受支持") from exc

    return {
        "body": out_bytes,
        "mime": out_mime,
        "width": width,
        "height": height,
        "size": len(out_bytes),
        "sha256": hashlib.sha256(out_bytes).hexdigest(),
        "thumb_body": thumb_bytes,
        "thumb_mime": thumb_mime,
    }


def _attachment_public(rid, row, *, ord_value=None):
    url = attachment_url(rid, row["id"])
    item = {
        "id": row["id"],
        "mime": row["mime"],
        "width": row["width"],
        "height": row["height"],
        "size": row["size"],
        "sha256": row["sha256"],
        "name": row["filename"],
        "url": url,
        "thumbUrl": url + "?variant=thumb",
    }
    if ord_value is not None:
        item["ord"] = ord_value
        item["kind"] = "image"
    return item


def upload_attachment(con, state, seat, raw, *, filename="", request_id=None):
    rooms.allow(rooms.human(seat), "只有人类成员可以上传聊天图片")
    rid = state["id"]
    req_id = None
    if request_id is not None and request_id != "":
        if not isinstance(request_id, str) or not 1 <= len(request_id.strip()) <= 200:
            raise ValueError("请求 ID 无效")
        req_id = request_id.strip()
    img = validate_image(raw, max_bytes=MAX_CHAT_IMAGE_BYTES, make_thumb=True)
    clean_name = sanitize_filename(filename)
    if req_id is not None:
        prior = con.execute(
            """SELECT id,mime,width,height,size,sha256,filename
               FROM room_attachments
               WHERE room=? AND uploader_seat=? AND request_id=?""",
            (rid, seat["id"], req_id),
        ).fetchone()
        if prior is not None:
            if prior["sha256"] != img["sha256"] or prior["filename"] != clean_name:
                raise ValueError("同一请求 ID 的图片内容已改变")
            return {"attachment": _attachment_public(rid, prior)}
    now_ms = int(time.time() * 1000)
    con.execute(
        "DELETE FROM room_attachments WHERE room=? AND event_id IS NULL AND created_at<?",
        (rid, now_ms - STAGED_TTL_MS),
    )
    staged_count = con.execute(
        "SELECT COUNT(*) FROM room_attachments WHERE room=? AND uploader_seat=? AND event_id IS NULL",
        (rid, seat["id"]),
    ).fetchone()[0]
    if staged_count >= MAX_STAGED_PER_SEAT:
        raise ValueError("待发送图片数量已达上限，请先发送或稍后再试")
    room_count = con.execute(
        "SELECT COUNT(*) FROM room_attachments WHERE room=?", (rid,)
    ).fetchone()[0]
    if room_count >= MAX_ROOM_ATTACHMENTS:
        raise ValueError("当前房间图片附件数量已达上限")
    att_id = uid()
    con.execute(
        """INSERT INTO room_attachments(
               id,room,event_id,ord,uploader_seat,uploader_user,request_id,
               filename,mime,width,height,size,sha256,body,thumb_mime,thumb_body,created_at
           ) VALUES(?,?,NULL,0,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            att_id,
            rid,
            seat["id"],
            seat["owner"],
            req_id,
            clean_name,
            img["mime"],
            img["width"],
            img["height"],
            img["size"],
            img["sha256"],
            img["body"],
            img["thumb_mime"],
            img["thumb_body"],
            now_ms,
        ),
    )
    record = {
        "id": att_id,
        "mime": img["mime"],
        "width": img["width"],
        "height": img["height"],
        "size": img["size"],
        "sha256": img["sha256"],
        "filename": clean_name,
    }
    return {"attachment": _attachment_public(rid, record)}


def discard_attachment(con, state, seat, attachment_id):
    """Never discard an attachment once it belongs to a committed event."""
    rooms.allow(rooms.human(seat))
    cur = con.execute(
        """DELETE FROM room_attachments
           WHERE id=? AND room=? AND uploader_seat=? AND uploader_user=? AND event_id IS NULL""",
        (attachment_id, state["id"], seat["id"], seat["owner"]),
    )
    return {"discarded": cur.rowcount == 1}


def validate_and_describe_attachments(con, rid, seat_id, attachment_ids):
    if attachment_ids is None:
        return [], []
    if not isinstance(attachment_ids, list):
        raise ValueError("图片附件列表格式无效")
    if not attachment_ids:
        return [], []
    if len(attachment_ids) > MAX_IMAGES_PER_MESSAGE:
        raise ValueError(f"单条消息最多附带 {MAX_IMAGES_PER_MESSAGE} 张图片")
    for aid in attachment_ids:
        if not isinstance(aid, str) or not _ID_RE.fullmatch(aid):
            raise ValueError("图片附件 ID 无效")
    if len(set(attachment_ids)) != len(attachment_ids):
        raise ValueError("单条消息不能重复引用同一图片附件")
    placeholders = ",".join("?" for _ in attachment_ids)
    rows = con.execute(
        f"""SELECT id,room,uploader_seat,event_id,mime,width,height,size,sha256,filename
            FROM room_attachments WHERE id IN ({placeholders})""",
        attachment_ids,
    ).fetchall()
    by_id = {row["id"]: row for row in rows}
    described = []
    for idx, aid in enumerate(attachment_ids):
        row = by_id.get(aid)
        if (
            row is None
            or row["room"] != rid
            or row["uploader_seat"] != seat_id
            or row["event_id"] is not None
        ):
            raise ValueError("图片附件无效、不属于当前席位或已发送，请核对消息记录后移除并重新添加图片")
        described.append(_attachment_public(rid, row, ord_value=idx))
    return described, list(attachment_ids)


def bind_attachments(con, rid, seat_id, event_id, attachment_ids):
    for idx, aid in enumerate(attachment_ids):
        cur = con.execute(
            """UPDATE room_attachments SET event_id=?,ord=?
               WHERE id=? AND room=? AND uploader_seat=? AND event_id IS NULL""",
            (event_id, idx, aid, rid, seat_id),
        )
        if cur.rowcount != 1:
            raise ValueError("图片附件状态已变化，请重新上传")


def read_attachment(con, state, seat, attachment_id, *, variant="original"):
    if not isinstance(attachment_id, str) or not _ID_RE.fullmatch(attachment_id):
        raise LookupError("附件不存在")
    if variant not in ("original", "thumb"):
        raise ValueError("不支持的图片规格")
    row = con.execute(
        """SELECT id,room,event_id,uploader_seat,mime,sha256,body,thumb_mime,thumb_body
           FROM room_attachments WHERE id=? AND room=?""",
        (attachment_id, state["id"]),
    ).fetchone()
    if row is None:
        raise LookupError("附件不存在")
    if row["event_id"] is None:
        if not rooms.human(seat) or seat["id"] != row["uploader_seat"]:
            raise LookupError("附件不存在")
    else:
        ev_row = con.execute(
            "SELECT id,body FROM events WHERE id=? AND room=?",
            (row["event_id"], state["id"]),
        ).fetchone()
        if ev_row is None:
            raise LookupError("附件不存在")
        event = rooms.event_from_row(ev_row)
        if event.get("hidden"):
            raise PermissionError("该消息已隐藏，无法查看附件")
        if not rooms.visible(state, seat, event):
            raise PermissionError("无权查看该消息的附件")
    if variant == "thumb":
        return row["thumb_body"], row["thumb_mime"], f"thumb-{row['sha256']}"
    return row["body"], row["mime"], f"orig-{row['sha256']}"


def _insert_avatar(con, owner_user, scope, scope_room, raw):
    img = validate_image(
        raw, max_bytes=MAX_AVATAR_BYTES, max_dim=MAX_AVATAR_DIM, make_thumb=False
    )
    aid = uid()
    now_ms = int(time.time() * 1000)
    con.execute(
        """INSERT INTO avatar_assets(
               id,owner_user,scope,scope_room,mime,width,height,size,sha256,body,created_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            aid,
            owner_user,
            scope,
            scope_room,
            img["mime"],
            img["width"],
            img["height"],
            img["size"],
            img["sha256"],
            img["body"],
            now_ms,
        ),
    )
    return aid


def record_room_avatar_ref(con, rid, avatar_id):
    """Only seat portraits are room-wide. NPCs require a current visibility check."""
    if not avatar_id or not rid:
        return
    con.execute(
        """INSERT OR IGNORE INTO room_avatar_refs(room,avatar_id,exposed) VALUES(?,?,1)""",
        (rid, avatar_id),
    )


def _event_uses_avatar(con, avatar_id, *, room_id=None):
    target = avatar_url(avatar_id)
    if room_id is not None:
        rows = con.execute(
            "SELECT body FROM events WHERE room=? AND instr(body,?)>0",
            (room_id, target),
        )
    else:
        rows = con.execute(
            "SELECT body FROM events WHERE instr(body,?)>0",
            (target,),
        )
    for row in rows:
        if json.loads(row["body"]).get("avatar") == target:
            return True
    return False


def _room_state_uses_avatar(state, avatar_id):
    if not state:
        return False
    for seat in (state.get("seats") or {}).values():
        if seat.get("avatarId") == avatar_id:
            return True
    for npc in (state.get("npcs") or {}).values():
        if npc.get("avatarId") == avatar_id:
            return True
    if "game" in state:
        for card in state["game"].get("cards", {}).values():
            if card.get("avatarId") == avatar_id:
                return True
    return False


def prune_orphan_avatar(con, avatar_id, *, current_room=None):
    """Delete an avatar asset only when nothing active or historical still references it."""
    if not avatar_id:
        return False
    row = con.execute(
        "SELECT scope,scope_room FROM avatar_assets WHERE id=?", (avatar_id,)
    ).fetchone()
    if row is None:
        return False
    if (
        con.execute(
            "SELECT 1 FROM users WHERE avatar_id=? LIMIT 1", (avatar_id,)
        ).fetchone()
        is not None
    ):
        return False
    if (
        con.execute(
            "SELECT 1 FROM agent_accounts WHERE avatar_id=? LIMIT 1", (avatar_id,)
        ).fetchone()
        is not None
    ):
        return False
    if current_room is not None and _room_state_uses_avatar(current_room, avatar_id):
        return False
    scope = row["scope"]
    scope_room = row["scope_room"]
    current_rid = current_room["id"] if current_room is not None else None
    if scope == "npc":
        if scope_room:
            if scope_room != current_rid:
                stored = con.execute(
                    "SELECT body FROM rooms WHERE id=?", (scope_room,)
                ).fetchone()
                if stored and avatar_id in stored["body"]:
                    parsed = json.loads(stored["body"])
                    if _room_state_uses_avatar(parsed, avatar_id):
                        return False
                sec = con.execute(
                    "SELECT body FROM room_sections WHERE room=? AND section='game'",
                    (scope_room,),
                ).fetchone()
                if sec and avatar_id in sec["body"]:
                    parsed_game = json.loads(sec["body"])
                    if any(
                        c.get("avatarId") == avatar_id
                        for c in parsed_game.get("cards", {}).values()
                    ):
                        return False
            if _event_uses_avatar(con, avatar_id, room_id=scope_room):
                return False
    else:
        for rrow in con.execute(
            "SELECT id,body FROM rooms WHERE instr(body,?)>0", (avatar_id,)
        ):
            if rrow["id"] == current_rid:
                continue
            if _room_state_uses_avatar(json.loads(rrow["body"]), avatar_id):
                return False
        ref_rooms = [
            r["room"]
            for r in con.execute(
                "SELECT room FROM room_avatar_refs WHERE avatar_id=?", (avatar_id,)
            )
        ]
        if ref_rooms:
            for rid in ref_rooms:
                if _event_uses_avatar(con, avatar_id, room_id=rid):
                    return False
        elif _event_uses_avatar(con, avatar_id):
            return False
    con.execute("DELETE FROM room_avatar_refs WHERE avatar_id=?", (avatar_id,))
    con.execute("DELETE FROM avatar_assets WHERE id=?", (avatar_id,))
    return True


def set_user_avatar(con, user_id, raw):
    prev = con.execute(
        "SELECT avatar_id FROM users WHERE id=?", (user_id,)
    ).fetchone()
    old_id = (prev["avatar_id"] or None) if prev else None
    aid = _insert_avatar(con, user_id, "user", None, raw)
    con.execute("UPDATE users SET avatar_id=? WHERE id=?", (aid, user_id))
    con.refresh_avatar_rooms(user_id)
    prune_orphan_avatar(con, old_id)
    row = con.execute(
        "SELECT id,name,site_role,avatar_id FROM users WHERE id=?", (user_id,)
    ).fetchone()
    return {
        "user": public_user(row),
        "avatar": avatar_url(aid),
        "avatarId": aid,
    }


def reset_user_avatar(con, user_id):
    prev = con.execute(
        "SELECT avatar_id FROM users WHERE id=?", (user_id,)
    ).fetchone()
    old_id = (prev["avatar_id"] or None) if prev else None
    con.execute("UPDATE users SET avatar_id=NULL WHERE id=?", (user_id,))
    if old_id:
        con.refresh_avatar_rooms(user_id)
    prune_orphan_avatar(con, old_id)
    row = con.execute(
        "SELECT id,name,site_role,avatar_id FROM users WHERE id=?", (user_id,)
    ).fetchone()
    return {
        "user": public_user(row),
        "avatar": None,
        "avatarId": None,
    }


def set_agent_avatar(con, account, raw):
    import agent_accounts

    old_id = (account["avatar_id"] if "avatar_id" in account.keys() else None) or None
    aid = _insert_avatar(con, account["owner"], "agent", None, raw)
    con.execute(
        "UPDATE agent_accounts SET avatar_id=? WHERE id=?", (aid, account["id"])
    )
    con.refresh_avatar_rooms(account["id"], agent=True)
    prune_orphan_avatar(con, old_id)
    updated = agent_accounts.owned(con, account["id"], account["owner"])
    return {
        "agent": agent_accounts.public_agent(con, updated),
        "avatar": avatar_url(aid),
        "avatarId": aid,
    }


def reset_agent_avatar(con, account):
    import agent_accounts

    old_id = (account["avatar_id"] if "avatar_id" in account.keys() else None) or None
    con.execute(
        "UPDATE agent_accounts SET avatar_id=NULL WHERE id=?", (account["id"],)
    )
    if old_id:
        con.refresh_avatar_rooms(account["id"], agent=True)
    prune_orphan_avatar(con, old_id)
    updated = agent_accounts.owned(con, account["id"], account["owner"])
    return {
        "agent": agent_accounts.public_agent(con, updated),
        "avatar": None,
        "avatarId": None,
    }


def set_seat_avatar(con, state, actor_seat, target_sid, raw):
    subject = rooms.target(state, target_sid)
    rooms.allow(rooms.manages(actor_seat, subject), "无权修改该 AI 席位头像")
    rooms.allow(not subject.get("agentId"), "请在大厅 AI 页面管理该 AI 的头像")
    old_id = subject.get("avatarId") or None
    aid = _insert_avatar(con, subject["owner"], "agent", None, raw)
    subject["avatarId"] = aid
    record_room_avatar_ref(con, state["id"], aid)
    prune_orphan_avatar(con, old_id, current_room=state)
    return {
        "seat": subject["id"],
        "avatar": avatar_url(aid),
        "avatarId": aid,
    }


def reset_seat_avatar(con, state, actor_seat, target_sid):
    subject = rooms.target(state, target_sid)
    rooms.allow(rooms.manages(actor_seat, subject), "无权修改该 AI 席位头像")
    rooms.allow(not subject.get("agentId"), "请在大厅 AI 页面管理该 AI 的头像")
    old_id = subject.pop("avatarId", None) or None
    prune_orphan_avatar(con, old_id, current_room=state)
    return {
        "seat": subject["id"],
        "avatar": None,
        "avatarId": None,
    }


def public_npc(entry, *, card_info=None):
    name = (card_info or {}).get("name") or entry["name"]
    aid = (card_info if card_info is not None else entry).get("avatarId") or None
    item = {
        "id": entry["id"],
        "name": name,
        "avatar": avatar_url(aid),
        "avatarId": aid,
        "source": "npc",
    }
    if entry.get("cardId"):
        item["cardId"] = entry["cardId"]
    if entry.get("requiresCards"):
        item["requiresCards"] = True
    if entry.get("moduleId"):
        item["moduleId"] = entry["moduleId"]
    if card_info is not None:
        item["public"] = bool(card_info.get("public", False))
    return item


def build_npc_identities(state, seat):
    """Use the same card visibility as the game panel without loading cold sections."""
    npc_cards = combat_state(state).get("npcCards") or {}
    can_read_hidden = game.can_manage_cards(seat)
    items = []
    linked_cards = set()
    covered_names = set()
    for entry in (state.get("npcs") or {}).values():
        if entry.get("requiresCards") and not can_read_hidden:
            continue
        cid = entry.get("cardId")
        card_info = npc_cards.get(cid) if cid else None
        if cid and not can_read_hidden and (not card_info or card_info.get("hidden", True)):
            continue
        item = public_npc(entry, card_info=card_info)
        items.append(item)
        if cid and cid in npc_cards:
            linked_cards.add(cid)
        covered_names.add(item["name"])
    for cid, info in npc_cards.items():
        if cid in linked_cards or (not can_read_hidden and info.get("hidden", True)):
            continue
        aid = info.get("avatarId") or None
        items.append(
            {
                "id": f"card:{cid}",
                "name": info["name"],
                "avatar": avatar_url(aid),
                "avatarId": aid,
                "source": "card",
                "cardId": cid,
                "public": bool(info.get("public", False)),
            }
        )
        covered_names.add(info["name"])
    for alias in npc_aliases(state):
        if alias in covered_names:
            continue
        covered_names.add(alias)
        items.append(
            {
                "id": f"module:{alias}",
                "name": alias,
                "avatar": None,
                "avatarId": None,
                "source": "module",
            }
        )
    return items


def proxy_portrait(state, seat, game_state, requested=None):
    """Resolve a controlled unit by its card, or a standalone identity for an unlinked unit."""
    proxy = game_state["proxySpeaker"]
    cid = proxy.get("card")
    if cid:
        info = game_state.get("npcCards", {}).get(cid)
        if not info or (info.get("hidden", True) and not game.can_manage_cards(seat)):
            rooms.allow(not requested, "无权以该单位发言")
            return None, None
        if requested and requested not in (cid, f"card:{cid}"):
            entry = (state.get("npcs") or {}).get(requested)
            rooms.allow(entry and entry.get("cardId") == cid, "无权以该单位发言")
        return info.get("avatarId"), requested or f"card:{cid}"
    if not (rooms.can(seat, "npc") or rooms.can(seat, "combat")):
        rooms.allow(not requested, "无权以该单位发言")
        return None, None
    for entry in (state.get("npcs") or {}).values():
        if (
            not entry.get("cardId")
            and not entry.get("requiresCards")
            and entry["name"] == proxy["name"]
            and (not requested or requested == entry["id"])
        ):
            return entry.get("avatarId"), entry["id"]
    rooms.allow(not requested, "无权以该单位发言")
    return None, None


def require_card_management(seat, entry, card_id=None):
    if card_id or entry.get("cardId") or entry.get("requiresCards"):
        rooms.allow(game.can_manage_cards(seat), "修改关联角色卡的 NPC 需要角色卡管理权限")


def _editable_npc(state, actor_seat, npc_id):
    rooms.allow(
        not state.get("archived") and state.get("kind") != "lounge",
        "当前只开放场外交流和档案查阅",
    )
    rooms.allow(
        rooms.can(actor_seat, "npc") or rooms.can(actor_seat, "combat"),
        "需要主持或 NPC 权限才能修改 NPC 头像",
    )
    entry = (state.get("npcs") or {}).get(npc_id)
    if entry is None:
        raise LookupError("NPC 身份不存在")
    require_card_management(actor_seat, entry)
    return entry


def set_npc_avatar(con, state, actor_seat, npc_id, raw):
    entry = _editable_npc(state, actor_seat, npc_id)
    cid = entry.get("cardId")
    if cid:
        result = set_card_avatar(con, state, actor_seat, cid, raw)
        aid = result["avatarId"]
        info = state["game"]["cards"][cid]
    else:
        old_id = entry.get("avatarId")
        aid = _insert_avatar(con, actor_seat["owner"], "npc", state["id"], raw)
        entry["avatarId"] = aid
        prune_orphan_avatar(con, old_id, current_room=state)
        info = None
    return {
        "npc": public_npc(entry, card_info=info),
        "avatar": avatar_url(aid),
        "avatarId": aid,
    }


def reset_npc_avatar(con, state, actor_seat, npc_id):
    entry = _editable_npc(state, actor_seat, npc_id)
    cid = entry.get("cardId")
    if cid:
        reset_card_avatar(con, state, actor_seat, cid)
        info = state["game"]["cards"][cid]
    else:
        old_id = entry.pop("avatarId", None)
        prune_orphan_avatar(con, old_id, current_room=state)
        info = None
    return {
        "npc": public_npc(entry, card_info=info),
        "avatar": None,
        "avatarId": None,
    }


def set_card_avatar(con, state, actor_seat, card_id, raw):
    rooms.allow(
        not state.get("archived") and state.get("kind") != "lounge",
        "当前只开放场外交流和档案查阅",
    )
    rooms.allow(game.can_manage_cards(actor_seat), "需要角色卡管理权限才能修改 NPC 头像")
    cards = state.get("game", {}).get("cards", {}) if "game" in state else {}
    card = cards.get(str(card_id))
    if card is None:
        raise LookupError("角色卡不存在")
    if not card.get("npc"):
        raise ValueError("玩家角色卡使用对应席位头像，仅 NPC 角色卡可单独设置头像")
    old_id = card.get("avatarId") or None
    aid = _insert_avatar(con, actor_seat["owner"], "npc", state["id"], raw)
    card["avatarId"] = aid
    prune_orphan_avatar(con, old_id, current_room=state)
    return {
        "card": card["id"],
        "avatar": avatar_url(aid),
        "avatarId": aid,
    }


def reset_card_avatar(con, state, actor_seat, card_id):
    rooms.allow(
        not state.get("archived") and state.get("kind") != "lounge",
        "当前只开放场外交流和档案查阅",
    )
    rooms.allow(game.can_manage_cards(actor_seat), "需要角色卡管理权限才能修改 NPC 头像")
    cards = state.get("game", {}).get("cards", {}) if "game" in state else {}
    card = cards.get(str(card_id))
    if card is None:
        raise LookupError("角色卡不存在")
    if not card.get("npc"):
        raise ValueError("玩家角色卡使用对应席位头像，仅 NPC 角色卡可单独设置头像")
    old_id = card.pop("avatarId", None) or None
    prune_orphan_avatar(con, old_id, current_room=state)
    return {
        "card": card["id"],
        "avatar": None,
        "avatarId": None,
    }


def seat_avatars(con, state):
    """Hydrate all seat avatars in at most 2 batched SQL queries."""
    seats = state.get("seats") or {}
    human_users = sorted(
        {s["owner"] for s in seats.values() if rooms.human(s) and s.get("owner")}
    )
    agent_ids = sorted(
        {
            s["agentId"]
            for s in seats.values()
            if not rooms.human(s) and s.get("agentId")
        }
    )
    user_map = {}
    if human_users:
        placeholders = ",".join("?" for _ in human_users)
        for row in con.execute(
            f"SELECT id,avatar_id FROM users WHERE id IN ({placeholders})",
            human_users,
        ):
            user_map[row["id"]] = row["avatar_id"] or None
    agent_map = {}
    if agent_ids:
        placeholders = ",".join("?" for _ in agent_ids)
        for row in con.execute(
            f"SELECT id,avatar_id FROM agent_accounts WHERE id IN ({placeholders})",
            agent_ids,
        ):
            agent_map[row["id"]] = row["avatar_id"] or None
    result = {}
    for sid, seat in seats.items():
        if rooms.human(seat):
            result[sid] = user_map.get(seat.get("owner"))
        elif seat.get("agentId"):
            result[sid] = agent_map.get(seat["agentId"])
        else:
            result[sid] = seat.get("avatarId") or None
    return result


def resolve_seat_avatar_id(con, seat):
    if rooms.human(seat):
        owner = seat.get("owner")
        if not owner:
            return None
        row = con.execute("SELECT avatar_id FROM users WHERE id=?", (owner,)).fetchone()
        return (row["avatar_id"] or None) if row else None
    aid = seat.get("agentId")
    if aid:
        row = con.execute(
            "SELECT avatar_id FROM agent_accounts WHERE id=?", (aid,)
        ).fetchone()
        return (row["avatar_id"] or None) if row else None
    return seat.get("avatarId") or None


def _seat_saw_avatar_in_events(con, state, seat, avatar_id):
    target = avatar_url(avatar_id)
    for row in con.execute(
        "SELECT id,body FROM events WHERE room=? AND instr(body,?)>0",
        (state["id"], target),
    ):
        event = rooms.event_from_row(row)
        if (
            event.get("avatar") == target
            and not event.get("hidden")
            and rooms.visible(state, seat, event)
        ):
            return True
    return False


def _visible_npc_avatar(state, seat, avatar_id):
    cards = combat_state(state).get("npcCards") or {}
    if any(
        info.get("avatarId") == avatar_id
        and (game.can_manage_cards(seat) or not info.get("hidden", True))
        for info in cards.values()
    ):
        return True
    return (rooms.can(seat, "npc") or rooms.can(seat, "combat")) and any(
        item.get("avatarId") == avatar_id for item in build_npc_identities(state, seat)
    )


def read_avatar(con, user_id, avatar_id):
    if not isinstance(avatar_id, str) or not _ID_RE.fullmatch(avatar_id):
        raise LookupError("头像不存在")
    row = con.execute(
        """SELECT id,owner_user,scope,scope_room,mime,sha256,body
           FROM avatar_assets WHERE id=?""",
        (avatar_id,),
    ).fetchone()
    if row is None:
        raise LookupError("头像不存在")
    scope = row["scope"]
    authorized = False
    if scope == "npc":
        rid = row["scope_room"]
        if rid:
            member = con.execute(
                "SELECT seat FROM members WHERE room=? AND user=?", (rid, user_id)
            ).fetchone()
            if member is not None:
                state = load_room(con, rid)
                seat = state["seats"].get(member["seat"])
                authorized = seat and (
                    _visible_npc_avatar(state, seat, avatar_id)
                    or _seat_saw_avatar_in_events(con, state, seat, avatar_id)
                )
    else:
        if row["owner_user"] and row["owner_user"] == user_id:
            authorized = True
        elif (
            con.execute(
                """SELECT 1 FROM room_avatar_refs r
                   JOIN members m ON m.room=r.room
                   WHERE r.avatar_id=? AND m.user=? AND r.exposed=1 LIMIT 1""",
                (avatar_id, user_id),
            ).fetchone()
            is not None
        ):
            authorized = True
        elif scope == "user" and row["owner_user"]:
            authorized = (
                con.execute(
                    """SELECT 1 FROM users u
                       JOIN members m1 ON m1.user=u.id
                       JOIN members m2 ON m2.room=m1.room
                       WHERE u.id=? AND u.avatar_id=? AND m2.user=? LIMIT 1""",
                    (row["owner_user"], avatar_id, user_id),
                ).fetchone()
                is not None
            )
        elif scope == "agent":
            authorized = (
                con.execute(
                    """SELECT 1 FROM agent_accounts a
                       JOIN agent_seats s ON s.agent=a.id
                       JOIN members m ON m.room=s.room
                       WHERE a.avatar_id=? AND m.user=? LIMIT 1""",
                    (avatar_id, user_id),
                ).fetchone()
                is not None
            )
    if not authorized:
        raise LookupError("头像不存在")
    return row["body"], row["mime"], f"avatar-{row['sha256']}"


def can_manage_shared_background(state, seat):
    return bool(
        rooms.human(seat)
        and not state.get("archived")
        and state.get("kind") != "lounge"
        and (
            seat["role"] == "kp"
            or rooms.can(seat, "scenes")
            or rooms.can(seat, "map")
        )
    )


def project_background(con, state, seat):
    rid = state["id"]
    rows = con.execute(
        "SELECT user_id,mode,asset_id FROM room_backgrounds WHERE room=? AND user_id IN ('',?)",
        (rid, seat["owner"]),
    ).fetchall()
    shared_row = next((r for r in rows if r["user_id"] == ""), None)
    personal_row = next((r for r in rows if r["user_id"] == seat["owner"]), None)
    shared_asset = (
        shared_row["asset_id"]
        if shared_row and shared_row["mode"] == "custom" and shared_row["asset_id"]
        else None
    )
    shared_url = background_asset_url(rid, shared_asset)
    p_mode = personal_row["mode"] if personal_row else "inherit"
    p_asset = (
        personal_row["asset_id"]
        if personal_row and p_mode == "custom" and personal_row["asset_id"]
        else None
    )
    p_url = background_asset_url(rid, p_asset)
    if p_mode == "custom" and p_asset:
        effective = {"url": p_url, "source": "personal", "assetId": p_asset}
    elif p_mode == "none":
        effective = {"url": None, "source": "default", "assetId": None}
    elif shared_asset:
        effective = {"url": shared_url, "source": "room", "assetId": shared_asset}
    else:
        effective = {"url": None, "source": "default", "assetId": None}
    return {
        "effective": effective,
        "personal": {"mode": p_mode, "url": p_url, "assetId": p_asset},
        "shared": {"url": shared_url, "assetId": shared_asset},
        "canManageShared": can_manage_shared_background(state, seat),
    }


def set_background(con, state, seat, raw, *, scope="personal"):
    rooms.allow(rooms.human(seat), "只有人类成员可以设置桌面背景")
    if scope not in ("personal", "room"):
        raise ValueError("背景作用范围无效")
    rid = state["id"]
    if scope == "room":
        rooms.allow(
            not state.get("archived") and state.get("kind") != "lounge",
            "当前房间不可设置全团共享桌面背景",
        )
        rooms.allow(
            seat["role"] == "kp"
            or rooms.can(seat, "scenes")
            or rooms.can(seat, "map"),
            "需要主持或场景权限才能设置全团共享桌面背景",
        )
        owner_key = ""
    else:
        owner_key = seat["owner"]
    img = validate_image(
        raw, max_bytes=MAX_BACKGROUND_BYTES, max_dim=None, make_thumb=False
    )
    asset_id = uid()
    now_ms = int(time.time() * 1000)
    con.execute(
        """INSERT INTO background_assets(
               id,room,owner_user,mime,width,height,size,sha256,body,created_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            asset_id,
            rid,
            owner_key,
            img["mime"],
            img["width"],
            img["height"],
            img["size"],
            img["sha256"],
            img["body"],
            now_ms,
        ),
    )
    con.execute(
        "DELETE FROM background_assets WHERE room=? AND owner_user=? AND id<>?",
        (rid, owner_key, asset_id),
    )
    con.execute(
        """INSERT INTO room_backgrounds(room,user_id,mode,asset_id,updated_at)
           VALUES(?,?,'custom',?,?)
           ON CONFLICT(room,user_id) DO UPDATE SET
             mode='custom',asset_id=excluded.asset_id,updated_at=excluded.updated_at""",
        (rid, owner_key, asset_id, now_ms),
    )
    return {"desktopBackground": project_background(con, state, seat)}, scope == "room"


def reset_background(con, state, seat, *, scope="personal", mode="inherit"):
    rooms.allow(rooms.human(seat), "只有人类成员可以修改桌面背景")
    if scope not in ("personal", "room"):
        raise ValueError("背景作用范围无效")
    rid = state["id"]
    if scope == "room":
        rooms.allow(
            not state.get("archived") and state.get("kind") != "lounge",
            "当前房间不可修改全团共享桌面背景",
        )
        rooms.allow(
            seat["role"] == "kp"
            or rooms.can(seat, "scenes")
            or rooms.can(seat, "map"),
            "需要主持或场景权限才能重置全团共享桌面背景",
        )
        con.execute("DELETE FROM room_backgrounds WHERE room=? AND user_id=''", (rid,))
        con.execute("DELETE FROM background_assets WHERE room=? AND owner_user=''", (rid,))
        return {"desktopBackground": project_background(con, state, seat)}, True
    if mode not in ("inherit", "none"):
        raise ValueError("个人背景模式无效")
    con.execute(
        "DELETE FROM background_assets WHERE room=? AND owner_user=?",
        (rid, seat["owner"]),
    )
    if mode == "inherit":
        con.execute(
            "DELETE FROM room_backgrounds WHERE room=? AND user_id=?",
            (rid, seat["owner"]),
        )
    else:
        now_ms = int(time.time() * 1000)
        con.execute(
            """INSERT INTO room_backgrounds(room,user_id,mode,asset_id,updated_at)
               VALUES(?,?,'none',NULL,?)
               ON CONFLICT(room,user_id) DO UPDATE SET
                 mode='none',asset_id=NULL,updated_at=excluded.updated_at""",
            (rid, seat["owner"], now_ms),
        )
    return {"desktopBackground": project_background(con, state, seat)}, False


def read_background_asset(con, rid, user_id, asset_id):
    if not isinstance(asset_id, str) or not _ID_RE.fullmatch(asset_id):
        raise LookupError("背景资源不存在")
    row = con.execute(
        "SELECT owner_user,mime,sha256,body FROM background_assets WHERE id=? AND room=?",
        (asset_id, rid),
    ).fetchone()
    if row is None:
        raise LookupError("背景资源不存在")
    if row["owner_user"] and row["owner_user"] != user_id:
        raise LookupError("背景资源不存在")
    return row["body"], row["mime"], f"bg-{row['sha256']}"


def preview_owned(con, user_id):
    """Return integer counts and a private fingerprint without exposing URLs or names."""
    avatars = [
        row["id"]
        for row in con.execute(
            """SELECT id FROM avatar_assets
               WHERE owner_user=? AND scope IN ('user','agent') ORDER BY id""",
            (user_id,),
        )
    ]
    backgrounds = [
        tuple(row)
        for row in con.execute(
            """SELECT room,mode,asset_id,updated_at FROM room_backgrounds
               WHERE user_id=? ORDER BY room""",
            (user_id,),
        )
    ]
    bg_assets = [
        row["id"]
        for row in con.execute(
            "SELECT id FROM background_assets WHERE owner_user=? ORDER BY id",
            (user_id,),
        )
    ]
    return (
        {"avatars": len(avatars), "backgrounds": len(backgrounds)},
        {"avatars": avatars, "backgrounds": backgrounds, "bgAssets": bg_assets},
    )


def delete_owned(con, user_id, removed_seats=()):
    """Remove all user-owned private media while preserving shared campaign history."""
    con.execute(
        """DELETE FROM room_avatar_refs
           WHERE avatar_id IN (
               SELECT id FROM avatar_assets WHERE owner_user=? AND scope IN ('user','agent')
           )""",
        (user_id,),
    )
    deleted_avatars = con.execute(
        "DELETE FROM avatar_assets WHERE owner_user=? AND scope IN ('user','agent')",
        (user_id,),
    ).rowcount
    # Shared campaign NPC avatars survive without retaining the deleted user's ID.
    con.execute(
        "UPDATE avatar_assets SET owner_user='' WHERE owner_user=? AND scope='npc'",
        (user_id,),
    )
    deleted_backgrounds = con.execute(
        "DELETE FROM room_backgrounds WHERE user_id=?", (user_id,)
    ).rowcount
    con.execute("DELETE FROM background_assets WHERE owner_user=?", (user_id,))
    # Drop unsent staged uploads; preserve bound chat images with uploader anonymized.
    con.execute(
        "DELETE FROM room_attachments WHERE event_id IS NULL AND uploader_user=?",
        (user_id,),
    )
    con.execute(
        """UPDATE room_attachments SET uploader_user='',uploader_seat='',request_id=NULL
           WHERE event_id IS NOT NULL AND uploader_user=?""",
        (user_id,),
    )
    for rid, sid in removed_seats:
        con.execute(
            "DELETE FROM room_attachments WHERE room=? AND uploader_seat=? AND event_id IS NULL",
            (rid, sid),
        )
        con.execute(
            """UPDATE room_attachments SET uploader_seat='',request_id=NULL
               WHERE room=? AND uploader_seat=? AND event_id IS NOT NULL""",
            (rid, sid),
        )
    return {"avatars": deleted_avatars, "backgrounds": deleted_backgrounds}
