import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, deepseek_qq, portable, wake
from storage import uid


class TableSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.link = self.root / "byoh-link.json"
        self.config = {"linkId": "c" * 32, "room": "room-A", "seat": "seat-A"}
        client.atomic_json(self.link, self.config)
        self.turn = {
            "key": "a" * 64,
            "target": {"room": "room-A", "seat": "seat-A", "generation": 1},
            "job": {
                "id": "test-1",
                "seat": "seat-A",
                "channel": "ic",
                "text": "public question",
                "event": {"channel": "ic", "text": "public question"},
            },
            "context": {
                "master_card": {
                    "text": "master personality",
                    "documents": True,
                    "path": str(self.root / "private.md"),
                },
                "shared_persona": {"notes": "shared personality"},
                "persona": {
                    "notes": "seat persona",
                    "growth": [
                        {"text": "unverified growth"},
                        {
                            "text": "valid growth",
                            "source": {"room": "room-A", "event": 1, "channel": "ic"},
                        },
                        {
                            "text": "wrong thread growth",
                            "source": {
                                "room": "room-A",
                                "event": 2,
                                "channel": "dm/one",
                            },
                        },
                    ],
                },
                "campaign": {
                    "notes": "campaign notes",
                    "facts": [
                        {"text": "unverified fact"},
                        {
                            "text": "other campaign fact",
                            "source": {"room": "room-B", "event": 1, "channel": "ic"},
                        },
                        {
                            "text": "hidden fact",
                            "source": {"room": "room-A", "event": 4, "channel": "ic"},
                        },
                    ],
                },
                "snapshot": {
                    "id": "room-A",
                    "me": {"id": "seat-A", "role": "pl"},
                    "accessRevision": 4,
                    "events": [
                        {"channel": "ic", "id": 1, "text": "visible table talk"},
                        {"channel": "dm/one", "id": 2, "text": "private whisper"},
                        {
                            "channel": "ic",
                            "id": 3,
                            "knowers": ["other"],
                            "text": "limited chat",
                        },
                        {
                            "channel": "ic",
                            "id": 4,
                            "text": "hidden event",
                            "hidden": True,
                        },
                    ],
                },
            },
        }
        self.exchange = Mock()
        self.exchange.poll.return_value = self.turn
        self.exchange.reply.return_value = {"queued": True}
        self.session = deepseek_qq.TableSession(self.link, self.config, self.exchange)

    def test_projected_cards_and_stale_authorization(self):
        card = self.root / "card.md"
        card.write_text("old card", encoding="utf-8-sig")
        self.config["memoryCards"] = [str(card)]
        client.atomic_json(self.link, self.config)
        first = self.session.call({"op": "next"})["turn"]
        self.assertEqual(first["material"]["cards"]["memory"], ["old card"])
        material = json.dumps(first["material"])
        self.assertIn("visible table talk", material)
        for allowed in (
            "master personality",
            "shared personality",
            "seat persona",
            "campaign notes",
            "valid growth",
        ):
            self.assertIn(allowed, material)
        for forbidden in (
            "private whisper",
            "limited chat",
            "unverified growth",
            "unverified fact",
            "wrong thread growth",
            "other campaign fact",
            "hidden fact",
            "hidden event",
            str(self.root),
        ):
            self.assertNotIn(forbidden, material)
        card.write_text("updated locally", encoding="utf-8")
        self.assertEqual(
            self.session.call({"op": "next"})["turn"]["material"]["cards"]["memory"],
            ["updated locally"],
        )
        self.turn["target"]["generation"] += 1
        with self.assertRaises(ValueError):
            self.session.call(
                {"op": "reply", "key": first["key"], "response": {"text": "stale"}}
            )
        self.exchange.reply.assert_not_called()

    def test_private_and_wrong_room_or_seat_are_never_offered(self):
        for field in ("seat", "room"):
            with self.subTest(field=field):
                self.turn["target"][field] += "x"
                self.assertIsNone(self.session.call({"op": "next"})["turn"])
                self.turn["target"][field] = self.config[field]
        self.turn["job"]["channel"] = "dm/secret"
        self.assertIsNone(self.session.call({"op": "next"})["turn"])
        self.turn["job"]["channel"] = "ic"
        self.turn["job"]["event"]["audience"] = ["seat-A"]
        self.assertIsNone(self.session.call({"op": "next"})["turn"])

    def test_unlink_invalidates_pending_reply_and_disallows_routing_by_model(self):
        first = self.session.call({"op": "next"})["turn"]
        self.link.unlink()
        with self.assertRaises(client.BridgeError):
            self.session.call(
                {"op": "reply", "key": first["key"], "response": {"text": "too late"}}
            )
        self.exchange.reply.assert_not_called()
        with self.assertRaises(ValueError):
            deepseek_qq.table_reply(
                {
                    "text": "no",
                    "intents": [{"op": "chat.send", "data": {"channel": "ic"}}],
                }
            )

    def test_fresh_helper_distinguishes_authority_refresh_from_withdrawal(self):
        client.atomic_json(self.root / portable.ROUTE, {})
        for legacy in (False, True):
            exchange = wake.Exchange(self.root)
            session = deepseek_qq.TableSession(self.link, self.config, exchange)
            answers = (
                [
                    ValueError("unknown tool"),
                    {"status": "waiting", "target": self.turn["target"]},
                    {"status": "ready", "waiting": True},
                ]
                if legacy
                else [
                    {
                        "session": "worker",
                        "target": self.turn["target"],
                        "uncertain": state,
                        "turn": None,
                    }
                    for state in (True, False)
                ]
            )
            with (
                self.subTest(legacy=legacy),
                patch.object(portable, "ipc_connection", side_effect=answers),
            ):
                with self.assertRaises(wake.BridgeUnverified):
                    session.call({"op": "next"})
                self.assertEqual(
                    session.call({"op": "next"}), {"ok": True, "turn": None}
                )

    def test_status_of_removed_exchange_keeps_saved_binding_visible(self):
        (self.root / "src").mkdir()
        (self.root / "src/bridge.js").touch()
        client.atomic_json(self.root / "package.json", {"name": "qq-bridge"})
        (self.root / "state").mkdir()
        client.atomic_json(
            self.root / "state/byoh-link.json",
            dict(
                self.config,
                exchange=str(self.root / "missing"),
                conversation="private:789",
            ),
        )
        status = deepseek_qq.binding_command(
            "qq-status", ["--bridge-dir", str(self.root)], None, None
        )
        self.assertTrue(status["linked"])
        self.assertFalse(status["seatReady"] or status["qqListener"])

    def test_kp_public_material_leaks_zero_hidden_npcs_private_cards_fog_or_requests(self):
        import game as game_mod
        import scenes as scenes_mod

        kp = {"id": "kp-seat", "name": "守秘人", "role": "kp", "permissions": []}
        pl = {"id": "pl-seat", "name": "调查员", "role": "pl", "permissions": []}
        room = {
            "seats": {kp["id"]: kp, pl["id"]: pl},
            "settings": {"teamHP": "fuzzy", "cardApproval": True},
        }
        emit = lambda *_a, **_kw: None
        # KP-created hidden NPC defaults seat=kp-seat and has no "hidden" key in game.project().
        npc_id = "npc-cultist"
        game_mod.apply(
            room,
            kp,
            "game.card_create",
            {"id": npc_id, "npc": True, "name": "邪教祭司"},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": npc_id, "change": {"kind": "appearance", "value": "HIDDEN_CULTIST_APPEARANCE"}},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {
                "card": npc_id,
                "change": {
                    "kind": "import",
                    "core": {"HP": 15, "SECRET_CULT_STAT": 88},
                    "archive": {"阴谋": "HIDDEN_CULT_ARCHIVE"},
                },
            },
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": npc_id, "change": {"kind": "status", "name": "暗影伪装", "public": False}},
            emit,
        )
        # KP also owns a PC card with private core/archive/status + public status, and PL owns a PC card.
        game_mod.apply(
            room,
            kp,
            "game.card_create",
            {"id": kp["id"], "seat": kp["id"], "npc": False, "name": "守秘人化身"},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": kp["id"], "change": {"kind": "appearance", "value": "公开黑袍"}},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {
                "card": kp["id"],
                "change": {
                    "kind": "import",
                    "core": {"HP": 10, "HPMax": 10, "KP_OWN_SECRET": 77},
                    "archive": {"笔记": "KP_OWN_PRIVATE_ARCHIVE"},
                },
            },
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": kp["id"], "change": {"kind": "status", "name": "淋雨", "public": True}},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": kp["id"], "change": {"kind": "status", "name": "私密诅咒", "public": False}},
            emit,
        )
        game_mod.apply(
            room,
            pl,
            "game.card_create",
            {"id": pl["id"], "seat": pl["id"], "npc": False, "name": "调查员苏婉"},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": pl["id"], "change": {"kind": "appearance", "value": "手持油灯"}},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {
                "card": pl["id"],
                "change": {
                    "kind": "import",
                    "core": {"HP": 8, "HPMax": 12, "PL_SECRET_SKILL": 95},
                    "archive": {"秘密": "PL_PRIVATE_ARCHIVE"},
                },
            },
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": pl["id"], "change": {"kind": "status", "name": "警戒", "public": True}},
            emit,
        )
        game_mod.apply(
            room,
            kp,
            "game.change",
            {"card": pl["id"], "change": {"kind": "status", "name": "秘密恐惧", "public": False}},
            emit,
        )
        # Pending change request containing private edit details.
        req_res = game_mod.apply(
            room,
            pl,
            "game.change",
            {"card": pl["id"], "change": {"kind": "archive", "key": "绝密", "value": "PENDING_REQ_SECRET"}},
            emit,
        )
        self.assertTrue(req_res["pending"])
        # Hidden initiative unit + map scene with fogged & hidden-unit tokens/marks.
        game_mod.apply(room, kp, "game.mode", {"mode": "combat"}, emit)
        hidden_unit = "unit-hidden-cultist"
        game_mod.apply(
            room,
            kp,
            "game.unit",
            {"id": hidden_unit, "name": "隐形潜伏者", "score": 20, "hidden": True, "card": npc_id},
            emit,
        )
        map_id = scenes_mod.apply(
            room, kp, "scene.create", {"kind": "map", "name": "黑水宅邸", "visibility": "all"}, emit
        )["id"]
        scenes_mod.apply(room, kp, "scene.settings", {"scene": map_id, "fog": True}, emit)
        scenes_mod.apply(
            room,
            kp,
            "scene.token",
            {
                "scene": map_id,
                "name": "FOGGED_HIDDEN_TOKEN",
                "x": 90,
                "y": 90,
                "initiative": hidden_unit,
                "visibility": "all",
            },
            emit,
        )
        scenes_mod.apply(
            room,
            kp,
            "scene.mark",
            {"scene": map_id, "x": 85, "y": 85, "text": "FOGGED_SECRET_MARK", "kind": "mark"},
            emit,
        )
        scenes_mod.apply(
            room,
            kp,
            "scene.mark",
            {"scene": map_id, "x": 20, "y": 20, "text": "KP_ONLY_SECRET_MARK", "kind": "secret"},
            emit,
        )

        kp_turn = {
            "key": "b" * 64,
            "target": {"room": "room-A", "seat": kp["id"], "generation": 1},
            "job": {
                "id": "kp-qq-job",
                "seat": kp["id"],
                "channel": "ic",
                "text": "雨声渐大。",
                "event": {"id": 1, "channel": "ic", "text": "雨声渐大。"},
            },
            "context": {
                "snapshot": {
                    "id": "room-A",
                    "me": dict(kp),
                    "events": [{"id": 1, "channel": "ic", "text": "雨声渐大。"}],
                    "game": game_mod.project(room, kp),
                    "scenes": scenes_mod.project(room, kp),
                    "modules": [{"id": "m1", "name": "模组", "kind": "scenario", "text": "KP_MOD_SECRET"}],
                    "npcAliases": ["邪教祭司"],
                }
            },
        }
        material = deepseek_qq.public_material(kp_turn)
        self.assertIsNotNone(material)
        snap = material["context"]["snapshot"]
        dumped = json.dumps(material, ensure_ascii=False)
        for forbidden in (
            "邪教祭司",
            "HIDDEN_CULTIST_APPEARANCE",
            "SECRET_CULT_STAT",
            "HIDDEN_CULT_ARCHIVE",
            "暗影伪装",
            "KP_OWN_SECRET",
            "KP_OWN_PRIVATE_ARCHIVE",
            "私密诅咒",
            "PL_SECRET_SKILL",
            "PL_PRIVATE_ARCHIVE",
            "秘密恐惧",
            "PENDING_REQ_SECRET",
            "隐形潜伏者",
            "FOGGED_HIDDEN_TOKEN",
            "FOGGED_SECRET_MARK",
            "KP_ONLY_SECRET_MARK",
            "KP_MOD_SECRET",
        ):
            self.assertNotIn(forbidden, dumped)
        self.assertNotIn("requests", snap["game"])
        self.assertEqual({c["id"] for c in snap["game"]["cards"]}, {kp["id"], pl["id"]})
        for card in snap["game"]["cards"]:
            self.assertTrue({"core", "archive", "resources", "resourceKeys", "hp", "hpMax"}.isdisjoint(card))
        kp_card = next(c for c in snap["game"]["cards"] if c["id"] == kp["id"])
        self.assertEqual(kp_card["statuses"], [{"name": "淋雨"}])
        self.assertEqual(snap["scene"]["id"], map_id)
        self.assertNotIn("tokens", snap["scene"])
        self.assertNotIn("marks", snap["scene"])


@unittest.skipUnless(
    os.environ.get("BYOH_TEST_QQ_BRIDGE"),
    "set BYOH_TEST_QQ_BRIDGE to the compatible peer source for native QQ fixture",
)
class NativeQQBridgeTests(unittest.TestCase):
    def run_peer(self, mode, conversation="group:456"):
        # Import only the helper and use its temporary server/profile. Production config and state are never copied.
        from test_portable_bridge import PortableBridgeTests

        source = Path(os.environ["BYOH_TEST_QQ_BRIDGE"]).resolve()
        self.assertTrue(
            (source / "node_modules").is_dir(),
            "install the peer's development dependencies first",
        )
        # Keeping the synthetic checkout below node_modules lets ESM resolve the original installed libraries.
        peer_temp = tempfile.TemporaryDirectory(
            prefix="byoh-qa-", dir=source / "node_modules"
        )
        self.addCleanup(peer_temp.cleanup)
        checkout = Path(peer_temp.name)
        peer = (
            checkout / "copied-project"
            if conversation.startswith("private:")
            else checkout
        )
        shutil.copytree(
            source / "src", peer / "src", ignore=shutil.ignore_patterns("byoh-host.mjs")
        )
        shutil.copyfile(source / "package.json", peer / "package.json")
        (peer / "scripts").mkdir()
        shutil.copyfile(
            source / "scripts/audit-bridge-harness.mjs",
            peer / "scripts/audit-bridge-harness.mjs",
        )
        subprocess.run(["git", "init", "--quiet", str(checkout)], check=True)
        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        agent = site.owner.api("/api/agents", {"name": "Teal", "requestId": uid()})
        site.start(agent)
        seat = site.move(site.a)
        site.ready(site.a)

        def cli(*args):
            completed = subprocess.run(
                [*site.command, *map(str, args)],
                env=site.env,
                capture_output=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return json.loads(completed.stdout)

        self.assertTrue(
            cli("qq-install", "--bridge-dir", peer, "--check")["compatible"]
        )
        card = site.root / "handwritten.md"
        card.write_text("EXTRA-CARD-INDIGO", encoding="utf-8")
        args = (
            "qq-link",
            "--exchange",
            site.exchange,
            "--bridge-dir",
            peer,
            "--conversation",
            conversation,
            "--room",
            site.a,
            "--seat",
            seat,
            "--memory-card",
            card,
        )
        self.assertTrue(cli(*args)["linked"])
        link = peer / "state/byoh-link.json"
        first_link = link.read_bytes()
        self.assertTrue(cli(*args)["linked"])
        self.assertEqual(link.read_bytes(), first_link)
        self.assertTrue(cli("qq-install", "--bridge-dir", peer, "--check")["installed"])
        self.assertFalse(cli("qq-status", "--bridge-dir", peer)["qqListener"])

        thread = site.owner.action(
            site.a, "thread.create", {"members": [seat], "name": "quiet"}
        )["channel"]
        site.owner.action(
            site.a, "chat.send", {"channel": thread, "text": "PRIVATE-TABLE-CLUE"}
        )
        private = site.next_turn(site.a)
        site.tool("reply", key=private["key"], text="Private reply.")
        site.eventually(
            lambda: any(
                e.get("text") == "Private reply."
                for e in site.owner.api(f"/api/rooms/{site.a}")["events"]
            )
        )
        site.owner.action(
            site.a,
            "chat.send",
            {"channel": "ooc", "text": "TABLE-CUE", "mentions": [seat]},
        )
        offered = site.next_turn(site.a)
        self.assertEqual(offered["job"]["text"], "TABLE-CUE")

        def take_sample():
            result = subprocess.run(
                [*site.command, "qq-session", "--link", str(link)],
                env=site.env,
                input='{"op":"next"}\n',
                capture_output=True,
                encoding="utf-8",
                timeout=12,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            sample = json.loads(result.stdout)
            self.assertTrue(sample["ok"], sample.get("error"))
            return sample["turn"]

        sample = site.eventually(take_sample)
        self.assertEqual(sample["material"]["job"]["channel"], "ooc")
        fixture = Path(__file__).with_name("qq_peer_fixture.mjs")
        with tempfile.TemporaryFile() as errors:
            proc = subprocess.Popen(
                ["node", str(fixture), str(peer), mode, conversation],
                env=site.env,
                cwd=peer,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                encoding="utf-8",
            )
            try:
                ready = site.read(proc)
                self.assertEqual(ready, {"ok": True, "sessions": 1})

                def received():
                    view = site.owner.api(f"/api/rooms/{site.a}")
                    return (
                        view
                        if any(
                            e.get("text") == "From the table only"
                            for e in view["events"]
                        )
                        else None
                    )

                view = site.eventually(received)
                self.assertEqual(
                    sum(
                        e.get("text") == "From the table only"
                        and e.get("channel") == "ooc"
                        and e.get("seat") == seat
                        for e in view["events"]
                    ),
                    1,
                )
                self.assertFalse(
                    any(e.get("text") == "From QQ only" for e in view["events"])
                )
                self.assertEqual(
                    len(
                        [
                            r
                            for r in view["game"]["rolls"]
                            if r.get("label") == "QQ-seat-roll"
                        ]
                    ),
                    1,
                )
                if mode == "reserved2":
                    site.owner.action(
                        site.a,
                        "chat.send",
                        {
                            "channel": "ooc",
                            "text": "Queued before unlink",
                            "mentions": [seat],
                        },
                    )
                proc.communicate("verified\n", timeout=30)
                self.assertEqual(proc.returncode, 0)
            except BaseException as exc:
                errors.seek(0)
                exc.add_note(errors.read().decode("utf-8", errors="replace")[-2300:])
                raise
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate() if not proc.stdout.closed else proc.wait()
        self.assertFalse(cli("qq-unlink", "--bridge-dir", peer)["linked"])
        self.assertFalse(link.exists())

    def test_first_generation_automatic_qq_text(self):
        self.run_peer("chat")

    def test_second_generation_explicit_qq_tool(self):
        self.run_peer("reserved2")

    def test_existing_private_qq_conversation(self):
        self.run_peer("chat", "private:789")
