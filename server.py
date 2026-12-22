"""BYOH room server. Run 'python server.py' then open the printed address."""

import argparse
import asyncio
import base64
import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import re
import time
from functools import lru_cache
from os import PathLike
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import admin
import agent_accounts
import campaign_library
import character_library
import helpers
import media
import room as rooms
import scenes
import scheduler
import tactical_assets
from async_http import MAX_REQUEST_BODY, WORKERS, AsyncHTTPServer, Response
from runtime_bus import AppRuntime, PollTarget
from storage import (
    Database,
    active_user,
    after_commit,
    digest,
    encode,
    load_room,
    load_map_image,
    platform_settings,
    public_user,
    save,
)


WEB = Path(__file__).resolve().parent / "web"
PUBLIC_FILES = frozenset(
    {
        "agents.js",
        "helpers.js",
        "helpers.css",
        "library.js",
        "mentions.js",
        "host-wake.js",
        "seat-permissions.js",
        "card-review.js",
        "table-alerts.css",
        "library.css",
        "character-vault.js",
        "character-vault-ui.js",
        "character-vault.css",
        "media-shared.js",
        "media-ui.js",
        "media-shared.css",
    }
)
ADMIN_FILES = {
    "/admin": "admin.html",
    "/admin/": "admin.html",
    "/admin.js": "admin.js",
    "/admin.css": "admin.css",
}
LEGACY_UI_PATHS = frozenset({
    "/index.html", "/v2", "/v2/", "/v2/index.html", "/v3", "/v3/", "/v3/index.html",
})
UI_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
ROOM_ROUTE = re.compile(
    r"/api/rooms/([0-9a-f]+)(?:/("
    r"action|export|card-import/preview|maps/[^/]+|audio/[0-9a-f]{64}|"
    r"attachments(?:/[0-9a-f]{24}(?:/discard)?)?|"
    r"seats/[0-9a-f]{24}/avatar(?:/delete)?|"
    r"npcs/[0-9a-f]{24}/avatar(?:/delete)?|"
    r"cards/[^/]+/avatar(?:/delete)?|"
    r"background(?:/reset|/assets/[0-9a-f]{24})?"
    r"))?"
)
AVATAR_GET_ROUTE = re.compile(r"/api/avatars/([0-9a-f]{24})")
AGENT_AVATAR_ROUTE = re.compile(r"/api/agents/([0-9a-f]{24})/avatar(?:/(delete))?")
UPLOAD_POST_ROUTE = re.compile(
    r"/api/(?:me/avatar|agents/[0-9a-f]{24}/avatar|"
    r"rooms/[0-9a-f]+/(?:attachments|background|"
    r"(?:seats/[0-9a-f]{24}|npcs/[0-9a-f]{24}|cards/[^/]+)/avatar))"
)
UPLOAD_CONTENT_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif", "application/octet-stream"}
)
CHARACTER_ROUTE = re.compile(
    r"/api/characters(?:/(parse)|/([0-9a-f]{24})(?:/(duplicate|delete))?)?"
)
LIBRARY_ROUTE = re.compile(r"/api/rooms/([0-9a-f]{24})/library(?:/(import|update|delete|query))?")
TACTICAL_ART_ROUTE = re.compile(
    r"/api/rooms/([0-9a-f]{24})/tactical-(?:assets(?:/([0-9a-f]{24})(/delete)?)?|backgrounds/([0-9a-f]{32}))"
)
ADMIN_ACCOUNT = re.compile(r"/api/admin/users/([0-9a-f]{24})(?:/(password|sessions|delete))?")
FAIL_STAGES = frozenset(
    {"wake", "generate", "parse", "policy", "submit", "media", "unknown"}
)


def _env_bool(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def parse_trusted_proxies(value):
    if not value:
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in value if str(part).strip()]
    networks = []
    for item in items:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise ValueError(f"无效的可信代理地址：{item}") from exc
    return tuple(networks)


def _origin_matches_host(origin, host, *, secure_cookie=False):
    if not host or any(ch in host for ch in "/?#@ \t\r\n"):
        return False
    try:
        parsed = urlsplit(origin)
        allowed_schemes = ("https",) if secure_cookie else ("http", "https")
        if (
            parsed.scheme not in allowed_schemes
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return False
        default_port = 443 if parsed.scheme == "https" else 80
        origin_host = parsed.hostname.lower()
        origin_port = parsed.port or default_port
        host_parsed = urlsplit(f"{parsed.scheme}://{host.strip()}")
        if (
            not host_parsed.hostname
            or host_parsed.path
            or host_parsed.query
            or host_parsed.fragment
            or host_parsed.username is not None
            or host_parsed.password is not None
        ):
            return False
        host_name = host_parsed.hostname.lower()
        host_port = host_parsed.port or default_port
        return origin_host == host_name and origin_port == host_port
    except ValueError:
        return False


def _etag_matches(header_value, etag):
    if not header_value or not etag:
        return False
    for candidate in header_value.split(","):
        tag = candidate.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:].strip()
        if tag == etag:
            return True
    return False


def _ui_redirect(path, query):
    # Keep unrelated parameters byte-for-byte. A redirect without a fragment
    # inherits the caller's #room, #cards or #agents deep link.
    clean = "&".join(part for part in query.split("&") if unquote(part.partition("=")[0]) != "ui")
    if path in LEGACY_UI_PATHS or query != clean:
        target = "/admin" if path in ("/admin", "/admin/") else "/"
        return target + ("?" + clean if clean and "\r" not in clean and "\n" not in clean else "")
    return None


def _resolve_ui_asset(sub):
    if "\\" in sub or "\x00" in sub or sub.startswith("/") or "//" in sub:
        raise LookupError()
    parts = sub.split("/")
    if any(not part or part in (".", "..") or part.startswith(".") for part in parts):
        raise LookupError()
    mime = UI_MIME_TYPES.get(Path(sub).suffix.lower())
    if not mime:
        raise LookupError()
    root = (WEB / "v3").resolve()
    if not root.is_dir():
        raise LookupError()
    file = (root / sub).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        raise LookupError()
    return file, mime


@lru_cache(maxsize=1)
def helper_download():
    root = Path(__file__).resolve().parent
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(ZipInfo("__main__.py"),
                         b"from loreport_cli.helper import main\nraise SystemExit(main())\n")
        for module in ("__init__", "errors", "transport", "helper", "encounter"):
            path = f"loreport_cli/{module}.py"
            archive.writestr(ZipInfo(path), (root / path).read_bytes(), compress_type=ZIP_DEFLATED)
        # The opt-in local drafting command reuses the same isolated model
        # transport as a seat. The helper still has only its scoped credential.
        for module in ("__init__", "client", "media", "wake_transports", "player_cards",
                       "encounter_guide", "story", "story_digest", "turn_context", "persona", "persona_files"):
            path = f"bridge/{module}.py"
            archive.writestr(ZipInfo(path), (root / path).read_bytes(), compress_type=ZIP_DEFLATED)
    return stream.getvalue()


@lru_cache(maxsize=1)
def agent_download():
    """Build the public, credential-free client from the deployed release."""
    root = Path(__file__).resolve().parent
    files = {
        "__main__.py": b"from bridge.agent_setup import main\nraise SystemExit(main())\n",
        "integrations/__init__.py": b"",
    }
    for name in (
        "bridge/__init__.py",
        "bridge/agent_setup.py",
        "bridge/portable.py",
        "bridge/wake.py",
        "bridge/wake_transports.py",
        "bridge/turn_context.py",
        "bridge/encounter_guide.py",
        "bridge/player_cards.py",
        "bridge/story.py",
        "bridge/story_digest.py",
        "bridge/persona.py",
        "bridge/persona_files.py",
        "bridge/dsh.py",
        "bridge/login.py",
        "bridge/device.py",
        "bridge/vault.py",
        "bridge/deepseek_qq.py",
        "bridge/qq_install.py",
        "bridge/client.py",
        "bridge/media.py",
        "integrations/mcp_stdio.py",
        "integrations/deepseek_qq/host.mjs",
        "integrations/deepseek_qq/qq-bridge.patch",
    ):
        files[name] = (root / name).read_bytes()
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in files.items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    package = stream.getvalue()
    return package, {
        "package": "/agent/byoh-agent.pyz",
        "sha256": hashlib.sha256(package).hexdigest(),
        "python": ">=3.11",
    }


def _bridge_event(event, media_capable):
    """Adapt a detached public event, never the stored message or receipt."""
    event.pop("avatar", None)
    attachments = event.get("attachments")
    if attachments and not media_capable:
        notice = f"【含 {len(attachments)} 张图片，旧版未接收图像。请升级桥接及配套客户端后重试，勿猜测图中内容。】"
        event["text"] = notice + event.get("text", "")


class LoginNeeded(Exception):
    pass


class PairingChanged(Exception):
    pass


def bridge_identity(state, seat, *, include_fresh=False):
    identity = {
        "room": state["id"],
        "seat": seat["id"],
        "owner": seat["owner"],
        "persona": seat["persona"],
        "admin": seat["admin"],
    }
    if include_fresh:
        generation = seat.get("generation")
        identity["fresh"] = type(generation) is int and generation == 0
    return identity


class App:
    def __init__(self, db, runtime=None):
        self.db = db
        self.runtime = AppRuntime() if runtime is None else runtime
        self.db.bind_runtime(self.runtime.rooms)
        self.db.add_room_listener(self.runtime.bus.room_changed)

    def throttle(self, ip):
        self.runtime.throttle(ip)

    def session(self, con, token, required=True):
        row = con.execute(
            """SELECT u.id,u.name,u.site_role,u.avatar_id,s.expires FROM users u JOIN sessions s ON u.id=s.user
               WHERE s.key=? AND s.expires>? AND u.disabled=0 AND u.reset_required=0""",
            (digest(token), time.time()),
        ).fetchone()
        if not row and required:
            raise LoginNeeded()
        return row

    def user(self, con, token, required=True):
        row = self.session(con, token, required)
        return public_user(row) if row else None

    def poll_target(self, room, token):
        need_maintain = False
        with self.db.transaction() as con:
            if room is None:
                # The lease check applies the same owner, assignment and archive
                # rules used to project bridge state.
                state, seat = self.key(con, token, "lease")
                if scheduler.needs_clean(state):
                    need_maintain = True
                else:
                    key = con.execute(
                        "SELECT expires FROM keys WHERE key=?", (digest(token),)
                    ).fetchone()
                    expires = key["expires"]
                    job_exp = scheduler.next_expiry(state)
                    if job_exp is not None:
                        expires = min(expires, job_exp)
                    return PollTarget(
                        state["id"],
                        seat["id"],
                        tuple(dict.fromkeys((seat["owner"], seat["admin"]))),
                        digest(token),
                        True,
                        state["revision"],
                        expires,
                    )
            else:
                session = self.session(con, token)
                row = con.execute(
                    """SELECT m.seat,r.revision FROM members m JOIN rooms r ON r.id=m.room
                       WHERE m.room=? AND m.user=?""",
                    (room, session["id"]),
                ).fetchone()
                rooms.allow(row, "尚未加入房间")
                return PollTarget(
                    room,
                    row["seat"],
                    (session["id"],),
                    digest(token),
                    False,
                    row["revision"],
                    session["expires"],
                )
        if need_maintain:
            with self.db.transaction(True) as con:
                state, seat = self.key(con, token, "lease")
                if scheduler.maintain(state):
                    save(con, state)
                key = con.execute(
                    "SELECT expires FROM keys WHERE key=?", (digest(token),)
                ).fetchone()
                expires = key["expires"]
                job_exp = scheduler.next_expiry(state)
                if job_exp is not None:
                    expires = min(expires, job_exp)
                return PollTarget(
                    state["id"],
                    seat["id"],
                    tuple(dict.fromkeys((seat["owner"], seat["admin"]))),
                    digest(token),
                    True,
                    state["revision"],
                    expires,
                )

    def seat(self, con, room, user):
        row = con.execute(
            "SELECT seat FROM members WHERE room=? AND user=?", (room["id"], user["id"])
        ).fetchone()
        rooms.allow(row, "该账号尚未加入房间")
        return room["seats"][row["seat"]]

    def key(self, con, token, kind):
        row = con.execute(
            """SELECT room,seat,type FROM keys WHERE key=? AND expires>?
               AND (type=? OR (type='agent_lease' AND ?='lease'))""",
            (digest(token), time.time(), kind, kind),
        ).fetchone()
        if not row:
            raise LoginNeeded()
        return self._key_target(con, row)

    def _key_target(self, con, row):
        room = load_room(con, row["room"])
        seat = room["seats"][row["seat"]]
        if not active_user(con, seat["owner"]) or not active_user(con, seat["admin"]):
            raise LoginNeeded()
        if row["type"] == "agent_lease":
            if not agent_accounts.valid_lease(con, room, seat):
                raise LoginNeeded()
        elif seat.get("agentId"):
            raise LoginNeeded()
        admin.require_room_open(con, room["id"])
        return room, seat

    @staticmethod
    def library_proof(lease_hash, room, seat, job, version, access):
        # A verifier can only ask whether this exact cached turn is still current.
        scope = encode(["library-current-v1", room, seat, job, version, access])
        return hmac.digest(lease_hash.encode(), scope.encode(), "sha256").hex()

    @staticmethod
    def history_version(state, seat, job):
        if (job and job.get("channel") == "ic" and seat.get("role") == "kp"
                and seat.get("kind") == "ai" and state.get("kind") != "lounge"
                and not state.get("archived") and not state["settings"].get("frozen")):
            return "history:" + str(state.get("storyRevision", 0))

    @staticmethod
    def player_card_version(state, seat, job, view):
        """Bind a player's outstanding IC turn only to that seat's own approved cards."""
        if not (job and job.get("channel") == "ic" and seat.get("role") == "pl"
                and seat.get("kind") == "ai" and state.get("kind", "campaign") == "campaign"
                and not state.get("archived") and not state["settings"].get("frozen")):
            return None
        sheets = [
            rooms.game.card_snapshot_digest(dict(card, archive=card["archiveVersion"]))
            for card in view["game"]["cards"]
            if card.get("seat") == seat["id"] and card.get("npc") is False and "archiveVersion" in card
        ]
        if sheets:
            return "cards:" + digest(encode(sorted(sheets)))

    def library_current(self, con, data):
        if not all(isinstance(data.get(k), str) and 0 < len(data[k]) <= 100
                   for k in ("room", "seat", "job", "version", "proof")):
            return False
        access = data.get("accessRevision")
        if type(access) is not int or not re.fullmatch("[0-9a-f]{64}", data["proof"]):
            return False
        for row in con.execute(
            """SELECT key,room,seat,type FROM keys WHERE room=? AND seat=?
               AND type IN ('lease','agent_lease') AND expires>?""",
            (data["room"], data["seat"], time.time()),
        ):
            proof = self.library_proof(row["key"], row["room"], row["seat"], data["job"],
                                       data["version"], access)
            if hmac.compare_digest(proof, data["proof"]):
                state, seat = self._key_target(con, row)
                if data["version"].startswith(("history:", "cards:")):
                    job = next((j for j in self.jobs(con, state, seat) if j["id"] == data["job"]), None)
                    if not job or state.get("accessRevision", 0) != access:
                        return False
                    if data["version"].startswith("cards:"):
                        view = rooms.campaign_projection(con, state, seat)
                        return data["version"] == self.player_card_version(state, seat, job, view)
                    return data["version"] == self.history_version(state, seat, job)
                campaign_library.check_turn(self, con, state, seat, data["job"], access, data["version"])
                return True
        return False

    @staticmethod
    def _host_input(item, ref, job):
        # The bridge replies in IC. Revalidate the real event before mapping
        # a public dice result to IC, keeping its original ID and version.
        if (item.get("kind") != "human" or item.get("seat") != ref.get("seat")
                or item.get("audience") is not None or item.get("acl")
                or item.get("channel") != ref.get("channel")):
            return False
        if item["channel"] == "system" and job.get("combatHost"):
            item.update(channel="ic", combatRoll=True)
        return item["channel"] == "ic"

    def jobs(self, con, state, seat, *, media_capable=True):
        result = []
        for job in scheduler.jobs(state, seat["id"]):
            original = job.get("event", {})
            if isinstance(original.get("id"), int):
                row = con.execute(
                    "SELECT id,body FROM events WHERE room=? AND id=?",
                    (state["id"], original["id"]),
                ).fetchone()
                if row is None:
                    continue
                event = rooms.event_from_row(row)
                if (
                    event["hidden"]
                    or not rooms.visible(state, seat, event)
                    or event["version"] != original.get("version", 1)
                ):
                    continue
                if "hostBatch" in job and not self._host_input(event, original, job):
                    continue
                projected = rooms.public_event(event)
                _bridge_event(projected, media_capable)
                job = dict(job, event=projected, text=projected["text"])
                work = state["scheduler"]["jobs"][job["id"]]
                if work.get("templateCleanup") and not work.get("hasActions"):
                    import encounters

                    target = encounters.cleanup_order(state, seat, event)
                    if target == work["templateCleanup"]:
                        job["templateCleanup"] = target
                if "hostBatch" in job:
                    # Keep the persisted queue small. Revalidate every prior
                    # speaker against the same room and revision as the trigger.
                    prior = []
                    for ref in job["hostBatch"]:
                        row = con.execute(
                            "SELECT id,body FROM events WHERE room=? AND id=?",
                            (state["id"], ref["id"]),
                        ).fetchone()
                        if row is None:
                            break
                        item = rooms.event_from_row(row)
                        if (item["hidden"] or item["version"] != ref["version"]
                                or not rooms.visible(state, seat, item) or not self._host_input(item, ref, job)):
                            break
                        prior.append({k: item[k] for k in (
                            "id", "seat", "name", "identity", "portrayal", "channel", "kind", "text", "combatRoll"
                        ) if k in item})
                    if len(prior) != len(job["hostBatch"]):
                        continue
                    job["hostBatch"] = prior
            result.append(job)
        return result

    def bridge_connect(self, con, command, body):
        state, seat = self.key(
            con, rooms.string(body.get("credential"), "凭证", 160), "credential"
        )
        identify = command == "identify"
        identity = bridge_identity(state, seat, include_fresh=identify)
        if identify:
            return identity
        manifest = body.get("manifest")
        ok = isinstance(manifest, dict) and all(
            manifest.get(k) == identity[k] for k in ("room", "seat", "persona", "owner")
        )
        if not ok:
            live = con.execute(
                "SELECT 1 FROM keys WHERE room=? AND seat=? AND type='lease' AND expires>?",
                (state["id"], seat["id"], time.time()),
            ).fetchone()
            if not live:
                seat["status"] = "handover"
                save(con, state)
            return dict(identity, state="handover")
        con.execute(
            "DELETE FROM keys WHERE room=? AND seat=? AND type='lease'",
            (state["id"], seat["id"]),
        )
        seat["generation"] += 1
        seat["status"] = "online" if ok else "handover"
        if ok:
            rooms.seen(con, state, seat)
            runtime = getattr(con, "runtime", None)
            if runtime:
                runtime.save_seat_health(state["id"], seat["id"], "ok")
        save(con, state)
        return dict(
            identity, lease=rooms.issue_key(con, state, seat, "lease"), state="ready"
        )

    def action(self, con, state, seat, body, bridge=False, *, changed=None):
        admin.require_room_open(con, state["id"])
        was_archived = state.get("archived", False)
        if not isinstance(body.get("data", {}), dict):
            raise ValueError("操作参数必须是对象")
        op = rooms.string(body.get("op"), "操作", 80)
        cid = rooms.string(body.get("id"), "操作 ID", 200)
        data = body.get("data", {})
        # Sensitive relay payloads and returned values never enter SQLite or request logs.
        local_reply = op == "bridge.reply" and str(data.get("job", "")).startswith(
            "local-"
        )
        volatile = (
            local_reply
            or op in ("control.request", "bridge.control_result")
            or (
                op == "chat.send"
                and str(data.get("channel", "")).strip().startswith("terminal/")
            )
        )
        sig = digest(encode([op, data, body.get("job")]))
        if not volatile:
            prior = con.execute(
                "SELECT signature,result FROM receipts WHERE room=? AND seat=? AND client_id=?",
                (state["id"], seat["id"], cid),
            ).fetchone()
            if prior:
                if prior["signature"] != sig:
                    raise ValueError("同一操作 ID 的参数已改变")
                result = json.loads(prior["result"])
                if op.startswith("game.encounter_"):
                    # The original command stays idempotent after a role change, but
                    # an old receipt cannot recover private dice or review details.
                    if (result.pop("_encounterAccess", None) != state.get("accessRevision", 0)
                            or seat["role"] == "observer"):
                        return {"accepted": True}
                    if result.get("rolls"):
                        visible = {r["id"] for r in rooms.game.project(state, seat)["rolls"]}
                        if not visible.issuperset(result["rolls"]):
                            return {"accepted": True}
                if (
                    op == "game.roll"
                    and result.get("id")
                    and not any(
                        r["id"] == result["id"]
                        for r in rooms.game.project(state, seat)["rolls"]
                    )
                ):
                    return {"accepted": True}
                if op == "thread.create" and not rooms.channel_access(
                    state, seat, "dm/" + result.get("id", "")
                ):
                    return {"accepted": True}
                if op == "game.settle" and result.get("status") == "applied":
                    view = rooms.game.project(state, seat)
                    if not any(
                        c["id"] == result["card"] and "core" in c for c in view["cards"]
                    ) or not any(r["id"] == result["rollId"] for r in view["rolls"]):
                        return {"accepted": True}
                if op == "bridge.reply" and "eventId" in result:
                    row = con.execute(
                        "SELECT id,body FROM events WHERE id=? AND room=?",
                        (result["eventId"], state["id"]),
                    ).fetchone()
                    if row is None or not rooms.visible(
                        state, seat, rooms.event_from_row(row)
                    ):
                        return {"accepted": True}
                if (
                    op == "game.card_import"
                    and result.get("seat") != seat["id"]
                    and not rooms.can(seat, "cards")
                ):
                    return {"accepted": True}
                return result
        else:
            prior = rooms.private_receipt(con, state["id"], seat["id"], cid)
            if prior:
                signature, result = prior
                if signature != sig:
                    raise ValueError("同一操作 ID 的参数已改变")
                if seat["id"] not in rooms.private_audience(
                    con, state, result.get("id")
                ):
                    return {"accepted": True}
                return result
        cmd = rooms.Commands(con, state, seat)
        access_before = None
        if not bridge:
            if op == "room.settings":
                access_before = state["settings"].get("listen")
            elif op == "seat.update" and isinstance(data.get("seat"), str):
                subj = state["seats"].get(data["seat"])
                if subj:
                    access_before = (
                        subj.get("role"),
                        tuple(sorted(subj.get("permissions", []))),
                        subj.get("admin"),
                    )
            elif op == "timeline.edit":
                row = con.execute(
                    "SELECT body FROM events WHERE id=? AND room=?",
                    (data.get("event"), state["id"]),
                ).fetchone()
                if row:
                    access_before = json.loads(row["body"]).get("hidden", False)
        if bridge:
            if op == "bridge.control_result":
                item = rooms.private_record(con, state["id"], data.get("request"))
                rooms.allow(
                    item
                    and seat["id"] == item["seat"]
                    and item["admin"] == seat["admin"]
                    and item["status"] == "pending"
                    and rooms.current_agent_work(seat, item)
                )
                rooms.update_private(
                    con,
                    state["id"],
                    item["id"],
                    _roomRevision=state["revision"] + 1,
                    result=rooms.string(data.get("text", ""), "回执", 150000, True),
                    status="done",
                )
                result = {"id": item["id"]}
            elif local_reply:
                rooms.allow(not state["settings"]["frozen"])
                item = rooms.private_record(con, state["id"], data.get("job"))
                rooms.allow(
                    item
                    and item.get("awaiting")
                    and item["seat"] == seat["id"]
                    and item["admin"] == seat["admin"]
                    and rooms.current_agent_work(seat, item)
                )
                result = cmd.chat(
                    seat,
                    item["channel"],
                    rooms.string(data.get("text"), "终端回复", 16000),
                )
                rooms.update_private(
                    con,
                    state["id"],
                    item["id"],
                    _roomRevision=state["revision"] + 1,
                    awaiting=False,
                )
                if seat.get("status") == "thinking":
                    seat["status"] = "online"
                runtime = getattr(con, "runtime", None)
                if runtime:
                    runtime.save_seat_health(state["id"], seat["id"], "ok")
            elif op == "bridge.status":
                status = data.get("status")
                if status not in ("online", "thinking", "idle", "offline"):
                    raise ValueError("状态无效")
                seat["status"] = status
                if status == "offline":
                    scheduler.maintain(state)
                result = {}
            elif op == "bridge.fail":
                job_id = rooms.string(data.get("job"), "任务 ID", 120)
                reason = agent_accounts.sanitize_reason(data.get("reason", ""), 200)
                stage = data.get("stage", "generate")
                if not isinstance(stage, str) or stage not in FAIL_STAGES:
                    raise ValueError("失败阶段无效")
                released = False
                if job_id.startswith("local-"):
                    item = rooms.private_record(con, state["id"], job_id)
                    if item is not None:
                        if (
                            item.get("seat") != seat["id"]
                            or item.get("admin") != seat["admin"]
                            or not rooms.current_agent_work(seat, item)
                        ):
                            raise PermissionError("无权取消其他席位的任务")
                        if item.get("awaiting"):
                            rooms.update_private(
                                con,
                                state["id"],
                                item["id"],
                                _roomRevision=state["revision"] + 1,
                                awaiting=False,
                            )
                            released = True
                else:
                    released = scheduler.fail_job(state, seat["id"], job_id)
                has_local_work = any(
                    r.get("awaiting")
                    and r.get("seat") == seat["id"]
                    and r.get("admin") == seat["admin"]
                    and rooms.current_agent_work(seat, r)
                    for r in rooms.private_records(con, state["id"]).values()
                )
                seat_busy = scheduler.busy(state, seat["id"]) or has_local_work
                if seat.get("status") == "thinking" and not seat_busy:
                    seat["status"] = "online"
                runtime = getattr(con, "runtime", None)
                if runtime:
                    existing = runtime.seat_health(state["id"], seat["id"])
                    if released or (
                        not seat_busy
                        and not (existing and existing.get("state") == "ok")
                    ):
                        runtime.save_seat_health(
                            state["id"],
                            seat["id"],
                            "failed",
                            reason=reason or "AI 响应失败",
                            stage=stage,
                        )
                result = {"released": bool(released), "job": job_id}
            elif (
                op == "game.card_sync"
                and body.get("job") is None
                and data.get("card")
                in [
                    c["id"]
                    for c in rooms.game.project(state, seat)["cards"]
                    if c.get("seat") == seat["id"]
                ]
            ):
                result = cmd.run(op, data)
            else:
                rooms.allow(not state["settings"]["frozen"], "AI 已冻结")
                job_id = data.get("job") if op == "bridge.reply" else body.get("job")
                active = next(
                    (j for j in self.jobs(con, state, seat) if j["id"] == job_id), None
                )
                rooms.allow(active, "任务已结束或不属于该席位")
                if "accessRevision" in body:
                    rooms.allow(type(body["accessRevision"]) is int
                                and body["accessRevision"] == state.get("accessRevision", 0),
                                "席位可见范围已变化")
                if op == "game.encounter_discard":
                    rooms.allow(active.get("templateCleanup") == data, "仅房主明确要求时可清理最早的闲置模板")
                if active.get("encounterRequest"):
                    # A private preparation can only produce one reviewable proposal.
                    # No model text, chat draft, automatic confirmation or other action
                    # may escape through the ordinary IC reply path.
                    rid = active["encounterRequest"]
                    if op == "bridge.reply":
                        scheduler.fail_job(state, seat["id"], job_id)
                        requester = active["event"]["seat"]
                        if not active.get("encounterPrepared"):
                            state["game"]["encounters"]["requests"].pop(rid, None)
                            note = "本次未能生成战斗草案，请核对所选卡片、先攻和资料后重试。"
                        else:
                            note = "战斗草案已生成，请在战斗面板核对。"
                        result = {"eventId": cmd.emit(note, [requester, seat["id"]])["id"]}
                    else:
                        rooms.allow(op == "game.encounter_prepare" and data.get("request") == rid
                                    and not active.get("encounterPrepared"), "本次只能提交指定战斗草案")
                        scheduler.preserve_job(state, seat, job_id, op)
                        result = cmd.run(op, data, job=job_id)
                        state["scheduler"]["jobs"][job_id]["encounterPrepared"] = result["id"]
                elif op == "bridge.reply":
                    rooms.allow(data.get("channel", active["channel"]) == active["channel"],
                                "回复频道与任务不一致")
                    resolution = scheduler.reply(
                        state,
                        seat,
                        job_id,
                        rooms.string(data.get("text"), "回复", 16000),
                        cmd.chat,
                        lambda actor, action, payload: rooms.Commands(
                            con, state, actor
                        ).run(action, payload),
                    )
                    result = {"draftPending": True} if resolution is None else {}
                    if isinstance(resolution, dict) and resolution.get("discarded"):
                        result = {"discarded": True, "reason": "no_reviewer"}
                        notice_audience = list(
                            dict.fromkeys(
                                s["id"]
                                for s in state["seats"].values()
                                if rooms.channel_access(state, s, active["channel"])
                                or rooms.manages(s, seat)
                            )
                        )
                        cmd.emit(
                            f"{seat['name']} 的一条待审核回复因当前频道缺少可见审核人已自动放弃（可关闭草稿模式或开启私聊旁听）",
                            notice_audience,
                        )
                    elif (
                        isinstance(resolution, dict)
                        and type(resolution.get("id")) is int
                    ):
                        result = {"eventId": resolution["id"]}
                    runtime = getattr(con, "runtime", None)
                    if runtime and ("eventId" in result or "draftPending" in result):
                        runtime.save_seat_health(state["id"], seat["id"], "ok")
                    if "draftPending" in result:
                        agent_accounts.record_reply(con, state, seat, "draft_pending", draft=job_id)
                    elif "discarded" in result:
                        agent_accounts.record_reply(con, state, seat, "discarded")
                    elif "eventId" in result:
                        agent_accounts.record_reply(con, state, seat, "published")
                elif op == "room.archive":
                    result = scheduler.defer_archive(state, seat, job_id, data)
                else:
                    rooms.allow(
                        (op.startswith(("game.", "scene.")) and op != "game.card_import")
                        or op in ("thread.create", "chat.send", "module.save")
                    )
                    if op == "chat.send":
                        rooms.allow(
                            not seat.get("draft"), "草稿模式下请通过本次任务的回复发送"
                        )
                        rooms.allow(
                            not str(data.get("channel", ""))
                            .strip()
                            .startswith("terminal/")
                        )
                    rooms.allow(not state["scheduler"]["jobs"][job_id].get("encounterPause"),
                                "本次战棋操作待处理，请先提交收尾回复")
                    scheduler.allow_after_wait(state, state["scheduler"]["jobs"][job_id], op)
                    scheduler.check_intent(state, seat, op, data)
                    if seat.get("draft"):
                        result = scheduler.stage(state, seat, job_id, op, data)
                    elif op == "game.end_turn":
                        result = scheduler.defer_end_turn(state, seat, job_id, data)
                    else:
                        scheduler.preserve_job(state, seat, job_id, op)
                        result = cmd.run(op, data, job=job_id)
                        if op in ("game.encounter_act", "scene.move", "game.next", "game.focus", "scene.approve"):
                            paused = scheduler.pause_encounter(state, op, result)
                            if paused and (work := state["scheduler"]["jobs"].get(job_id)):
                                work["encounterPause"] = paused
                                work.pop("finishTurn", None)
                                work.pop("finishArchive", None)
                                if not isinstance(result, dict):
                                    result = {}
                                result.setdefault("status", "waiting")
        else:
            draft = (state.get("scheduler", {}).get("drafts", {}).get(data.get("id"))
                     if op == "ai.draft" else None)
            result = cmd.run(op, data)
            if draft:
                draft_seat = state["seats"].get(draft["seat"])
                if draft_seat:
                    agent_accounts.record_reply(
                        con, state, draft_seat,
                        "published" if data["approve"] else "rejected",
                        draft=data["id"], review=True,
                    )
        access_changed = False
        if not bridge:
            if op == "room.settings":
                access_changed = state["settings"].get("listen") != access_before
            elif op == "seat.update" and access_before is not None:
                subj = state["seats"].get(data.get("seat"))
                if subj:
                    access_after = (
                        subj.get("role"),
                        tuple(sorted(subj.get("permissions", []))),
                        subj.get("admin"),
                    )
                    access_changed = access_after != access_before
            elif op in ("seat.remove", "room.leave"):
                access_changed = True
            elif op == "timeline.edit" and access_before is not None:
                row = con.execute(
                    "SELECT body FROM events WHERE id=? AND room=?",
                    (data.get("event"), state["id"]),
                ).fetchone()
                if row:
                    after_hidden = json.loads(row["body"]).get("hidden", False)
                    access_changed = after_hidden != access_before
        if access_changed:
            state["accessRevision"] = state["revision"] + 1
        if not isinstance(result, dict):
            result = {}
        if volatile:
            rooms.save_private_receipt(con, state["id"], seat["id"], cid, sig, result)
            audience = rooms.private_audience(con, state, result.get("id"))
        else:
            # Only return key material directly to the requesting administrator.
            receipt = {
                k: v for k, v in result.items() if k not in ("credential", "code")
            }
            if op.startswith("game.encounter_"):
                receipt["_encounterAccess"] = state.get("accessRevision", 0)
            con.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?)",
                (state["id"], seat["id"], cid, sig, encode(receipt)),
            )
        if op in ("seat.update", "seat.remove", "room.leave") or (
            not was_archived and state.get("archived")
        ):
            affected = agent_accounts.room_changed(con, state)
            if changed is not None:
                changed.update(affected)
        save(con, state, notify=not volatile)
        if volatile and audience:
            room, revision = state["id"], state["revision"]
            after_commit(
                con,
                lambda: self.runtime.bus.room_changed(room, revision, seats=audience),
            )
        return result


def prose_only(text):
    out = []
    pending = []
    stack = []
    pairs = {"(": ")", "（": "）"}
    for char in text:
        if char in pairs:
            pending.append(char)
            stack.append(pairs[char])
        elif stack:
            pending.append(char)
            if char == stack[-1]:
                stack.pop()
                if not stack:
                    pending.clear()
        else:
            out.append(char)
    return "".join(out + pending).strip()


def export(con, state, seat, mode):
    items = []
    for event in rooms.export_events(con, state, seat):
        channel = event["channel"]
        if mode == "story" and channel != "ic":
            continue
        text = prose_only(event["text"]) if mode == "story" else event["text"]
        attachments = event.get("attachments") or []
        if not text and not attachments:
            continue
        parts = []
        if text:
            parts.append(html.escape(text))
        if attachments:
            parts.append(f"[图片附件 ×{len(attachments)}]")
        color = int(hashlib.sha256(event["seat"].encode()).hexdigest()[:4], 16) % 360
        items.append(
            f'<article><b style="color:hsl({color} 42% 34%)">{html.escape(event["identity"])}</b> '
            f"<small>{html.escape(channel.upper())}</small><p>{'&#10;'.join(parts)}</p></article>"
        )
    title = html.escape(state["name"])
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title} · 战报</title><style>body{{max-width:44em;margin:4em auto;padding:0 2em;background:#fbf8f0;color:#20332c;line-height:1.7}}"
        "article{border-top:1px solid #ddd8cb;padding:1em 0}p{white-space:pre-wrap;margin:.4em 0}small{color:#666}</style>"
        f"<h1>{title}</h1><p>{'纯剧情沉浸版' if mode == 'story' else '完整实录版'}</p>"
        + "".join(items)
        + "</html>"
    ).encode()


def response(code, value, mime="application/json; charset=utf-8", headers=None):
    extra = dict(headers or {})
    extra_keys = {k.lower() for k in extra}
    if code in (204, 304):
        body = b""
        base_headers = []
    else:
        body = value if isinstance(value, bytes) else encode(value).encode("utf-8")
        base_headers = [
            ("Content-Type", mime),
            ("Content-Length", str(len(body))),
        ]
    if "cache-control" not in extra_keys:
        base_headers.append(("Cache-Control", "no-store"))
    base_headers.extend(
        [
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
        ]
    )
    if "content-security-policy" not in extra_keys:
        base_headers.append(
            (
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            )
        )
    base_headers.extend(extra.items())
    return Response(code, base_headers, body)


async def wait_for_change(event, peer_closed, timeout):
    wake = asyncio.create_task(event.wait())
    try:
        await asyncio.wait(
            (wake, peer_closed), timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        return peer_closed.done() and peer_closed.result()
    finally:
        wake.cancel()
        await asyncio.gather(wake, return_exceptions=True)


class Handler:
    send = staticmethod(response)

    def __init__(self, server, request):
        self.server = server
        self.request = request
        self.path = request.path
        self.headers = request.headers
        self.client_address = request.client_address

    def client_ip(self):
        peer_ip = self.client_address[0]
        trusted = getattr(self.server, "trusted_proxies", ())
        if not trusted:
            return peer_ip
        try:
            peer = ipaddress.ip_address(peer_ip)
        except ValueError:
            return peer_ip
        if not any(peer in net for net in trusted):
            return peer_ip
        hops = [
            part.strip()
            for header in self.headers.get_all("X-Forwarded-For", [])
            for part in header.split(",")
            if part.strip()
        ]
        if hops:
            leftmost_valid = None
            for raw in reversed(hops):
                try:
                    addr = ipaddress.ip_address(raw)
                except ValueError:
                    break
                leftmost_valid = str(addr)
                if not any(addr in net for net in trusted):
                    return str(addr)
            return leftmost_valid or peer_ip
        real_ip = (self.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            try:
                return str(ipaddress.ip_address(real_ip))
            except ValueError:
                pass
        return peer_ip

    def _session_cookie(self, token, *, max_age=2592000):
        cookie = f"byoh={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}"
        if self.server.secure_cookie:
            cookie += "; Secure"
        return cookie

    def tokens(self):
        session = ""
        for header in self.headers.get_all("Cookie", []):
            for part in header.split(";"):
                if "=" not in part:
                    continue
                name, _, value = part.partition("=")
                if name.strip() == "byoh":
                    val = value.strip()
                    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                        val = val[1:-1]
                    if val and not session:
                        session = val
        auth = self.headers.get("Authorization", "")
        return session, auth[7:] if auth.startswith("Bearer ") else ""

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if origin and not _origin_matches_host(
            origin,
            self.headers.get("Host"),
            secure_cookie=self.server.secure_cookie,
        ):
            raise PermissionError("来源不匹配")

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("请求须使用 JSON")
        length = len(self.request.body)
        if not 2 <= length <= MAX_REQUEST_BODY:
            raise ValueError("请求大小无效")
        self._check_origin()
        data = json.loads(self.request.body)
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    def upload_body(self, params):
        ctype = self.headers.get_content_type()
        if ctype == "application/json":
            payload = self.body()
            raw_data = payload.get("data")
            if not isinstance(raw_data, str) or not raw_data.strip():
                raise ValueError("缺少图片数据")
            text = raw_data.strip()
            if text.startswith("data:"):
                header, sep, encoded = text.partition(",")
                if not sep or not header.lower().endswith(";base64"):
                    raise ValueError("图片 Data URL 格式无效")
                declared = header[5:-7].strip().lower()
                if declared not in media.ALLOWED_MIMES:
                    raise ValueError("仅支持 PNG、JPEG、WebP 或 GIF 位图文件")
                text = encoded
            try:
                raw = base64.b64decode(text, validate=True)
            except ValueError as exc:
                raise ValueError("图片 Base64 数据无效") from exc
            return {
                "raw": raw,
                "filename": payload.get("filename", ""),
                "requestId": payload.get("requestId"),
                "scope": payload.get("scope"),
            }
        if ctype not in UPLOAD_CONTENT_TYPES:
            raise ValueError("仅支持 PNG、JPEG、WebP 或 GIF 位图文件")
        self._check_origin()
        raw = self.request.body
        if not 0 < len(raw) <= MAX_REQUEST_BODY:
            raise ValueError("上传图片大小无效")
        raw_filename = self.headers.get("X-Filename")
        filename = (
            unquote(raw_filename)
            if raw_filename is not None
            else params.get("filename", [""])[0]
        )
        request_id = self.headers.get("X-Request-Id")
        if request_id is None:
            request_id = params.get("requestId", [None])[0]
        scope = self.headers.get("X-Background-Scope")
        if scope is None:
            scope = params.get("scope", [None])[0]
        return {
            "raw": raw,
            "filename": filename,
            "requestId": request_id,
            "scope": scope,
        }

    async def poll(self, room, token, after, delay):
        app = self.server.app
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        bus = app.runtime.bus
        checkpoint = bus.checkpoint()
        target = await self.server.work(app.poll_target, room, token)
        if target.revision != after:
            return False
        if not delay:
            return True
        with bus.subscribe(target, checkpoint) as (event, recheck):
            if recheck and not event.is_set():
                latest = await self.server.work(app.poll_target, room, token)
                if latest != target:
                    return False
            # Session or lease expiry can precede the ordinary poll deadline.
            remaining = min(deadline - loop.time(), target.expires - time.time())
            if remaining > 0 and not event.is_set():
                with self.request.watch_peer() as peer_closed:
                    if await wait_for_change(event, peer_closed, remaining):
                        return None
                # A TCP half-close still allows the peer to read a fresh response.
        return False

    def route(self, post, path, params, session, bearer):
        app = self.server.app
        if not post and path == "/agent/setup.md":
            return self.send(
                200,
                (WEB / "agent-setup.md").read_bytes(),
                "text/markdown; charset=utf-8",
            )
        if not post and path == "/agent/manifest.json":
            return self.send(200, agent_download()[1])
        if not post and path == "/agent/loreport-helper.pyz":
            return self.send(200, helper_download(), "application/octet-stream",
                             {"Content-Disposition": 'attachment; filename="loreport-helper.pyz"'})
        if not post and path == "/agent/byoh-agent.pyz":
            return self.send(
                200,
                agent_download()[0],
                "application/octet-stream",
                {"Content-Disposition": 'attachment; filename="byoh-agent.pyz"'},
            )
        if not path.startswith("/api/"):
            if post:
                raise LookupError()
            if path in ADMIN_FILES:
                with app.db.transaction() as con:
                    admin.require_admin(app.user(con, session))
            if path in LEGACY_UI_PATHS or path in ("/", "/admin", "/admin/"):
                if location := _ui_redirect(path, urlsplit(self.path).query):
                    return self.send(
                        302, b"", "text/plain; charset=utf-8", {"Location": location}
                    )
            if path == "/" or path.startswith("/v3/"):
                sub = "index.html" if path == "/" else path.removeprefix("/v3/")
                file, mime = _resolve_ui_asset(sub)
                return self.send(200, file.read_bytes(), mime)
            rel = ADMIN_FILES.get(path)
            if rel is None:
                rel = path.removeprefix("/")
                if rel not in PUBLIC_FILES:
                    raise LookupError()
            file = (WEB / rel).resolve()
            if not file.is_relative_to(WEB) or not file.is_file():
                raise LookupError()
            return self.send(200, file.read_bytes(), UI_MIME_TYPES[file.suffix])
        art = TACTICAL_ART_ROUTE.fullmatch(path)
        if art:
            rid, asset, deletion, scene = art.groups()
            if bearer:
                raise PermissionError("战棋图片需要本人登录")
            if post and not asset and not scene:
                data = self.upload_body(params)
                kind = params.get("kind", [""])[0]
                return self.send(200, tactical_assets.upload(
                    app, session, rid, kind, data["filename"], data["raw"]
                ))
            if post and deletion:
                if self.body():
                    raise ValueError("移除素材不需要其他参数")
                return self.send(200, tactical_assets.delete(app, session, rid, "room:" + asset))
            if post or deletion or not (asset or scene):
                raise LookupError()
            if scene:
                body, mime = tactical_assets.background(app, session, rid, scene)
            else:
                body, mime = tactical_assets.read(app, session, rid, "room:" + asset)
            return self.send(200, body, mime, tactical_assets.headers(rid, body))
        library = LIBRARY_ROUTE.fullmatch(path)
        if library:
            if post != bool(library[2]):
                raise LookupError()
            result = campaign_library.human_request(app, session, library[1], library[2], self.body)
            return self.send(200, result)
        if post and path == "/api/bridge/library-current" and len(self.request.body) > 2048:
            raise ValueError("资料校验请求过大")
        upload_post = post and bool(UPLOAD_POST_ROUTE.fullmatch(path))
        data = (
            self.upload_body(params)
            if upload_post
            else (self.body() if post else {})
        )
        avatar_get = AVATAR_GET_ROUTE.fullmatch(path) if not post else None
        if avatar_get:
            with app.db.transaction(False) as con:
                user = app.user(con, session)
                body, img_mime, etag = media.read_avatar(
                    con, user["id"], avatar_get[1]
                )
            img_headers = media.image_headers(etag)
            if _etag_matches(self.headers.get("If-None-Match"), img_headers["ETag"]):
                return self.send(304, b"", img_mime, img_headers)
            return self.send(200, body, img_mime, img_headers)
        if post and path in ("/api/me/avatar", "/api/me/avatar/delete"):
            with app.db.transaction(True) as con:
                user = app.user(con, session)
                if path.endswith("/delete"):
                    if set(data) - {"requestId"}:
                        raise ValueError("操作参数无效")
                    result = media.reset_user_avatar(con, user["id"])
                else:
                    result = media.set_user_avatar(con, user["id"], data["raw"])
            return self.send(200, result)
        agent_avatar = AGENT_AVATAR_ROUTE.fullmatch(path) if post else None
        if agent_avatar:
            with app.db.transaction(True) as con:
                user = app.user(con, session)
                account = agent_accounts.owned(con, agent_avatar[1], user["id"])
                if agent_avatar[2] == "delete":
                    if set(data) - {"requestId"}:
                        raise ValueError("操作参数无效")
                    result = media.reset_agent_avatar(con, account)
                else:
                    result = media.set_agent_avatar(con, account, data["raw"])
            return self.send(200, result)
        if path.startswith("/api/admin/") or path == "/api/admin":
            with app.db.transaction(write=post) as con:
                actor = app.user(con, session)
                admin.require_admin(actor)
                account = ADMIN_ACCOUNT.fullmatch(path) if post else None
                before = None
                if account and account[2] is None:
                    before = con.execute(
                        "SELECT site_role,disabled FROM users WHERE id=?", (account[1],)
                    ).fetchone()
                result, _ = admin.handle(con, actor, path, post, params, data)
                if account:
                    include_bridge = account[2] in ("password", "delete") or bool(
                        before and not before["disabled"] and result["disabled"]
                    )
                    revoke_user = include_bridge or bool(
                        (before and before["site_role"] != result["siteRole"])
                        or (account[2] == "sessions" and result["revoked"])
                    )
                    if revoke_user:
                        after_commit(
                            con,
                            lambda: app.runtime.bus.user_changed(
                                account[1], include_bridge=include_bridge
                            ),
                        )
            return self.send(200, result)
        if post and path == "/api/password-reset":
            app.throttle(self.client_ip())
            app.db.consume_password_reset(data.get("token"), data.get("password"))
            return self.send(200, {})
        if post and path in ("/api/login", "/api/register"):
            app.throttle(self.client_ip())
            token, user = app.db.authenticate(
                data.get("name"), data.get("password"), path.endswith("register")
            )
            with app.db.transaction() as con:
                row = con.execute(
                    "SELECT avatar_id FROM users WHERE id=?", (user["id"],)
                ).fetchone()
                aid = (row["avatar_id"] or None) if row else None
            user = dict(user, avatar=media.avatar_url(aid), avatarId=aid)
            return self.send(
                200,
                {"user": user},
                headers={"Set-Cookie": self._session_cookie(token, max_age=2592000)},
            )
        if post and path == "/api/logout":
            with app.db.transaction(True) as con:
                key = digest(session)
                if con.execute("DELETE FROM sessions WHERE key=?", (key,)).rowcount:
                    after_commit(con, lambda: app.runtime.bus.credential_changed(key))
            return self.send(
                200,
                {},
                headers={"Set-Cookie": self._session_cookie("", max_age=0)},
            )
        helper = re.fullmatch(r"/api/helpers/([0-9a-f]{24})/(update|pair|revoke)", path)
        if path == "/api/helpers" or (post and helper):
            with app.db.transaction(post) as con:
                owner = app.user(con, session)["id"]
                if not post:
                    result = helpers.list_grants(con, owner)
                else:
                    result = helpers.manage(con, owner, data, *(helper.groups() if helper else ()))
                    if "code" in result:
                        result["sha256"] = hashlib.sha256(helper_download()).hexdigest()
            return self.send(200, result)
        image = re.fullmatch(r"/api/helper/attachments/([0-9a-f]{24})", path)
        if image and not post:
            with app.db.transaction() as con:
                body, mime, _ = helpers.image(con, *helpers.authenticate(con, bearer), image[1])
            return self.send(200, body, mime)
        if (post, path) in ((True, "/api/helper/pair"), (False, "/api/helper/read"),
                            (True, "/api/helper/action")):
            with app.db.transaction(post) as con:
                if path == "/api/helper/pair":
                    result = helpers.redeem(con, data)
                else:
                    grant, state, actor = helpers.authenticate(con, bearer)
                    if post:
                        result = helpers.act(app, con, grant, state, actor, data)
                    else:
                        result = helpers.read(con, grant, state, actor)
            return self.send(200, result)
        agent = re.fullmatch(
            r"/api/agents/([0-9a-f]{24})/(pair|room|disconnect|reset-seat)", path
        )
        if path == "/api/agents" or agent:
            with app.db.transaction(post) as con:
                user = app.user(con, session)
                if not post and not agent:
                    result = agent_accounts.list_owned(con, user["id"])
                elif post and not agent:
                    result, _ = agent_accounts.create(con, user, data)
                elif post:
                    account = agent_accounts.owned(con, agent[1], user["id"])
                    if agent[2] == "pair":
                        result = agent_accounts.issue_pair(con, account, data, session)
                    elif agent[2] == "disconnect":
                        result, _ = agent_accounts.disconnect(con, account, data)
                    elif agent[2] == "reset-seat":
                        result, _ = agent_accounts.reset_seat(con, account, data)
                    else:
                        result, _ = agent_accounts.move(con, account, user, data)
                else:
                    raise LookupError()
            return self.send(200, result)
        char_match = CHARACTER_ROUTE.fullmatch(path)
        if char_match:
            parse_flag, char_id, sub_action = (
                char_match[1],
                char_match[2],
                char_match[3],
            )
            with app.db.transaction(post and not parse_flag) as con:
                user = app.user(con, session)
                if parse_flag:
                    if not post:
                        raise LookupError()
                    result = character_library.parse_source(data)
                elif char_id is None:
                    result = (
                        character_library.create(con, user, data)
                        if post
                        else character_library.list_owned(con, user["id"], params)
                    )
                elif sub_action is None:
                    result = (
                        character_library.update(con, char_id, user["id"], data)
                        if post
                        else character_library.get_owned(con, char_id, user["id"])
                    )
                elif post and sub_action == "duplicate":
                    result = character_library.duplicate(con, char_id, user["id"], data)
                elif post and sub_action == "delete":
                    result = character_library.delete(con, char_id, user["id"], data)
                else:
                    raise LookupError()
            return self.send(200, result)
        if path in (
            "/api/bridge/agent-pair",
            "/api/bridge/agent-pair-info",
            "/api/bridge/agent-target",
            "/api/bridge/agent-enter",
            "/api/bridge/agent-report",
        ):
            with app.db.transaction(
                post and not path.endswith("agent-pair-info")
            ) as con:
                if post and path.endswith("agent-pair"):
                    result, _ = agent_accounts.redeem(con, data)
                elif post and path.endswith("agent-pair-info"):
                    result = agent_accounts.pair_info(con, data)
                elif not post and path.endswith("agent-target"):
                    account = agent_accounts.authenticate(con, bearer)
                    result = agent_accounts.bridge_target(con, account)
                elif post and path.endswith("agent-enter"):
                    account = agent_accounts.authenticate(con, bearer)
                    result, _ = agent_accounts.enter(con, account, data)
                elif post and path.endswith("agent-report"):
                    account = agent_accounts.authenticate(con, bearer)
                    result = agent_accounts.report(con, account, data)
                else:
                    raise LookupError()
            return self.send(200, result)
        if path in ("/api/bridge/pair-info", "/api/bridge/redeem"):
            if not post:
                raise LookupError()
            code = data.get("code")
            if not isinstance(code, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{43}", code
            ):
                raise LoginNeeded()
            redeem = path == "/api/bridge/redeem"
            with app.db.transaction(write=redeem) as con:
                state, seat = app.key(con, code, "pair")
                snapshot = dict(
                    bridge_identity(state, seat, include_fresh=True),
                    generation=seat["generation"],
                )
                if redeem:
                    if "expected" in data:
                        expected = data["expected"]
                        if (
                            expected != snapshot
                            or type(expected["generation"]) is not int
                            or type(expected["fresh"]) is not bool
                        ):
                            raise PairingChanged()
                    result = {"credential": rooms.rotate_credential(con, state, seat)}
                    save(con, state)
                else:
                    result = snapshot
            return self.send(200, result)
        if path.startswith("/api/bridge/"):
            command = path.removeprefix("/api/bridge/")
            if post and command == "library-current":
                with app.db.transaction() as con:
                    try:
                        current = app.library_current(con, data)
                    except (LoginNeeded, PermissionError, LookupError, campaign_library.Changed):
                        current = False
                return self.send(200, {"current": current})
            if post and command == "action" and data.get("op") == "library.query":
                # Read-only lookups never generate room events, action receipts or drafts.
                with app.db.transaction() as con:
                    result = campaign_library.bridge_query(app, con, bearer, data)
                return self.send(200, result)
            media_capable = self.headers.get("X-BYOH-Media") == "1"
            if not post and command == "state":
                need_maintain = False
                with app.db.transaction(False) as con:
                    state, _seat = app.key(con, bearer, "lease")
                    need_maintain = scheduler.needs_clean(state)
                if need_maintain:
                    with app.db.transaction(True) as con:
                        state, _seat = app.key(con, bearer, "lease")
                        if scheduler.maintain(state):
                            save(con, state)
            with app.db.transaction(post) as con:
                if post and command in ("identify", "connect"):
                    result = app.bridge_connect(con, command, data)
                else:
                    state, seat = app.key(con, bearer, "lease")
                    rooms.seen(con, state, seat)
                    if post and command == "action":
                        result = app.action(con, state, seat, data, True)
                    elif not post and command == "events":
                        through = int(params["through"][0])
                        start = int(params["after"][0])
                        since = int(params.get("since", ["-1"])[0])
                        if through < state.get("accessRevision", 0):
                            result = {"restart": True}
                        else:
                            page, more = rooms.event_page(
                                con,
                                state,
                                seat,
                                None if since < 0 else since,
                                through,
                                start,
                            )
                            for event in page:
                                _bridge_event(event, media_capable)
                            result = {"events": page, "next": more}
                    elif not post and command == "state":
                        since = int(params.get("since", ["-1"])[0])
                        delta = (
                            state.get("accessRevision", 0) <= since <= state["revision"]
                        )
                        view = rooms.project(con, state, seat, with_events=False)
                        if not media_capable:
                            # Legacy workers persist adapted messages in their snapshots.
                            view["mediaUpgradeRequired"] = True
                        view["eventsComplete"] = not delta
                        view["events"], more = rooms.event_page(
                            con,
                            state,
                            seat,
                            since if delta else None,
                            state["revision"],
                            0,
                        )
                        for event in view["events"]:
                            _bridge_event(event, media_capable)
                        controls = view.pop("controls")
                        pending = [
                            dict(
                                r,
                                channel=(
                                    "control"
                                    if r["channel"].startswith("terminal/")
                                    else "private"
                                    if r["channel"].startswith("dm/")
                                    else "public"
                                ),
                            )
                            for r in controls
                            if r["status"] == "pending"
                        ]
                        jobs = app.jobs(con, state, seat, media_capable=media_capable)
                        if "library" in view:
                            if jobs and not state["settings"]["frozen"]:
                                view["library"] = campaign_library.preview(con, state, seat)
                            else:
                                view.pop("library")
                        if (
                            not jobs
                            and not scheduler.busy(state, seat["id"])
                            and not state["settings"]["frozen"]
                        ):
                            note = next(
                                (r for r in controls if r.get("awaiting")), None
                            )
                            if note:
                                jobs = [
                                    {
                                        "id": note["id"],
                                        "channel": note["channel"],
                                        "text": note["text"],
                                        "event": {
                                            "seat": note["speaker"],
                                            "speakerId": note["actor"],
                                            "name": note["name"],
                                            "id": note["id"],
                                            "text": note["text"],
                                        },
                                    }
                                ]
                        result = {
                            "view": view,
                            "jobs": jobs,
                            "control": pending,
                            "cursor": state["revision"],
                            "eventsNext": more,
                            "eventsSince": since if delta else -1,
                        }
                        # The same lease-bound proof protects the host's history or the
                        # acting player's card even in rooms without a module library.
                        ic_job = next((j for j in jobs if j.get("channel") == "ic"), None)
                        if history := app.history_version(state, seat, ic_job):
                            view["historyVersion"] = history
                        if cards := app.player_card_version(state, seat, ic_job, view):
                            view["playerCardVersion"] = cards
                        library_version = view.get("library", {}).get("version")
                        versions = {
                            job["id"]: library_version or (
                                (history or cards) if job.get("channel") == "ic" else None
                            ) for job in jobs
                        }
                        proofs = {
                            job_id: app.library_proof(
                                digest(bearer), state["id"], seat["id"], job_id,
                                version, view["accessRevision"],
                            )
                            for job_id, version in versions.items() if version
                        }
                        if proofs:
                            result["libraryProofs"] = proofs
                    else:
                        raise LookupError()
            return self.send(200, result)
        match = ROOM_ROUTE.fullmatch(path)
        mime = "application/json; charset=utf-8"
        headers = {}
        status_code = 200
        if match and match[2] is None and not post:
            need_room_maintain = False
            with app.db.transaction(False) as con:
                user = app.user(con, session, True)
                state = load_room(con, match[1])
                app.seat(con, state, user)
                if not admin.room_is_archived(con, state["id"]):
                    need_room_maintain = scheduler.needs_clean(state)
            if need_room_maintain:
                with app.db.transaction(True) as con:
                    user = app.user(con, session, True)
                    state = load_room(con, match[1])
                    app.seat(con, state, user)
                    if not admin.room_is_archived(con, state["id"]) and scheduler.maintain(state):
                        save(con, state)
        with app.db.transaction(
            post and not (match and match[2] == "card-import/preview")
        ) as con:
            if (
                bearer
                and match
                and (match[2] or "").startswith(("maps/", "attachments/"))
                and not post
            ):
                state, ai = app.key(con, bearer, "lease")
                rooms.allow(state["id"] == match[1])
                if match[2].startswith("maps/"):
                    scene_id = match[2][5:]
                    etag = scenes.image_etag(state, ai, scene_id)
                    headers["ETag"] = etag
                    headers["Vary"] = "Cookie, Authorization"
                    if "v" in params or "rev" in params:
                        headers["Cache-Control"] = "private, no-cache"
                    if _etag_matches(self.headers.get("If-None-Match"), etag):
                        status_code = 304
                        result = b""
                    else:
                        load_map_image(con, state, scene_id)
                        result = scenes.image(state, ai, scene_id)
                        mime = "image/png"
                else:
                    att_id = match[2][12:]
                    variant = params.get("variant", ["original"])[0]
                    body, mime, etag = media.read_attachment(
                        con, state, ai, att_id, variant=variant
                    )
                    headers.update(media.image_headers(etag))
                    if _etag_matches(self.headers.get("If-None-Match"), headers["ETag"]):
                        status_code = 304
                        result = b""
                    else:
                        result = body
            else:
                user = app.user(con, session, not (path == "/api/me" and not post))
                if not post and path == "/api/me":
                    listed = []
                    if user:
                        for row in con.execute(
                            """SELECT r.id,r.name,r.owner,r.kind,r.seat_count,r.updated,
                                      r.archived,s.role,sa.room IS NOT NULL AS site_locked,
                                      json_extract(r.body,'$.settings.ruleset') AS ruleset,
                                      json_extract(r.body,'$.settings.rule') AS rule
                               FROM rooms r JOIN members m ON r.id=m.room
                               JOIN room_seats s ON s.room=m.room AND s.seat=m.seat
                               LEFT JOIN site_archives sa ON sa.room=r.id
                               WHERE m.user=? ORDER BY r.updated DESC""",
                            (user["id"],),
                        ):
                            ruleset = (
                                "custom"
                                if row["kind"] == "lounge"
                                else rooms.resolve_ruleset(row["ruleset"], row["rule"])
                            )
                            listed.append(
                                {
                                    "id": row["id"],
                                    "name": row["name"],
                                    "role": row["role"],
                                    "seats": row["seat_count"],
                                    "updated": row["updated"] * 1000,
                                    "archived": bool(row["archived"])
                                    or bool(row["site_locked"]),
                                    "siteArchived": bool(row["site_locked"]),
                                    "type": row["kind"],
                                    "ruleset": ruleset,
                                    "rule": row["rule"]
                                    or rooms.RULESET_LABELS[ruleset],
                                    "isOwner": user["id"] == row["owner"],
                                }
                            )
                    result = {
                        "user": user,
                        "rooms": listed,
                        "settings": platform_settings(con),
                    }
                elif post and path == "/api/rooms":
                    result = rooms.create(con, user, data)
                elif post and path == "/api/lounge":
                    admin.require_room_open(con, rooms.LOUNGE)
                    result = rooms.join_lounge(con, user)
                elif post and path == "/api/join":
                    row = con.execute(
                        "SELECT id FROM rooms WHERE invite=?",
                        (rooms.string(data.get("invite"), "邀请码", 80),),
                    ).fetchone()
                    if not row:
                        raise ValueError("无效的邀请码")
                    admin.require_room_open(con, row[0])
                    state = load_room(con, row[0])
                    if not con.execute(
                        "SELECT 1 FROM members WHERE room=? AND user=?",
                        (row[0], user["id"]),
                    ).fetchone():
                        if state.get("archived"):
                            raise PermissionError("该房间已结团封存，无法凭邀请码加入")
                        if len(state["seats"]) >= 100:
                            raise ValueError("房间席位已满")
                        s = rooms.make_seat(
                            user["id"],
                            rooms.string(
                                data.get("name") or user["name"], "席位名", 80
                            ),
                            "pl",
                        )
                        state["seats"][s["id"]] = s
                        con.execute(
                            "INSERT INTO members VALUES(?,?,?)",
                            (row[0], user["id"], s["id"]),
                        )
                        save(con, state)
                    result = {"id": row[0]}
                elif match:
                    state = load_room(con, match[1])
                    seat = app.seat(con, state, user)
                    rooms.seen(con, state, seat)
                    if not post and match[2] is None:
                        site_archived = admin.room_is_archived(con, state["id"])
                        after = int(params.get("after", ["-1"])[0])
                        delta = (
                            state.get("accessRevision", 0) <= after <= state["revision"]
                        )
                        result = rooms.project(
                            con, state, seat, after if delta else None
                        )
                        result["eventsDelta"] = delta
                        result["siteArchived"] = site_archived
                        if result["siteArchived"]:
                            result["archived"] = True
                    elif post and match[2] == "action":
                        result = app.action(con, state, seat, data)
                    elif post and match[2] == "card-import/preview":
                        admin.require_room_open(con, state["id"])
                        result = character_library.preview_import(con, state, seat, data)
                    elif not post and match[2] == "export":
                        result = export(
                            con, state, seat, params.get("mode", ["full"])[0]
                        )
                        mime = "text/html; charset=utf-8"
                        headers["Content-Disposition"] = (
                            'attachment; filename="byoh-transcript.html"'
                        )
                    elif not post and (match[2] or "").startswith("maps/"):
                        scene_id = match[2][5:]
                        etag = scenes.image_etag(state, seat, scene_id)
                        headers["ETag"] = etag
                        headers["Vary"] = "Cookie, Authorization"
                        if "v" in params or "rev" in params:
                            headers["Cache-Control"] = "private, no-cache"
                        if _etag_matches(self.headers.get("If-None-Match"), etag):
                            status_code = 304
                            result = b""
                        else:
                            load_map_image(con, state, scene_id)
                            result = scenes.image(state, seat, scene_id)
                            mime = "image/png"
                    elif not post and (match[2] or "").startswith("audio/"):
                        asset = con.execute(
                            "SELECT mime,body FROM audio_assets WHERE room=? AND key=?",
                            (state["id"], match[2][6:]),
                        ).fetchone()
                        if not asset:
                            raise LookupError()
                        result = asset["body"]
                        mime = asset["mime"]
                    elif post and match[2] == "attachments":
                        admin.require_room_open(con, state["id"])
                        result = media.upload_attachment(
                            con,
                            state,
                            seat,
                            data["raw"],
                            filename=data.get("filename", ""),
                            request_id=data.get("requestId"),
                        )
                    elif post and (match[2] or "").endswith("/discard") and match[2].startswith("attachments/"):
                        result = media.discard_attachment(con, state, seat, match[2].split("/")[1])
                    elif not post and (match[2] or "").startswith("attachments/"):
                        att_id = match[2][12:]
                        variant = params.get("variant", ["original"])[0]
                        body, mime, etag = media.read_attachment(
                            con, state, seat, att_id, variant=variant
                        )
                        headers.update(media.image_headers(etag))
                        if _etag_matches(
                            self.headers.get("If-None-Match"), headers["ETag"]
                        ):
                            status_code = 304
                            result = b""
                        else:
                            result = body
                    elif post and (match[2] or "").startswith("seats/"):
                        admin.require_room_open(con, state["id"])
                        parts = match[2].split("/")
                        if len(parts) == 4 and parts[3] == "delete":
                            if set(data) - {"requestId"}:
                                raise ValueError("操作参数无效")
                            result = media.reset_seat_avatar(con, state, seat, parts[1])
                        else:
                            result = media.set_seat_avatar(
                                con, state, seat, parts[1], data["raw"]
                            )
                        save(con, state)
                    elif post and (match[2] or "").startswith("npcs/"):
                        admin.require_room_open(con, state["id"])
                        parts = match[2].split("/")
                        if len(parts) == 4 and parts[3] == "delete":
                            if set(data) - {"requestId"}:
                                raise ValueError("操作参数无效")
                            result = media.reset_npc_avatar(con, state, seat, parts[1])
                        else:
                            result = media.set_npc_avatar(
                                con, state, seat, parts[1], data["raw"]
                            )
                        save(con, state)
                    elif post and (match[2] or "").startswith("cards/"):
                        admin.require_room_open(con, state["id"])
                        parts = match[2].split("/")
                        card_id = unquote(parts[1])
                        if len(parts) == 4 and parts[3] == "delete":
                            if set(data) - {"requestId"}:
                                raise ValueError("操作参数无效")
                            result = media.reset_card_avatar(con, state, seat, card_id)
                        else:
                            result = media.set_card_avatar(
                                con, state, seat, card_id, data["raw"]
                            )
                        save(con, state)
                    elif post and match[2] == "background":
                        admin.require_room_open(con, state["id"])
                        scope = data.get("scope") or "personal"
                        result, room_changed = media.set_background(
                            con, state, seat, data["raw"], scope=scope
                        )
                        if room_changed:
                            save(con, state)
                    elif post and match[2] == "background/reset":
                        admin.require_room_open(con, state["id"])
                        if set(data) - {"scope", "mode"}:
                            raise ValueError("操作参数无效")
                        scope = data.get("scope", "personal")
                        mode = data.get("mode", "inherit")
                        result, room_changed = media.reset_background(
                            con, state, seat, scope=scope, mode=mode
                        )
                        if room_changed:
                            save(con, state)
                    elif not post and (match[2] or "").startswith("background/assets/"):
                        asset_id = match[2][18:]
                        body, mime, etag = media.read_background_asset(
                            con, state["id"], user["id"], asset_id
                        )
                        headers.update(media.image_headers(etag))
                        if _etag_matches(
                            self.headers.get("If-None-Match"), headers["ETag"]
                        ):
                            status_code = 304
                            result = b""
                        else:
                            result = body
                    else:
                        raise LookupError()
                else:
                    raise LookupError()
        return self.send(status_code, result, mime, headers)

    async def dispatch(self):
        try:
            method = self.request.method
            if method not in ("GET", "HEAD", "POST"):
                return self.send(501, {"error": "HTTP 方法不受支持"})
            post = method == "POST"
            url = urlsplit(self.path)
            path, params = url.path, parse_qs(url.query)
            session, bearer = self.tokens()
            if method == "GET":
                match = ROOM_ROUTE.fullmatch(path)
                if match and match[2] is None and "after" in params:
                    after = int(params["after"][0])
                    delay = min(20, max(0, float(params.get("wait", ["0"])[0])))
                    unchanged = await self.poll(match[1], session, after, delay)
                    if unchanged is None:
                        return None
                    if unchanged:
                        return self.send(200, {"unchanged": True})
                if path == "/api/bridge/state" and {"since", "wait"} <= params.keys():
                    since = int(params["since"][0])
                    delay = min(20, max(0, float(params["wait"][0])))
                    if delay:
                        waiting = await self.poll(None, bearer, since, delay)
                        if waiting is None:
                            return None
            return await self.server.work(
                self.route, post, path, params, session, bearer
            )
        except (LoginNeeded, agent_accounts.InvalidCredential):
            return self.send(401, {"error": "登录或席位租约已失效"})
        except PairingChanged:
            return self.send(409, {"error": "席位状态已变化，请重新检查配对信息"})
        except (agent_accounts.TargetChanged, admin.ImpactChanged, campaign_library.Changed) as exc:
            return self.send(409, {"error": str(exc)})
        except character_library.CardConflict as exc:
            payload = {"error": str(exc)}
            if exc.code:
                payload["code"] = exc.code
            return self.send(409, payload)
        except PermissionError as exc:
            return self.send(403, {"error": str(exc)})
        except (KeyError, IndexError, TypeError):
            return self.send(400, {"error": "缺少参数或格式不正确"})
        except LookupError as exc:
            return self.send(404, {"error": str(exc) or "未找到"})
        except (ValueError, OverflowError) as exc:
            return self.send(400, {"error": str(exc)[:240]})
        except Exception as exc:
            import traceback

            traceback.print_exception(
                type(exc), type(exc)("server error"), exc.__traceback__
            )
            return self.send(500, {"error": "服务端处理失败"})


async def dispatch(server, request):
    return await Handler(server, request).dispatch()


def make_server(
    host, port, database, secure_cookie=False, *, runtime=None, trust_proxy=()
):
    """Create a server that closes its database on normal shutdown."""
    trusted_proxies = parse_trusted_proxies(trust_proxy)
    owns_db = isinstance(database, (str, PathLike))
    db = Database(database, pool_size=WORKERS) if owns_db else database
    try:
        return AsyncHTTPServer(
            (host, port),
            App(db, runtime),
            dispatch,
            response,
            secure_cookie=secure_cookie,
            trusted_proxies=trusted_proxies,
        )
    except BaseException:
        if owns_db:
            db.close()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="BYOH 人机跑团工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument(
        "--db", default=str(Path(__file__).resolve().parent / "data" / "byoh.sqlite3")
    )
    parser.add_argument(
        "--secure-cookie",
        action="store_true",
        default=_env_bool("BYOH_SECURE_COOKIE"),
        help="用于 HTTPS 反向代理（也可通过 BYOH_SECURE_COOKIE=1 开启）",
    )
    parser.add_argument(
        "--trust-proxy",
        default=os.environ.get("BYOH_TRUST_PROXY", ""),
        help="可信反向代理 IP/CIDR（逗号分隔，也可通过 BYOH_TRUST_PROXY 设置）",
    )
    args = parser.parse_args()
    with make_server(
        args.host,
        args.port,
        args.db,
        args.secure_cookie,
        trust_proxy=args.trust_proxy,
    ) as server:
        print(f"BYOH http://{args.host}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
