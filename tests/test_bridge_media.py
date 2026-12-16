"""Unit tests for Issue #15 multimodal Agent image viewing across all 9 Bridge/Harness paths."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge import (  # noqa: E402
    agent_setup,
    client,
    deepseek_qq,
    dsh,
    media,
    persona,
    portable,
    turn_context,
    wake,
    wake_transports,
)
from integrations import mcp_stdio  # noqa: E402


def make_png(width: int = 4, height: int = 4, rgb: tuple[int, int, int] = (220, 40, 40)) -> bytes:
    """Create a valid minimal PNG using pure stdlib (no Pillow required)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row = b"\x00" + bytes(rgb) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def make_jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def make_gif() -> bytes:
    return b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"


def make_webp() -> bytes:
    return b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0e\x00\x00\x00/\x00\x00\x00\x00\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


def att_meta(att_id: str, raw: bytes, *, ord_idx: int = 0, mime: str = "image/png", name: str = "x01.png") -> dict:
    return {
        "id": att_id,
        "ord": ord_idx,
        "kind": "image",
        "mime": mime,
        "width": 4,
        "height": 4,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "name": name,
        "url": f"/api/rooms/r1/attachments/{att_id}",
        "thumbUrl": f"/api/rooms/r1/attachments/{att_id}?variant=thumb",
    }


class FakeMediaServer:
    def __init__(self, blobs: dict[str, tuple[bytes, str] | Exception]):
        self.blobs = dict(blobs)
        self.calls: list[tuple[str, str]] = []
        self.failed_jobs: list[tuple[str, str, str]] = []
        self.lease = "lease-test"
        self.identity = {"room": "r1", "seat": "s1", "owner": "u1", "persona": "p1"}

    def download_attachment(self, room_id, attachment_id, *, lease=None, timeout=30):
        self.calls.append((room_id, attachment_id))
        item = self.blobs.get(attachment_id)
        if item is None:
            raise client.HTTPFailure(404)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(room_id, attachment_id)
        return item

    def fail_job(self, job_id, reason, *, stage="generate", timeout=10):
        self.failed_jobs.append((str(job_id), reason, stage))
        return True

    def action(self, op, data, identifier, job=None, *, timeout=30):
        return {"ok": True, "eventId": 999}


class MediaCoreTests(unittest.TestCase):
    def test_magic_sniffing_and_validation_rejects_svg_html_oversize_and_bad_sha(self):
        png = make_png()
        self.assertEqual(media.sniff_image_mime(png), "image/png")
        self.assertEqual(media.sniff_image_mime(make_jpeg()), "image/jpeg")
        self.assertEqual(media.sniff_image_mime(make_gif()), "image/gif")
        self.assertEqual(media.sniff_image_mime(make_webp()), "image/webp")
        self.assertIsNone(media.sniff_image_mime(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"))
        self.assertIsNone(media.sniff_image_mime(b"<html><body>not png</body></html>"))

        mime, digest = media.validate_image_bytes(
            png,
            expected_mime="image/png",
            content_type="image/png",
            expected_sha256=hashlib.sha256(png).hexdigest(),
        )
        self.assertEqual(mime, "image/png")
        self.assertEqual(digest, hashlib.sha256(png).hexdigest())

        with self.assertRaises(media.MediaError) as ctx:
            media.validate_image_bytes(b"<svg></svg>", expected_mime="image/png")
        self.assertEqual(ctx.exception.code, "unsupported_format")
        self.assertFalse(ctx.exception.retryable)

        with self.assertRaises(media.MediaError) as ctx:
            media.validate_image_bytes(png, expected_sha256="0" * 64)
        self.assertEqual(ctx.exception.code, "corrupt")
        self.assertFalse(ctx.exception.retryable)

        with self.assertRaises(media.MediaError) as ctx:
            media.validate_image_bytes(png, max_bytes=10)
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertFalse(ctx.exception.retryable)

    def test_fetch_caches_retries_transient_once_and_prunes_on_hide(self):
        png = make_png()
        att_id = "a" * 24
        meta = att_meta(att_id, png)
        attempts = {"count": 0}

        def flaky(_room, _aid):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise client.TransportError("connection reset")
            return png, "image/png"

        srv = FakeMediaServer({att_id: flaky, "b" * 24: client.HTTPFailure(403)})
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp)
            first = media.fetch_attachment(srv, mem, "r1", meta)
            self.assertEqual(attempts["count"], 2)
            self.assertEqual(first["bytes"], png)
            self.assertFalse(first["cached"])

            # Second fetch hits local media-cache without network call.
            second = media.fetch_attachment(srv, mem, "r1", meta)
            self.assertEqual(attempts["count"], 2)
            self.assertTrue(second["cached"])

            # 403 fails immediately without retry.
            with self.assertRaises(media.MediaError) as ctx:
                media.fetch_attachment(srv, mem, "r1", att_meta("b" * 24, png))
            self.assertEqual(ctx.exception.code, "forbidden")
            self.assertFalse(ctx.exception.retryable)
            self.assertEqual(sum(1 for _, aid in srv.calls if aid == "b" * 24), 1)

            # Prune removes cached files no longer on visible events.
            cache_dir = mem / "media-cache"
            self.assertTrue(any(cache_dir.iterdir()))
            media.prune_cache(mem, [{"id": 1, "channel": "ic", "text": "hidden", "hidden": True, "attachments": [meta]}])
            self.assertEqual(list(cache_dir.iterdir()), [])

    def test_turn_selection_chronological_order_tier_limits_and_dm_acl(self):
        png = make_png()
        events = []
        # Event 1 is outside the 12-event visible window (14 visible non-trigger events total).
        events.append({"id": 1, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "old", "attachments": [att_meta("1" * 24, png, name="old.png")]})
        for i in range(2, 12):
            events.append({"id": i, "channel": "ic", "seat": "p1", "identity": "Alice", "text": f"msg {i}"})
        events.append({"id": 12, "channel": "dm/secret", "seat": "kp", "identity": "KP", "knowers": ["kp", "p2"], "text": "secret", "attachments": [att_meta("9" * 24, png, name="secret.png")]})
        events.append({"id": 13, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "before ai", "attachments": [att_meta("2" * 24, png, name="b4.png")]})
        events.append({"id": 14, "channel": "ic", "seat": "ai1", "identity": "Bot", "text": "ai reply"})
        events.append({
            "id": 15, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "two pics",
            "attachments": [
                att_meta("4" * 24, png, ord_idx=1, name="second.png"),
                att_meta("3" * 24, png, ord_idx=0, name="first.png"),
            ],
        })
        events.append({"id": 16, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "hidden pic", "hidden": True, "attachments": [att_meta("8" * 24, png)]})
        trigger = {"id": 17, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "", "attachments": [att_meta("5" * 24, png, name="trig.png")]}
        events.append(trigger)

        snapshot = {"id": "r1", "me": {"id": "ai1", "role": "pl"}, "events": events}
        job = {"id": "j1", "seat": "ai1", "channel": "ic", "text": "", "event": trigger}

        plan = media.select_turn_attachments(job, snapshot)
        selected_ids = [(x["eventId"], x["id"]) for x in plan["selected"]]
        # Strict chronological order: event 13, event 15 ord=0, event 15 ord=1, event 17!
        # DM event 12 and hidden event 16 are excluded; old event 1 goes to omitted!
        self.assertEqual(
            selected_ids,
            [(13, "2" * 24), (15, "3" * 24), (15, "4" * 24), (17, "5" * 24)],
        )
        omitted_ids = [(x["eventId"], x["id"], x["reason"]) for x in plan["omitted"]]
        self.assertEqual(omitted_ids, [(1, "1" * 24, "outside_inline_window")])

    def test_private_image_recall_is_limited_to_the_current_thread(self):
        png = make_png()
        att_id = "a" * 24
        image = {"id": 1, "attachments": [att_meta(att_id, png)]}
        trigger = {"id": 2, "channel": "dm/thread", "knowers": ["s1", "p1"]}
        job = {"event": trigger, "channel": trigger["channel"], "seat": "s1"}
        snapshot = {
            "id": "r1",
            "threads": [{"id": "thread", "members": ["s1", "p1"]}],
            "events": [dict(image, channel="ic"), trigger],
        }
        server = FakeMediaServer({att_id: (png, "image/png")})

        self.assertFalse(media.has_recallable_images(None, job, snapshot))
        with self.assertRaisesRegex(media.MediaError, "无权"):
            media.recall_turn_image(server, None, job, snapshot, 1, att_id)
        self.assertEqual(server.calls, [])

        snapshot["events"][0] = dict(
            image, channel=trigger["channel"], knowers=trigger["knowers"]
        )
        self.assertTrue(media.has_recallable_images(None, job, snapshot))
        recalled = media.recall_turn_image(
            server, None, job, snapshot, 1, att_id, include_bytes=True,
        )
        self.assertEqual(recalled["bytes"], png)

    def test_avatars_and_desktop_backgrounds_never_enter_bridge_projections(self):
        png = make_png()
        aid = "a" * 24
        att = att_meta(aid, png, name="clue.png")
        turn = {
            "key": "f" * 64,
            "job": {
                "id": "j1",
                "seat": "ai1",
                "channel": "ic",
                "text": "看看这个",
                "event": {
                    "id": 20,
                    "channel": "ic",
                    "seat": "p1",
                    "identity": "玩家",
                    "avatar": "/api/avatars/111111111111111111111111",
                    "avatarId": "111111111111111111111111",
                    "text": "看看这个",
                    "attachments": [att],
                },
            },
            "context": {
                "snapshot": {
                    "id": "r1",
                    "name": "测试团",
                    "accessRevision": 1,
                    "desktopBackground": {
                        "effective": {"url": "/api/backgrounds/222222222222222222222222", "source": "room"}
                    },
                    "me": {
                        "id": "ai1",
                        "name": "Bot",
                        "role": "pl",
                        "kind": "ai",
                        "avatar": "/api/avatars/333333333333333333333333",
                        "avatarId": "333333333333333333333333",
                    },
                    "seats": [
                        {
                            "id": "p1",
                            "name": "玩家",
                            "role": "pl",
                            "kind": "human",
                            "avatar": "/api/avatars/111111111111111111111111",
                            "avatarId": "111111111111111111111111",
                        }
                    ],
                    "events": [],
                }
            },
        }
        projected = turn_context.project(turn, {})
        dumped_tc = json.dumps(projected, ensure_ascii=False)
        for forbidden in ("avatar", "avatarId", "desktopBackground", "/api/avatars/", "/api/backgrounds/", "/api/rooms/r1/attachments/"):
            self.assertNotIn(forbidden, dumped_tc)
        self.assertEqual(projected["job"]["event"]["attachments"][0]["id"], aid)

        prompt_bytes = wake_transports._prompt(turn, omit_trigger=True)
        dumped_prompt = prompt_bytes.decode("utf-8")
        for forbidden in ("avatar", "avatarId", "desktopBackground", "/api/avatars/", "/api/backgrounds/", "/api/rooms/r1/attachments/"):
            self.assertNotIn(forbidden, dumped_prompt)
        prompt_obj = json.loads(dumped_prompt)
        self.assertEqual(prompt_obj["job"]["event"]["attachments"][0]["id"], aid)

    def test_pure_image_trigger_dedup_and_fingerprint(self):
        png1 = make_png(rgb=(255, 0, 0))
        png2 = make_png(rgb=(0, 255, 0))
        ev1 = {"id": 50, "channel": "ic", "text": "", "attachments": [att_meta("a" * 24, png1)]}
        ev2 = {"id": 50, "channel": "ic", "text": "", "attachments": [att_meta("b" * 24, png2)]}
        text_only = {"id": 50, "channel": "ic", "text": "hello"}

        # Text-only fingerprint remains unchanged (no "attachments" key added).
        self.assertEqual(
            client.event_fingerprint(text_only),
            client.archive_hash({k: text_only.get(k) for k in ("id", "text", "channel", "version", "knowers", "speakerId", "visibility")}),
        )
        # Pure-image fingerprints differ when attachments differ.
        self.assertNotEqual(client.event_fingerprint(ev1), client.event_fingerprint(ev2))

        # Trigger copy dedup matches identical pure-image event and keeps different ones.
        self.assertTrue(wake_transports._is_trigger_copy(ev1, "ic", 50, "", trigger_event=ev1))
        self.assertFalse(wake_transports._is_trigger_copy(ev2, "ic", 50, "", trigger_event=ev1))

        prompt = {
            "job": {"channel": "ic", "text": "", "event": ev1},
            "context": {"snapshot": {"events": [ev1, {"id": 49, "channel": "ic", "text": "earlier"}]}},
        }
        dsh._omit_trigger_copies(prompt)
        self.assertEqual([e["id"] for e in prompt["context"]["snapshot"]["events"]], [49])


class DshMultimodalTests(unittest.TestCase):
    def test_acp_persists_attachment_local_and_checks_image_capability(self):
        png = make_png()
        capabilities_vision = {
            "agentCapabilities": {
                "sessionCapabilities": dict.fromkeys(("list", "resume", "close")),
                "promptCapabilities": {"image": True},
            }
        }
        capabilities_no_vision = {
            "agentCapabilities": {
                "sessionCapabilities": dict.fromkeys(("list", "resume", "close")),
                "promptCapabilities": {"image": False},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            binding = Path(tmp) / "binding-1"
            sessions_root = binding / "sessions"
            sessions_root.mkdir(parents=True)
            with (
                patch.object(dsh, "settings", return_value=([], {}, None)),
                patch.object(dsh.subprocess, "Popen") as spawn,
            ):
                spawn.return_value.stdout.readline.return_value = b""
                peer = dsh.ACP({"node": "node", "entry": "entry"}, sessions_root)
                peer.call = Mock(return_value=capabilities_vision)
                with peer:
                    self.assertTrue(peer.supports_images)
                    patch_file = Path(spawn.call_args.args[0][-1]).read_text(encoding="utf-8")
                    overlay = json.loads(patch_file)
                    att_entry = next((r for r in overlay if r.get("id") == "attachment-local"), None)
                    self.assertEqual(att_entry, {"id": "attachment-local", "config": {"dshHome": str(binding)}})

                # Verify interleaved text + canonical base64 image blocks on prompt().
                peer.sid = "sess-1"
                peer.call = Mock(return_value='{"text":"red square"}')
                peer.prompt(
                    "inspect",
                    images=[{
                        "slot": 1, "eventId": 10, "id": "a" * 24, "ord": 0,
                        "channel": "ic", "sender": "Alice", "text": "look",
                        "mime": "image/png", "bytes": png,
                    }],
                )
                sent_blocks = peer.call.call_args.kwargs["prompt"]
                self.assertEqual(len(sent_blocks), 3)
                self.assertEqual(sent_blocks[0]["type"], "text")
                self.assertIn("[图 #1 | event 10", sent_blocks[1]["text"])
                self.assertEqual(sent_blocks[2]["type"], "image")
                self.assertEqual(sent_blocks[2]["mimeType"], "image/png")
                self.assertEqual(sent_blocks[2]["data"], base64.b64encode(png).decode("ascii"))

                # Non-vision model fails fast with MediaError(model_no_vision, retryable=False).
                peer2 = dsh.ACP({"node": "node", "entry": "entry"}, sessions_root)
                peer2.call = Mock(return_value=capabilities_no_vision)
                with peer2:
                    self.assertFalse(peer2.supports_images)
                    peer2.sid = "sess-2"
                    with self.assertRaises(media.MediaError) as ctx:
                        peer2.prompt(
                            "inspect",
                            images=[{"slot": 1, "eventId": 10, "id": "a" * 24, "ord": 0, "name": "q.png", "mime": "image/png", "bytes": png}],
                        )
                    self.assertEqual(ctx.exception.code, "model_no_vision")
                    self.assertFalse(ctx.exception.retryable)
                    self.assertIn("q.png", str(ctx.exception))

    def test_acp_accepts_read_image_tool_with_image_content_only_when_enabled(self):
        png = make_png()
        b64 = media.canonical_base64(png)
        peer = dsh.ACP({}, Path.cwd())
        peer.sid = "s"
        peer.image_tool = True
        peer.send = Mock()
        items = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "img-1",
                "title": "mcp__byoh__read_image",
                "kind": "other",
                "status": "in_progress",
                "rawInput": {"event": 12, "id": "a" * 24},
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "img-1",
                "status": "completed",
                "content": [
                    {"type": "content", "content": {"type": "text", "text": "[图 #1 | event 12]"}},
                    {"type": "content", "content": {"type": "image", "mimeType": "image/png", "data": b64}},
                ],
            },
        ]
        for item in items:
            peer.frames.put(json.dumps({"method": "session/update", "params": {"sessionId": "s", "update": item}}))
        peer.frames.put(json.dumps({
            "method": "session/update",
            "params": {"sessionId": "s", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"text":"seen"}'}}},
        }))
        peer.frames.put(json.dumps({"id": 1, "result": {"stopReason": "end_turn"}}))
        self.assertEqual(peer.prompt("follow up"), '{"text":"seen"}')
        self.assertEqual(peer.image_reads, 1)
        self.assertEqual(peer.document_material, [])

        # Disabled image_tool rejects mcp__byoh__read_image.
        peer_off = dsh.ACP({}, Path.cwd())
        peer_off.sid = "s"
        peer_off.image_tool = False
        peer_off.send = Mock()
        peer_off.frames.put(json.dumps({"method": "session/update", "params": {"sessionId": "s", "update": items[0]}}))
        with self.assertRaisesRegex(dsh.Error, "未授权工具"):
            peer_off.prompt("follow up")


class CodexAndWakeMultimodalTests(unittest.TestCase):
    def test_supports_codex_requires_image_flag(self):
        base_help = b"--ephemeral --ignore-user-config --ignore-rules --output-schema --output-last-message --sandbox"
        with patch.object(wake_transports, "_run_process", return_value=(0, base_help, b"")):
            self.assertFalse(wake_transports._supports_codex("/bin/codex", Path.cwd(), None))
        with patch.object(wake_transports, "_run_process", return_value=(0, base_help + b" --image", b"")):
            self.assertTrue(wake_transports._supports_codex("/bin/codex", Path.cwd(), None))

    def test_codex_unattested_file_turn_rejects_trigger_image_without_pixels(self):
        image = {"id": 5, "channel": "ic", "attachments": [
            att_meta("a" * 24, make_png(), name="clue.png")
        ]}
        turn = wake.legacy_trigger({
            "job": {"channel": "ic", "text": "", "event": image},
            "context": {
                "snapshot": {},
                "_media": {"slots": [{"id": "unattested"}]},
            },
        })
        with patch.object(wake_transports, "_find_codex") as spawn:
            with self.assertRaisesRegex(media.MediaError, "clue.png") as err:
                wake_transports._codex({}, turn, threading.Event())
        spawn.assert_not_called()
        self.assertFalse(err.exception.retryable)

    def test_codex_passes_ordered_images_and_supports_read_images_followup(self):
        png1 = make_png(rgb=(255, 0, 0))
        png2 = make_png(rgb=(0, 0, 255))
        aid1, aid2 = "a" * 24, "b" * 24
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp) / "ex"
            ex.mkdir()
            key = "c" * 64
            p1, r1 = media.materialize_image(ex, key, filename=f"01_e10_{aid1}.png", raw=png1)
            p2, r2 = media.materialize_image(ex, key, filename=f"recall_e2_{aid2}.png", raw=png2)
            turn = {
                "key": key,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j1",
                    "seat": "s1",
                    "channel": "ic",
                    "text": "比较两张图",
                    "event": {"id": 10, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "比较两张图", "attachments": [att_meta(aid1, png1)]},
                },
                "context": {
                    "snapshot": {
                        "id": "r1",
                        "name": "Test",
                        "accessRevision": 1,
                        "me": {"id": "s1", "name": "Bot", "role": "pl"},
                        "events": [
                            {"id": 2, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "旧图", "attachments": [att_meta(aid2, png2)]},
                        ],
                    },
                    "_media": {
                        "requested": 1,
                        "delivered": 1,
                        "slots": [{
                            "slot": 1, "eventId": 10, "id": aid1, "ord": 0, "name": "x01.png",
                            "mime": "image/png", "size": len(png1), "sha256": hashlib.sha256(png1).hexdigest(),
                            "channel": "ic", "sender": "Alice", "text": "比较两张图", "tier": 1, "unseen": True,
                            "status": "delivered", "inlined": True, "localPath": p1, "relPath": r1,
                        }],
                        "failed": [],
                        "omitted": [{"eventId": 2, "id": aid2, "ord": 0, "name": "old.png", "reason": "outside_inline_window"}],
                        "hasTriggerFailure": False,
                        "triggerFailureRetryable": False,
                    },
                },
            }

            calls = []

            def fake_run(command, workdir, cancel, *, prompt=None, timeout=180, **_kw):
                calls.append((list(command), json.loads(prompt.decode("utf-8"))))
                out_file = Path(command[command.index("--output-last-message") + 1])
                if len(calls) == 1:
                    out_file.write_text(
                        json.dumps({"text": json.dumps({"read_images": [{"event": 2, "id": aid2}]})}),
                        encoding="utf-8",
                    )
                else:
                    out_file.write_text(
                        json.dumps({"text": json.dumps({"text": "图1红，图2蓝"})}),
                        encoding="utf-8",
                    )
                return 0, json.dumps({"type": "turn.completed"}).encode("utf-8"), b""

            def fake_read_image(_turn, ev_id, att_id):
                self.assertEqual((ev_id, att_id), (2, aid2))
                return {
                    "eventId": 2, "id": aid2, "ord": 0, "mime": "image/png",
                    "size": len(png2), "sha256": hashlib.sha256(png2).hexdigest(),
                    "channel": "ic", "sender": "Alice", "text": "旧图", "localPath": p2, "relPath": r2,
                }

            with (
                patch.object(wake_transports, "_find_codex", return_value=sys.executable),
                patch.object(wake_transports, "_codex_route", return_value=(None, "gpt-test")),
                patch.object(wake_transports, "_run_process", side_effect=fake_run),
            ):
                answer = wake_transports.dispatch(
                    {"agent": "codex", "model": "gpt-test", "_read_image": fake_read_image},
                    turn,
                )

            self.assertEqual(answer, {"text": "图1红，图2蓝"})
            self.assertEqual(len(calls), 2)
            # Round 1: --image=<p1> -- - and NO localPath leaked in prompt JSON.
            self.assertEqual(calls[0][0][-3:], [f"--image={p1}", "--", "-"])
            self.assertNotIn(p1, json.dumps(calls[0][1]))
            # Round 2: both images attached in order with -- - terminator and recalled_media metadata.
            self.assertEqual(calls[1][0][-4:], [f"--image={p1}", f"--image={p2}", "--", "-"])
            self.assertEqual(calls[1][1]["recalled_media"][0]["eventId"], 2)

    def test_wake_listener_fails_immediately_with_stage_media_on_non_retryable_media_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = Mock()
            ex.session = "sess-1"
            ex.fail = Mock()
            turn = {
                "key": "d" * 64,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-media", "seat": "s1", "channel": "ic", "text": "看图",
                    "expires": time.time() + 60,
                    "event": {"id": 5, "channel": "ic", "text": "看图"},
                },
                "context": {"snapshot": {"id": "r1", "accessRevision": 1}},
            }
            listener = wake.Listener(ex, {"agent": "codex"}, Path(tmp))
            listener.fail(
                turn,
                attempts=1,
                reason="图片格式不受支持：event 5 第 1 张（bad.svg）",
                stage="media",
                retryable=False,
            )
            self.assertEqual(listener.records[turn["key"]]["status"], "failed")
            ex.fail.assert_called_once()
            self.assertEqual(ex.fail.call_args.kwargs["stage"], "media")


class McpFileHttpAndWorkerTests(unittest.TestCase):
    def test_file_adapter_materializes_relpath_mcp_returns_image_content_and_cleans_up(self):
        png = make_png(rgb=(0, 180, 90))
        aid = "e" * 24
        att = att_meta(aid, png, name="clue_alpha.png")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            identity = {"room": "r1", "seat": "s1", "owner": "u1", "persona": "p1"}
            mem.initialize(identity)
            adapter = client.FileAdapter(root / "exchange", strict_access=True)
            adapter.bind(identity)
            srv = FakeMediaServer({aid: (png, "image/png")})
            event = {"id": 31, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "看图", "attachments": [att]}
            job = {"id": "job-31", "seat": "s1", "channel": "ic", "text": "看图", "expires": time.time() + 60, "event": event}
            state = {
                "cursor": 1,
                "view": {
                    "id": "r1", "name": "Room", "accessRevision": 3, "eventsComplete": True,
                    "me": {"id": "s1", "name": "Bot", "role": "pl", "admin": "u1"},
                    "settings": {},
                    "events": [event],
                },
                "jobs": [job],
            }
            client.process_once(srv, mem, adapter, "u1", client.HostPolicy({}), state=state)
            key = adapter.exchange_key(dict(job, step=0))
            req_doc = json.loads((adapter.root / (key + ".request.json")).read_text(encoding="utf-8"))
            self.assertEqual(req_doc["_mediaDelivery"]["delivered"], 1)
            rel_path = req_doc["_mediaDelivery"]["slots"][0]["relPath"]
            self.assertTrue(rel_path.startswith(f"media/{key}/"))
            self.assertTrue((adapter.root / rel_path).is_file())

            # MCP stdio next_turn returns native MCP ImageContent alongside JSON text + anchor!
            msgs = "\n".join(
                json.dumps(m)
                for m in (
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "next_turn", "arguments": {}}},
                    {
                        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "read_image", "arguments": {"key": key, "eventId": 31, "attachmentId": aid}},
                    },
                )
            ) + "\n"
            sink = io.StringIO()
            mcp_stdio.serve(adapter.root, io.StringIO(msgs), sink, require_live=True)
            out = [json.loads(line) for line in sink.getvalue().splitlines()]
            self.assertIn("read_image", {t["name"] for t in out[1]["result"]["tools"]})
            next_content = out[2]["result"]["content"]
            self.assertEqual([c["type"] for c in next_content], ["text", "text", "image"])
            self.assertEqual(next_content[2]["mimeType"], "image/png")
            self.assertEqual(next_content[2]["data"], media.canonical_base64(png))
            read_content = out[3]["result"]["content"]
            self.assertEqual([c["type"] for c in read_content], ["text", "text", "image"])
            self.assertEqual(read_content[2]["data"], media.canonical_base64(png))

            # Cleanup removes media/<key>/ once turn finishes or disconnects.
            adapter.disconnect()
            self.assertFalse((adapter.root / "media" / key).exists())

    def test_http_adapter_sends_openai_vision_and_fails_stage_media_on_400(self):
        png = make_png(rgb=(10, 20, 200))
        aid = "1" * 24
        att = att_meta(aid, png, name="pic.png")
        with tempfile.TemporaryDirectory() as tmp:
            mem = client.Memory(Path(tmp) / "mem")
            mem.root.mkdir()
            identity = {"room": "r1", "seat": "s1", "owner": "u1", "persona": "p1"}
            mem.initialize(identity)
            srv = FakeMediaServer({aid: (png, "image/png")})
            event = {"id": 40, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "describe", "attachments": [att]}
            job = {"id": "job-40", "seat": "s1", "channel": "ic", "text": "describe", "expires": time.time() + 60, "event": event}
            state = {
                "cursor": 1,
                "view": {
                    "id": "r1", "name": "Room", "accessRevision": 1, "eventsComplete": True,
                    "me": {"id": "s1", "name": "Bot", "role": "pl", "admin": "u1"},
                    "settings": {},
                    "events": [event],
                },
                "jobs": [job],
            }
            adapter = client.HTTPAdapter("http://127.0.0.1:9999/v1/chat/completions", "vision-m")
            sent_payloads = []

            def fake_http(_url, payload, **_kw):
                sent_payloads.append(payload)
                return {"choices": [{"message": {"content": '{"text":"蓝色方块"}'}}]}

            with patch.object(client, "request_json", side_effect=fake_http):
                client.process_once(srv, mem, adapter, "u1", client.HostPolicy({}), state=state)
            self.assertEqual(len(sent_payloads), 1)
            content = sent_payloads[0]["messages"][0]["content"]
            self.assertIsInstance(content, list)
            self.assertEqual([b["type"] for b in content], ["text", "text", "image_url"])
            self.assertTrue(content[2]["image_url"]["url"].startswith("data:image/png;base64,"))

            # A rejected multimodal request reports the actual status and image.
            for status in (400, 413):
                with self.subTest(status=status):
                    job2 = dict(job, id=f"job-{status}")
                    state2 = dict(state, jobs=[job2])
                    with patch.object(client, "request_json", side_effect=client.HTTPFailure(status)):
                        client.process_once(srv, mem, adapter, "u1", client.HostPolicy({}), state=state2)
                    failed_job, reason, stage = srv.failed_jobs[-1]
                    self.assertEqual(failed_job, job2["id"])
                    self.assertEqual(stage, "media")
                    self.assertIn(f"HTTP {status}", reason)
                    self.assertIn("pic.png", reason)
            self.assertEqual(len(srv.failed_jobs), 2)

    def test_portable_worker_read_image_enforces_acl_and_server_fail_job_media_fallback(self):
        png = make_png(rgb=(90, 90, 10))
        aid_pub = "2" * 24
        aid_sec = "3" * 24
        att_pub = att_meta(aid_pub, png, name="old_pub.png")
        att_sec = att_meta(aid_sec, png, name="secret_dm.png")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            identity = {"room": "r1", "seat": "s1", "owner": "u1", "persona": "p1"}
            mem.initialize(identity)
            adapter = client.FileAdapter(root / "ex", strict_access=True)
            adapter.bind(identity)
            adapter.access_revision = 5

            ev_old = {"id": 1, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "earlier", "attachments": [att_pub]}
            ev_dm = {"id": 2, "channel": "dm/other", "seat": "kp", "identity": "KP", "knowers": ["kp", "p2"], "text": "secret", "attachments": [att_sec]}
            ev_now = {"id": 30, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "刚才第1条图是什么"}
            view = {
                "id": "r1", "name": "Room", "accessRevision": 5, "eventsComplete": True,
                "me": {"id": "s1", "name": "Bot", "role": "pl", "admin": "u1"},
                "settings": {},
                "events": [ev_old, ev_dm, ev_now],
            }
            mem.sync(view, 10)
            job = {"id": "j-30", "seat": "s1", "channel": "ic", "text": ev_now["text"], "expires": time.time() + 60, "event": ev_now}
            adapter.sync_active([dict(job, step=0)])
            adapter.respond(dict(job, step=0), mem.context())
            key = adapter.exchange_key(dict(job, step=0))

            srv = FakeMediaServer({aid_pub: (png, "image/png"), aid_sec: (png, "image/png")})
            worker = portable.Worker(srv, {"agentId": "ag1", "owner": "u1", "persona": "p1"}, "tok", root, root, None, None)
            worker.ready = True
            worker.target = {"room": "r1", "seat": "s1", "generation": 1, "accessRevision": 5}
            worker.access_revision = 5
            worker.route = (mem, adapter)
            worker.verify_exchange = Mock(return_value=True)

            # Authorized historical image recall succeeds.
            recalled = worker.tool("read_image", {"key": key, "eventId": 1, "attachmentId": aid_pub, "includeData": True})
            self.assertEqual(recalled["id"], aid_pub)
            self.assertEqual(recalled["data"], media.canonical_base64(png))
            self.assertTrue(Path(recalled["localPath"]).is_file())

            # Unauthorized cross-DM image recall is strictly blocked!
            with self.assertRaisesRegex(ValueError, "无权"):
                worker.tool("read_image", {"key": key, "eventId": 2, "attachmentId": aid_sec})

        # Server.fail_job sends stage="media" and falls back to "generate" on 400 from older server.
        real_srv = client.Server("http://127.0.0.1:1")
        real_srv.lease = "lease-x"
        stages = []

        def fake_action(_op, data, _ident, **_kw):
            stages.append(data["stage"])
            if data["stage"] == "media":
                raise client.HTTPFailure(400)
            return {"ok": True}

        with patch.object(real_srv, "action", side_effect=fake_action):
            self.assertEqual(real_srv.fail_job("j1", "no vision", stage="media"), {"ok": True})
        self.assertEqual(stages, ["media", "generate"])

    def test_deepseek_qq_refuses_image_turn_and_reports_stage_media(self):
        png = make_png()
        aid = "9" * 24
        att = att_meta(aid, png, name="map_clue.png")
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "byoh-link.json"
            config = {"version": 1, "linkId": "1" * 32, "room": "r1", "seat": "s1", "exchange": tmp}
            link.write_text(json.dumps(config), encoding="utf-8")
            turn = {
                "key": "e" * 64,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-qq", "seat": "s1", "channel": "ic", "text": "图上有什么？",
                    "event": {"id": 88, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "图上有什么？", "attachments": [att]},
                },
                "context": {
                    "snapshot": {
                        "id": "r1", "name": "Room", "accessRevision": 2,
                        "me": {"id": "s1", "name": "Bot", "role": "pl"},
                        "events": [],
                    }
                },
            }
            ex = Mock()
            ex.poll.return_value = turn
            ex.fail = Mock()
            session = deepseek_qq.TableSession(link, config, ex)
            resp = session.call({"op": "next"})
            self.assertTrue(resp["ok"])
            self.assertIsNone(resp["turn"])
            self.assertIn("mediaUnsupported", resp)
            self.assertIn("map_clue.png", resp["mediaUnsupported"]["reason"])
            ex.fail.assert_called_once()
            self.assertEqual(ex.fail.call_args.kwargs["stage"], "media")

    def test_agent_setup_cli_read_image_subcommand(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp)
            (ex / portable.ROUTE).write_text("{}", encoding="utf-8")
            key = "a" * 64
            aid = "b" * 24
            emitted = []
            with (
                patch.object(portable, "exchange_tool", return_value={"id": aid, "localPath": "/tmp/x.png"}) as ipc,
                patch.object(agent_setup, "emit", side_effect=emitted.append),
            ):
                code = agent_setup.main([
                    "read-image", "--exchange", str(ex), "--key", key, "--event", "42", "--attachment", aid
                ])
            self.assertEqual(code, 0)
            ipc.assert_called_once_with(ex.resolve(), "read_image", {"key": key, "eventId": 42, "attachmentId": aid})
            self.assertEqual(emitted, [{"id": aid, "localPath": "/tmp/x.png"}])

    def test_persona_mcp_read_image_returns_image_content_without_master_card(self):
        png = make_png(rgb=(12, 34, 56))
        b64 = media.canonical_base64(png)
        aid = "f" * 24
        turn = {
            "key": "c" * 64,
            "target": {"room": "r1", "seat": "s1"},
            "job": {"id": "j-img", "seat": "s1", "channel": "ic", "text": "旧图"},
            "context": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp)
            spec = persona.mcp_server(ex, turn, allow_docs=False, allow_images=True)
            self.assertIsNotNone(spec)
            self.assertEqual(spec["name"], "byoh")
            self.assertIn("--allow-images", spec["args"])
            self.assertNotIn("--revision", spec["args"])

            # Verify _request exposes only read_image when reader is None.
            image_reader = Mock(
                return_value=[
                    {"type": "text", "text": "[图 #1 | event 5]"},
                    {"type": "image", "data": b64, "mimeType": "image/png"},
                ]
            )
            listed = persona._request({"method": "tools/list"}, None, image_reader=image_reader)
            self.assertEqual([t["name"] for t in listed["tools"]], ["read_image"])
            called = persona._request(
                {"method": "tools/call", "params": {"name": "read_image", "arguments": {"event": 5, "id": aid}}},
                None,
                image_reader=image_reader,
            )
            self.assertEqual(called["content"][1]["type"], "image")
            self.assertEqual(called["content"][1]["data"], b64)
            image_reader.assert_called_once_with(5, aid)

    def test_dsh_listen_fails_immediately_with_stage_media_on_non_vision_model(self):
        png = make_png()
        aid = "a" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = "e" * 64
            p1, r1 = media.materialize_image(root, key, filename=f"01_e9_{aid}.png", raw=png)
            turn = {
                "key": key,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-dsh-novision", "seat": "s1", "channel": "ic", "text": "看图",
                    "expires": time.time() + 60,
                    "event": {"id": 9, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "看图", "attachments": [att_meta(aid, png, name="nv.png")]},
                },
                "context": {
                    "snapshot": {"id": "r1", "name": "Room", "accessRevision": 1, "me": {"id": "s1", "name": "Bot", "role": "pl"}, "events": []},
                    "_media": {
                        "requested": 1, "delivered": 1,
                        "slots": [{
                            "slot": 1, "eventId": 9, "id": aid, "ord": 0, "name": "nv.png",
                            "mime": "image/png", "size": len(png), "sha256": hashlib.sha256(png).hexdigest(),
                            "channel": "ic", "sender": "Alice", "text": "看图", "tier": 1, "unseen": True,
                            "status": "delivered", "inlined": True, "localPath": p1, "relPath": r1,
                        }],
                        "failed": [], "omitted": [],
                        "hasTriggerFailure": False, "triggerFailureRetryable": False,
                    },
                },
            }

            class NoVisionACP:
                def __init__(self, _cfg, _root, check=lambda: None):
                    self.supports_images = False
                    self.sid = "s-nv"
                    self.awaiting_receipt = False
                    self.document_material = []

                def __enter__(self):
                    return self

                def __exit__(self, *_exc):
                    return False

                def open(self, _sid=None):
                    return ("p/m", ["p/m"])

            ex = Mock()
            ex.session = "sess-1"
            ex.fail = Mock()

            def poll(*, key=None, skip=(), target=None, require_verified=False, verify=None):
                if turn["key"] in skip:
                    raise wake.BridgeStopped("done")
                return turn

            ex.poll.side_effect = poll
            listener = wake.Listener(ex, {"agent": "dsh", "workspace": tmp, "session": None}, root)
            with patch.object(dsh, "ACP", NoVisionACP):
                dsh.listen(listener)

            self.assertEqual(listener.records[turn["key"]]["status"], "failed")
            self.assertEqual(listener.records[turn["key"]]["attempts"], 1)
            ex.fail.assert_called_once()
            self.assertEqual(ex.fail.call_args.kwargs["stage"], "media")
            self.assertIn("nv.png", ex.fail.call_args.args[1])

    def test_dsh_continuation_delivers_pixels_or_fails_before_prompt(self):
        trigger = {"id": 8, "channel": "ic", "text": "check"}
        png = make_png()
        aid = "6" * 24
        image_event = {
            "id": 9,
            "channel": "ic",
            "text": "",
            "attachments": [att_meta(aid, png, name="followup.png")],
        }
        for image_missing in (False, True):
            with self.subTest(image_missing=image_missing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                target = {"room": "r1", "seat": "s1"}
                job = {
                    "id": "continue-vision",
                    "step": 0,
                    "seat": "s1",
                    "channel": "ic",
                    "text": trigger["text"],
                    "event": trigger,
                    "expires": time.time() + 60,
                }
                snapshot = {"id": "r1", "accessRevision": 1, "events": [trigger]}
                initial = {
                    "key": "a" * 64, "target": target, "job": job,
                    "context": {"snapshot": snapshot},
                }
                following_job = dict(job, step=1)
                if image_missing:
                    following_job.update(event=image_event, text="")
                following_snapshot = dict(snapshot, events=[trigger, image_event])
                blobs = {} if image_missing else {aid: (png, "image/png")}
                delivery = media.prepare_turn_media(
                    FakeMediaServer(blobs), None, following_job, following_snapshot,
                    exchange_dir=root, turn_key="b" * 64,
                )
                following = {
                    "key": "b" * 64, "target": target, "job": following_job,
                    "context": {"snapshot": following_snapshot, "_media": delivery},
                }

                listener = Mock()
                listener.config = {"workspace": tmp, "session": None}
                listener.directory = root
                listener.stopped.return_value = False
                listener.exchange.poll.side_effect = (
                    lambda *, key=None, **kw: initial if key == initial["key"] else following
                )
                listener.exchange.receipt.side_effect = [
                    {"result": "continued"},
                    {"result": "published", "eventId": 10},
                ]
                with patch.object(dsh, "ACP") as acp:
                    peer = acp.return_value.__enter__.return_value
                    peer.sid = "same-session"
                    peer.supports_images = True
                    peer.prompt.side_effect = ['{"text":"first"}', '{"text":"second"}']
                    if image_missing:
                        with self.assertRaisesRegex(media.MediaError, "followup.png"):
                            dsh.play(listener, initial)
                        self.assertEqual(peer.prompt.call_count, 1)
                        self.assertEqual(listener.exchange.reply.call_count, 1)
                    else:
                        self.assertEqual(dsh.play(listener, initial), "published")
                        self.assertEqual(peer.prompt.call_count, 2)
                        self.assertEqual(peer.prompt.call_args.kwargs["images"][0]["bytes"], png)
                        self.assertEqual(listener.exchange.reply.call_count, 2)
                    peer.open.assert_called_once()

    def test_worker_step_prefetches_media_and_prunes_cache_on_reset(self):
        png = make_png(rgb=(42, 42, 42))
        aid = "7" * 24
        att = att_meta(aid, png, name="offline_clue.png")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            identity = {"room": "r1", "seat": "s1", "owner": "u1", "persona": "p1"}
            mem.initialize(identity)
            adapter = client.FileAdapter(root / "ex", strict_access=True)
            adapter.bind(identity)
            srv = FakeMediaServer({aid: (png, "image/png")})
            event = {"id": 60, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "离线发的图", "attachments": [att]}
            job = {"id": "j-60", "seat": "s1", "channel": "ic", "text": "离线发的图", "expires": time.time() + 60, "event": event}
            srv.state = Mock(return_value={
                "cursor": 5,
                "view": {
                    "id": "r1", "name": "Room", "accessRevision": 2, "eventsComplete": True,
                    "me": {"id": "s1", "name": "Bot", "role": "pl", "admin": "u1"},
                    "settings": {},
                    "events": [event],
                },
                "jobs": [job],
            })
            worker = portable.Worker(srv, {"agentId": "ag1", "owner": "u1", "persona": "p1"}, "tok", root, root, None, None)
            worker.needs_refresh = False
            worker.target = {"room": "r1", "seat": "s1", "admin": "u1", "owner": "u1", "persona": "p1", "generation": 1, "accessRevision": 2}
            worker.route = (mem, adapter)
            outcome, _ = worker.step(allow_wait=False)
            self.assertEqual(outcome, "ok")
            # Prefetched once during Phase 2 and reused by FileAdapter without re-downloading!
            self.assertEqual(srv.calls, [("r1", aid)])
            self.assertTrue(any((mem.root / "media-cache").iterdir()))
            # A published turn needs no prefetch on unrelated state updates.
            with patch.object(media, "prefetch_state_media", wraps=media.prefetch_state_media) as fetch:
                worker.step(allow_wait=False)
            fetch.assert_not_called()
            # reset_exchange purges both adapter media and memory media-cache.
            worker.reset_exchange()
            self.assertEqual(list((mem.root / "media-cache").iterdir()), [])


class LiveServerBridgeMediaIntegrationTests(unittest.TestCase):
    """End-to-end test against the real HTTP server: upload -> bridge lease download -> ACL -> pyz bundle."""

    def test_real_server_bridge_attachment_download_acl_and_pyz_stdlib_isolation(self):
        import subprocess
        import threading
        import server as srv_mod
        from tests.test_room import Player

        png = make_png(width=6, height=6, rgb=(18, 160, 240))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        db_path = root / "live.sqlite3"
        httpd = srv_mod.make_server("127.0.0.1", 0, db_path)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_port}"

        kp = Player(base)
        kp_me = kp.api("/api/register", {"name": "kp_live", "password": "pw123456"})["user"]
        other = Player(base)
        other.api("/api/register", {"name": "pl_live", "password": "pw123456"})
        created = kp.api("/api/rooms", {"name": "实测看图团"})
        rid = created["id"]
        invite = kp.api(f"/api/rooms/{rid}")["invite"]
        other.api("/api/join", {"invite": invite})

        # Create two AI seats: ai_allowed and ai_outsider.
        ai_a = kp.api(f"/api/rooms/{rid}/action", {"op": "seat.add", "data": {"name": "AI甲", "role": "pl"}, "id": "add-a"})
        ai_b = kp.api(f"/api/rooms/{rid}/action", {"op": "seat.add", "data": {"name": "AI乙", "role": "pl"}, "id": "add-b"})
        seat_a = ai_a.get("seat") or ai_a.get("id")
        seat_b = ai_b.get("seat") or ai_b.get("id")
        pair_a = kp.api(f"/api/rooms/{rid}/action", {"op": "seat.pair", "data": {"seat": seat_a}, "id": "pair-a"})
        pair_b = kp.api(f"/api/rooms/{rid}/action", {"op": "seat.pair", "data": {"seat": seat_b}, "id": "pair-b"})

        def connect_ai(code, subdir):
            bridge_srv = client.Server(base)
            self.addCleanup(bridge_srv.close)
            info = bridge_srv.pair_info(code)
            cred = bridge_srv.redeem(code, info)["credential"]
            ident = bridge_srv.identify(cred)
            mem = client.Memory(root / subdir)
            mem.root.mkdir()
            mem.initialize(ident)
            client.connect_seat(bridge_srv, cred, mem, ident)
            return bridge_srv, mem, ident

        srv_a, mem_a, _ = connect_ai(pair_a["code"], "mem_a")
        srv_b, mem_b, _ = connect_ai(pair_b["code"], "mem_b")

        # Upload image via raw binary POST as human KP.
        import urllib.request

        upload_req = urllib.request.Request(
            base + f"/api/rooms/{rid}/attachments",
            data=png,
            headers={
                "Content-Type": "image/png",
                "X-Filename": "opaque01.png",
                "X-Request-Id": "req-att-1",
                "Origin": base,
            },
            method="POST",
        )
        with kp.client.open(upload_req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            att = json.loads(resp.read().decode("utf-8"))["attachment"]

        # Create a private DM thread between KP and AI甲 only, then send pure-image message.
        dm = kp.api(
            f"/api/rooms/{rid}/action",
            {"op": "thread.create", "data": {"members": [seat_a]}, "id": "dm-a"},
        )
        sent = kp.api(
            f"/api/rooms/{rid}/action",
            {
                "op": "chat.send",
                "data": {"channel": dm["channel"], "text": "", "attachments": [att["id"]]},
                "id": "send-dm-img",
            },
        )

        # AI甲 (DM member) downloads the image cleanly with its bridge lease!
        adapter_a = client.FileAdapter(root / "ex_a", strict_access=True)
        client.process_once(srv_a, mem_a, adapter_a, kp_me["id"], client.HostPolicy({}))
        turn_a = mcp_stdio.tool(adapter_a.root, "next_turn", {})
        self.assertEqual(turn_a["_mediaDelivery"]["delivered"], 1)
        local_path = Path(turn_a["_mediaDelivery"]["slots"][0]["localPath"])
        fetched_bytes = local_path.read_bytes()
        self.assertTrue(fetched_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(hashlib.sha256(fetched_bytes).hexdigest(), att["sha256"])

        # AI乙 (NOT in DM thread) gets 403/404 when trying to download the DM attachment!
        with self.assertRaises(media.MediaError) as denied:
            media.fetch_attachment(srv_b, mem_b.root, rid, att, retry_transient=False)
        self.assertIn(denied.exception.code, ("forbidden", "not_found"))

        # Hiding the DM event causes subsequent download to fail (404) and sync prunes cache.
        kp.api(
            f"/api/rooms/{rid}/action",
            {"op": "timeline.edit", "data": {"event": sent["id"], "hide": True}, "id": "hide-dm"},
        )
        client.process_once(srv_a, mem_a, adapter_a, kp_me["id"], client.HostPolicy({}))
        self.assertEqual(list((mem_a.root / "media-cache").iterdir()), [])
        with self.assertRaises(media.MediaError) as gone:
            media.fetch_attachment(srv_a, mem_a.root, rid, att, retry_transient=False)
        self.assertIn(gone.exception.code, ("forbidden", "not_found"))

        # Verify byoh-agent.pyz includes bridge/media.py and runs stdlib-only with python -I.
        pyz = root / "byoh-agent.pyz"
        pyz.write_bytes(kp.api("/agent/byoh-agent.pyz"))
        check = subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(pyz)!r}); from bridge import media; assert media.MAX_ATTACHMENT_BYTES == 5*1024*1024"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_dsh_acp_read_handles_over_1mb_image_tool_frame_and_caps_text(self):
        import io
        import threading

        big_raw = make_png(width=4, height=4) + b"\x00" * (900 * 1024)
        big_b64 = media.canonical_base64(big_raw)
        self.assertGreater(len(big_b64), wake_transports.MAX_RESPONSE)
        frames = [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid-big",
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "tc-big",
                            "title": "mcp__byoh__read_image",
                            "kind": "other",
                            "status": "in_progress",
                            "rawInput": {"event": 2, "id": "b" * 24},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid-big",
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "tc-big",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "content",
                                    "content": {
                                        "type": "image",
                                        "mimeType": "image/png",
                                        "data": big_b64,
                                    },
                                }
                            ],
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid-big",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": '{"text":"读到大图了"}'},
                        },
                    },
                }
            ),
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}}),
        ]
        stream = io.BytesIO(("\n".join(frames) + "\n").encode("utf-8"))
        peer = dsh.ACP({"workspace": "."}, ".")
        peer.sid = "sid-big"
        peer.image_tool = True
        peer.send = lambda _msg: None
        peer.process = SimpleNamespace(stdout=stream)
        reader = threading.Thread(target=peer._read, daemon=True)
        reader.start()
        reader.join(timeout=5)
        self.assertFalse(reader.is_alive())
        reply = peer.call("session/prompt", sessionId="sid-big", prompt=[{"type": "text", "text": "hi"}])
        self.assertEqual(reply, '{"text":"读到大图了"}')

        # Cumulative assistant text still enforces the 1 MiB transport.MAX_RESPONSE cap.
        peer_cap = dsh.ACP({"workspace": "."}, ".")
        peer_cap.sid = "sid-cap"
        peer_cap.send = lambda _msg: None
        oversize = "a" * (wake_transports.MAX_RESPONSE + 10)
        peer_cap.frames.put(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": "sid-cap",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": oversize},
                        },
                    },
                }
            ).encode("utf-8")
        )
        with self.assertRaises(dsh.Error):
            peer_cap.call("session/prompt", sessionId="sid-cap", prompt=[{"type": "text", "text": "hi"}])

    def test_file_adapter_refreshes_retryable_tier1_media_failure_on_recovery(self):
        png = make_png()
        aid = "a" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            mem.initialize({"room": "r1", "seat": "s1", "persona": "p1", "owner": "u1"})
            adapter = client.FileAdapter(root / "ex", scope="sc1", strict_access=True)
            adapter.bind({"room": "r1", "seat": "s1", "persona": "p1", "owner": "u1"})
            adapter.access_revision = 1
            ev = {
                "id": 7,
                "channel": "ic",
                "seat": "u1",
                "identity": "Alice",
                "text": "看图",
                "attachments": [att_meta(aid, png, name="recover.png")],
            }
            job = {
                "id": "j-rec",
                "seat": "s1",
                "channel": "ic",
                "text": "看图",
                "event": ev,
                "expires": time.time() + 60,
                "wakeReason": "mention",
                "wakeBy": "human",
            }
            state = {
                "cursor": 1,
                "view": {
                    "id": "r1",
                    "accessRevision": 1,
                    "me": {"id": "s1", "role": "pl"},
                    "seats": [{"id": "s1", "name": "AI"}],
                    "events": [ev],
                    "eventsComplete": True,
                },
                "jobs": [job],
            }
            fail_server = Mock()
            fail_server.download_attachment = Mock(
                side_effect=client.HTTPFailure(503)
            )
            client.process_once(fail_server, mem, adapter, "u1", client.HostPolicy({}), state=state)
            key = adapter.exchange_key(job)
            self.assertTrue(client._needs_media_refresh(adapter.root, key))
            self.assertTrue(portable._has_local_work(adapter))
            turn1 = mcp_stdio.next_wake(adapter.root)
            self.assertTrue(turn1["context"]["_media"]["hasTriggerFailure"])
            self.assertTrue(turn1["context"]["_media"]["triggerFailureRetryable"])

            # Once the server recovers, the next process_once refreshes the existing request cleanly.
            ok_server = Mock()
            ok_server.download_attachment = Mock(return_value=(png, "image/png"))
            client.process_once(ok_server, mem, adapter, "u1", client.HostPolicy({}), state=state)
            self.assertFalse(client._needs_media_refresh(adapter.root, key))
            turn2 = mcp_stdio.next_wake(adapter.root)
            self.assertFalse(turn2["context"]["_media"]["hasTriggerFailure"])
            self.assertEqual(turn2["context"]["_media"]["delivered"], 1)
            self.assertEqual(len(turn2["context"]["_media"]["slots"]), 1)
            self.assertTrue(Path(turn2["context"]["_media"]["slots"][0]["localPath"]).is_file())

    def test_dsh_non_vision_host_omits_image_tool_and_upstream_vision_error_is_non_retryable(self):
        png = make_png()
        aid = "d" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ex = root / "ex"
            ex.mkdir()
            (ex / portable.ROUTE).write_text("{}", encoding="utf-8")
            wake_dir = root / "ex.wake"
            wake_dir.mkdir()
            ev_old = {
                "id": 1,
                "channel": "ic",
                "seat": "p1",
                "identity": "Alice",
                "text": "旧图",
                "attachments": [att_meta(aid, png, name="old.png")],
            }
            turn = {
                "key": "f" * 64,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-novis-hist",
                    "seat": "s1",
                    "channel": "ic",
                    "text": "刚才聊了什么",
                    "expires": time.time() + 60,
                    "event": {"id": 20, "channel": "ic", "seat": "p1", "identity": "Alice", "text": "刚才聊了什么"},
                },
                "context": {
                    "snapshot": {
                        "id": "r1",
                        "accessRevision": 1,
                        "me": {"id": "s1", "role": "pl"},
                        "events": [ev_old],
                    },
                    "_media": {
                        "requested": 0,
                        "delivered": 0,
                        "slots": [],
                        "failed": [],
                        "omitted": [{"eventId": 1, "id": aid, "ord": 0, "name": "old.png", "reason": "outside_inline_window"}],
                        "hasTriggerFailure": False,
                        "triggerFailureRetryable": False,
                    },
                },
            }
            opened_options = {}
            prompted_texts = []

            class NonVisionACP:
                def __init__(self, config, sess_root, check=lambda: None, **kw):
                    self.supports_images = False
                    self.sid = "sid-nv"
                    self.document_material = []
                    self.document_reads = 0
                    self.awaiting_receipt = False
                    self.check = check
                    self.image_tool = False

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    pass

                def open(self, sid=None, **options):
                    opened_options.update(options)
                    self.image_tool = bool(options.get("allow_images") and self.supports_images)
                    return ("test/text-only", ["test/text-only"])

                def prompt(self, text, *, images=None):
                    prompted_texts.append(text)
                    return '{"text":"纯文本回复"}'

            class DummyEx:
                def __init__(self):
                    self.directory = ex
                    self.replied = []

                def poll(self, **kw):
                    return turn

                def reply(self, t, answer):
                    self.replied.append(answer)

                def receipt(self, t):
                    return {"result": "published", "eventId": 21}

            ex_obj = DummyEx()
            listener = wake.Listener(ex_obj, {"agent": "dsh", "workspace": str(root), "session": None, "model": "test/text-only"}, wake_dir)
            with patch.object(dsh, "ACP", NonVisionACP):
                outcome = dsh.play(listener, turn)
            self.assertEqual(outcome, "published")
            self.assertNotIn("document_server", opened_options)
            self.assertNotIn("allow_images", opened_options)
            self.assertTrue(prompted_texts)
            self.assertNotIn("mcp__byoh__read_image", prompted_texts[0])

        # Upstream model rejecting images on session/prompt raises non-retryable MediaError.
        peer = dsh.ACP({"workspace": "."}, ".")
        peer.sid = "sid-err"
        peer.supports_images = True
        peer.send = lambda _msg: None
        peer.frames.put(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "model does not support image inputs"},
                }
            ).encode("utf-8")
        )
        with self.assertRaises(media.MediaError) as err:
            peer.prompt(
                "describe",
                images=[{"eventId": 9, "id": aid, "ord": 0, "name": "nv.png", "mime": "image/png", "bytes": png}],
            )
        self.assertEqual(err.exception.code, "model_no_vision")
        self.assertFalse(err.exception.retryable)
        self.assertIn("nv.png", str(err.exception))

    def test_worker_read_image_continue_step_job_scope_and_race_zero_residue(self):
        png = make_png()
        aid = "e" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            mem.initialize({"room": "r1", "seat": "s1", "persona": "p1", "owner": "u1"})
            adapter = client.FileAdapter(root / "ex", scope="sc1", strict_access=True)
            adapter.bind({"room": "r1", "seat": "s1", "persona": "p1", "owner": "u1"})
            adapter.access_revision = 3

            ev_img = {
                "id": 2,
                "channel": "ic",
                "seat": "u1",
                "identity": "Alice",
                "text": "线索",
                "attachments": [att_meta(aid, png, name="clue.png")],
            }
            snap = {
                "id": "r1",
                "accessRevision": 3,
                "me": {"id": "s1", "role": "pl"},
                "events": [ev_img],
                "eventsComplete": True,
            }
            client.atomic_json(mem.root / "snapshot.json", snap)
            job0 = {"id": "j-cont", "step": 0, "seat": "s1", "channel": "ic", "text": "先查", "event": {"id": 5, "channel": "ic", "text": "先查"}}
            job1 = {"id": "j-cont", "step": 1, "seat": "s1", "channel": "ic", "text": "再看", "event": {"id": 5, "channel": "ic", "text": "再看"}}
            key0 = adapter.exchange_key(job0)
            key1 = adapter.exchange_key(job1)
            adapter.respond(job1, {"snapshot": snap})
            adapter.sync_active([job1])

            srv = Mock()
            srv.lease = "lease-1"
            srv.download_attachment = Mock(return_value=(png, "image/png"))
            worker = portable.Worker(srv, {"agentId": "a1", "owner": "u1", "persona": "p1"}, "tok", root, root / "agent", None, None)
            worker.route = (mem, adapter)
            worker.ready = True
            worker.target = {"room": "r1", "seat": "s1", "generation": 1, "accessRevision": 3}
            worker.access_revision = 3
            worker.verify_exchange = lambda: True

            # Verify persona.mcp_server includes continuation scope flags.
            spec = persona.mcp_server(
                root / "ex",
                {"key": key0, "target": worker.target, "job": job0, "context": {"snapshot": snap}},
                allow_docs=False,
                allow_images=True,
            )
            self.assertIn("--job-id", spec["args"])
            self.assertIn("j-cont", spec["args"])

            # Step 0's key0 resolves active Step 1 via matching jobScope.
            scope = {"jobId": "j-cont", "channel": "ic", "room": "r1", "seat": "s1", "accessRevision": 3}
            res = worker._read_image({"key": key0, "eventId": 2, "attachmentId": aid, "includeData": True, "jobScope": scope})
            self.assertEqual(res["id"], aid)
            self.assertIn(key1, res["localPath"])
            self.assertTrue(Path(res["localPath"]).is_file())

            # Wrong jobId or finished job is strictly rejected.
            with self.assertRaises(ValueError):
                worker._read_image({"key": key0, "eventId": 2, "attachmentId": aid, "jobScope": dict(scope, jobId="other-job")})
            adapter.sync_active([])
            with self.assertRaises(ValueError):
                worker._read_image({"key": key0, "eventId": 2, "attachmentId": aid, "jobScope": scope})

            # Race test: reset_exchange() during Phase 2 leaves ZERO files in media-cache and media/<key>/.
            media.prune_cache(mem.root, [])
            adapter.respond(job1, {"snapshot": snap})
            adapter.sync_active([job1])
            worker.ready = True
            worker.access_revision = 3

            def racing_download(rid, att_id, lease=None):
                with worker.lock:
                    worker.reset_exchange()
                return (png, "image/png")

            srv.download_attachment = racing_download
            with self.assertRaises(portable.ExchangeDeadline):
                worker._read_image({"key": key1, "eventId": 2, "attachmentId": aid, "includeData": True})
            cache_dir = mem.root / "media-cache"
            self.assertEqual(list(cache_dir.iterdir()) if cache_dir.is_dir() else [], [])
            media_dir = adapter.root / "media"
            self.assertEqual(list(media_dir.iterdir()) if media_dir.is_dir() else [], [])

            # Lock-free prefetch writes nothing to media-cache until Phase 3 lock commit.
            srv.download_attachment = Mock(return_value=(png, "image/png"))
            prefetched = media.prefetch_state_media(srv, mem.root, {"view": snap, "jobs": [job0]})
            self.assertEqual(list(cache_dir.iterdir()) if cache_dir.is_dir() else [], [])
            self.assertIsInstance(prefetched, dict)

    def test_codex_duplicate_read_images_preserves_slot_alignment(self):
        png1 = make_png(rgb=(200, 10, 10))
        png2 = make_png(rgb=(10, 200, 10))
        aid1 = "1" * 24
        aid2 = "2" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = "9" * 64
            p1, r1 = media.materialize_image(root, key, filename=f"01_e5_{aid1}.png", raw=png1)
            p2, r2 = media.materialize_image(root, key, filename=f"recall_e1_{aid2}.png", raw=png2)
            slot1 = {
                "slot": 1,
                "eventId": 5,
                "id": aid1,
                "ord": 0,
                "name": "a.png",
                "mime": "image/png",
                "size": len(png1),
                "sha256": hashlib.sha256(png1).hexdigest(),
                "channel": "ic",
                "sender": "Alice",
                "text": "最新图",
                "tier": 1,
                "unseen": True,
                "localPath": p1,
                "relPath": r1,
            }
            recalled2 = {
                "eventId": 1,
                "id": aid2,
                "ord": 0,
                "name": "b.png",
                "mime": "image/png",
                "size": len(png2),
                "sha256": hashlib.sha256(png2).hexdigest(),
                "channel": "ic",
                "sender": "Alice",
                "text": "旧图",
                "localPath": p2,
                "relPath": r2,
            }
            turn = {
                "key": key,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-codex-dup",
                    "seat": "s1",
                    "channel": "ic",
                    "text": "对比两张图",
                    "event": {"id": 5, "channel": "ic", "text": "对比两张图", "attachments": [att_meta(aid1, png1, name="a.png")]},
                },
                "context": {
                    "snapshot": {
                        "id": "r1",
                        "accessRevision": 1,
                        "me": {"id": "s1", "role": "pl"},
                        "events": [
                            {"id": 1, "channel": "ic", "text": "旧图", "attachments": [att_meta(aid2, png2, name="b.png")]},
                            {"id": 5, "channel": "ic", "text": "对比两张图", "attachments": [att_meta(aid1, png1, name="a.png")]},
                        ],
                    },
                    "_media": {
                        "requested": 1,
                        "delivered": 1,
                        "slots": [slot1],
                        "failed": [],
                        "omitted": [{"eventId": 1, "id": aid2, "ord": 0, "name": "b.png", "reason": "outside_inline_window"}],
                        "hasTriggerFailure": False,
                        "triggerFailureRetryable": False,
                    },
                },
            }
            read_calls = []
            seen_cmds = []
            seen_prompts = []

            def fake_read_image(_turn, ev_id, att_id):
                read_calls.append((ev_id, att_id))
                return recalled2

            def fake_run(cmd, cwd, cancel, *, prompt, timeout, **kw):
                seen_cmds.append(list(cmd))
                seen_prompts.append(json.loads(prompt.decode("utf-8")))
                out_idx = cmd.index("--output-last-message") + 1
                if len(seen_cmds) == 1:
                    Path(cmd[out_idx]).write_text(
                        json.dumps({"text": json.dumps({"read_images": [{"event": 5, "id": aid1}, {"event": 1, "id": aid2}]})}),
                        encoding="utf-8",
                    )
                else:
                    Path(cmd[out_idx]).write_text(
                        json.dumps({"text": json.dumps({"text": "图1红图2绿"})}),
                        encoding="utf-8",
                    )
                return 0, json.dumps({"type": "turn.completed"}).encode("utf-8"), b""

            cfg = {"agent": "codex", "executable": "codex", "_read_image": fake_read_image}
            with patch.object(wake_transports, "_codex_route", return_value=(None, None)), \
                 patch.object(wake_transports, "_find_codex", return_value="codex"), \
                 patch.object(wake_transports, "_codex_argv", return_value=["codex"]), \
                 patch.object(wake_transports, "_run_process", side_effect=fake_run):
                ans = wake_transports._codex(cfg, turn, threading.Event())
            self.assertEqual(ans["text"], "图1红图2绿")
            # Already-inlined (5, aid1) was NOT redundantly fetched.
            self.assertEqual(read_calls, [(1, aid2)])
            # Round 2 passes exactly 2 --image args and recalled_media starts cleanly at slot 2!
            round2_imgs = [a for a in seen_cmds[1] if a.startswith("--image=")]
            self.assertEqual(round2_imgs, [f"--image={p1}", f"--image={p2}"])
            self.assertEqual(len(seen_prompts[1]["recalled_media"]), 1)
            self.assertEqual(seen_prompts[1]["recalled_media"][0]["slot"], 2)
            self.assertEqual(seen_prompts[1]["recalled_media"][0]["id"], aid2)

    def test_deepseek_qq_fail_retry_and_ooc_image_does_not_block_ic(self):
        png = make_png()
        aid = "3" * 24
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "link.json"
            cfg = {"linkId": "L1", "room": "r1", "seat": "s1", "cards": []}
            link.write_text(json.dumps(cfg), encoding="utf-8")

            # Fallback scan: OOC image does NOT block an IC plain-text turn.
            ic_turn = {
                "key": "a" * 64,
                "target": {"room": "r1", "seat": "s1"},
                "job": {"id": "j-ic", "seat": "s1", "channel": "ic", "text": "纯文本", "event": {"id": 10, "channel": "ic", "text": "纯文本"}},
                "context": {
                    "snapshot": {
                        "id": "r1",
                        "accessRevision": 1,
                        "me": {"id": "s1", "role": "pl"},
                        "events": [
                            {"id": 9, "channel": "ooc", "seat": "u1", "text": "闲聊图", "attachments": [att_meta(aid, png, name="ooc.png")]},
                            {"id": 10, "channel": "ic", "seat": "u1", "text": "纯文本"},
                        ],
                    }
                },
            }
            self.assertEqual(deepseek_qq._blocking_turn_images(ic_turn), [])

            # When fail_fn returns None transiently, TableSession retries on next poll until non-None.
            img_turn = {
                "key": "b" * 64,
                "target": {"room": "r1", "seat": "s1"},
                "job": {
                    "id": "j-img",
                    "seat": "s1",
                    "channel": "ic",
                    "text": "看图",
                    "event": {"id": 11, "channel": "ic", "text": "看图", "attachments": [att_meta(aid, png, name="qq.png")]},
                },
                "context": {"snapshot": {"id": "r1", "accessRevision": 1, "me": {"id": "s1", "role": "pl"}, "events": []}},
            }
            fail_results = iter([None, {"ok": True}, {"ok": True}])
            fail_calls = []

            class FakeEx:
                def poll(self, **kw):
                    return img_turn

                def fail(self, turn, reason, *, stage="generate"):
                    fail_calls.append(stage)
                    return next(fail_results)

            session = deepseek_qq.TableSession(link, cfg, FakeEx())
            r1 = session.call({"op": "next"})
            r2 = session.call({"op": "next"})
            r3 = session.call({"op": "next"})
            self.assertIn("mediaUnsupported", r1)
            self.assertIn("mediaUnsupported", r2)
            self.assertIn("mediaUnsupported", r3)
            # Called twice (first failed with None -> retried -> second returned {"ok": True} -> cached on 3rd).
            self.assertEqual(fail_calls, ["media", "media"])

    def test_p2_sha256_in_summary_prompt_budget_media_priority_and_path_hardening(self):
        png1 = make_png(rgb=(10, 20, 30))
        png2 = make_png(rgb=(240, 230, 220))
        aid = "4" * 24
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = "5" * 64
            # materialize_image rejects traversal & path separators.
            for bad_name in ("../escape.png", "sub/a.png", "sub\\a.png", "..", ".", ""):
                with self.assertRaises(media.MediaError):
                    media.materialize_image(root, key, filename=bad_name, raw=png1)

            # public_delivery_summary includes sha256, and MCP next_turn rejects tampered PNG bytes!
            p1, r1 = media.materialize_image(root, key, filename=f"01_e1_{aid}.png", raw=png1)
            summary = media.public_delivery_summary(
                {
                    "requested": 1,
                    "delivered": 1,
                    "slots": [
                        {
                            "slot": 1,
                            "eventId": 1,
                            "id": aid,
                            "ord": 0,
                            "name": "ok.png",
                            "mime": "image/png",
                            "size": len(png1),
                            "sha256": hashlib.sha256(png1).hexdigest(),
                            "channel": "ic",
                            "sender": "Alice",
                            "text": "t",
                            "tier": 1,
                            "localPath": p1,
                            "relPath": r1,
                        }
                    ],
                    "failed": [],
                    "omitted": [],
                },
                include_paths=True,
            )
            self.assertEqual(summary["slots"][0]["sha256"], hashlib.sha256(png1).hexdigest())
            # Tamper local file with a different valid PNG (wrong sha256):
            Path(p1).write_bytes(png2)
            blocks = mcp_stdio._mcp_content(
                "next_turn",
                {
                    "key": key, "_mediaDelivery": summary,
                    "job": {"event": {"id": 1, "attachments": [att_meta(aid, png1)]}},
                },
                lambda _n, _a: (_ for _ in ()).throw(ValueError("offline")),
            )
            self.assertFalse(any(b.get("type") == "image" for b in blocks))
            self.assertTrue(any("ok.png" in b.get("text", "") for b in blocks if b.get("type") == "text"))
            delivered = json.loads(blocks[0]["text"])
            self.assertEqual(delivered["_mediaDelivery"]["delivered"], 0)
            self.assertEqual(delivered["job"]["event"]["attachments"][0]["status"], "failed")
            self.assertNotIn("localPath", delivered["job"]["event"]["attachments"][0])

            # Tight PROMPT_BUDGET keeps context.media even when game/modules/seats are huge!
            huge_modules = [
                {"id": f"m{i}", "name": f"Mod {i}", "public": True, "text": "x" * 1200}
                for i in range(40)
            ]
            huge_turn = {
                "key": key,
                "job": {"id": "j-big", "seat": "s1", "channel": "ic", "text": "看图"},
                "context": {
                    "snapshot": {
                        "id": "r1",
                        "accessRevision": 1,
                        "me": {"id": "s1", "role": "pl"},
                        "events": [{"id": 1, "channel": "ic", "text": "看图"}],
                        "modules": huge_modules,
                        "seats": [{"id": f"seat{i}", "name": "N" * 120} for i in range(80)],
                        "game": {"cards": [{"id": f"c{i}", "name": "C" * 80, "public": True, "notes": "Z" * 800} for i in range(40)]},
                    },
                    "_media": {
                        "requested": 1,
                        "delivered": 1,
                        "slots": summary["slots"],
                        "failed": [],
                        "omitted": [{"eventId": 99, "id": "8" * 24, "ord": 0, "reason": "outside_inline_window"}],
                    },
                },
            }
            projected = json.loads(wake_transports._prompt(huge_turn, omit_trigger=True).decode("utf-8"))
            self.assertIn("media", projected["context"])
            self.assertEqual(projected["context"]["media"]["delivered"], 1)
            huge_turn["context"]["_media"]["omitted"] = [
                {
                    "eventId": evt,
                    "id": f"{evt:024x}",
                    "ord": 0,
                    "name": "大" * 90 + ".png",
                    "reason": "outside_inline_window",
                }
                for evt in range(1, 1001)
            ]
            projected = json.loads(wake_transports._prompt(huge_turn, omit_trigger=True))
            self.assertEqual(projected["context"]["media"]["slots"][0]["id"], aid)
            self.assertEqual(projected["context"]["media"]["omitted"][0]["eventId"], 1000)

            # prune_cache tolerates an individual remove_file error and still cleans other stale files.
            cache = root / "mem_prune" / "media-cache"
            cache.mkdir(parents=True)
            bad_file = cache / ("aaaaaaaa_" + "1" * 24 + ".bin")
            ok_file = cache / ("bbbbbbbb_" + "2" * 24 + ".bin")
            bad_file.write_bytes(b"x")
            ok_file.write_bytes(b"y")
            orig_remove = client.remove_file

            def flaky_remove(path):
                if Path(path) == bad_file:
                    raise client.BridgeError("broken symlink")
                return orig_remove(path)

            with patch.object(client, "remove_file", side_effect=flaky_remove):
                media.prune_cache(root / "mem_prune", [])
            self.assertFalse(ok_file.exists())


if __name__ == "__main__":
    unittest.main()
