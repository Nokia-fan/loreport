"""End-to-end HTTP and unit tests for the personal character card library (Issue #13)."""

import concurrent.futures
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import character_library
import game
import server
from storage import uid
from tests.test_room import Player


def _http_error_json(exc: urllib.error.HTTPError):
    raw = exc.read()
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}


class CharacterLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "vault.sqlite3"
        self.service = server.make_server("127.0.0.1", 0, self.db_path)
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.service.shutdown)
        self.origin = f"http://127.0.0.1:{self.service.server_port}"

    def make_player(self, name, password="vault-test-password"):
        player = Player(self.origin)
        player.api("/api/register", {"name": name, "password": password})
        return player

    def expect_http(self, code, fn, *args, **kwargs):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        return _http_error_json(ctx.exception)

    def _raw_request(self, player, path, body=None, token=None):
        import urllib.request

        request = urllib.request.Request(
            self.origin + path,
            None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        if token:
            request.add_header("Authorization", "Bearer " + token)
        return player.client.open(request, timeout=10)

    def expect_http_payload(self, code, player, path, body=None, token=None):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._raw_request(player, path, body, token)
        self.assertEqual(ctx.exception.code, code)
        payload = _http_error_json(ctx.exception)
        ctx.exception.close()
        return payload

    def test_public_files_register_vault_assets(self):
        self.assertTrue(
            {
                "character-vault.js",
                "character-vault-ui.js",
                "character-vault.css",
            }.issubset(server.PUBLIC_FILES)
        )

    def test_unjoined_account_crud_draft_relogin_duplicate_filter_and_delete(self):
        alice = self.make_player("独行车卡者")
        # Account has joined zero rooms yet.
        self.assertEqual(alice.api("/api/me")["rooms"], [])
        empty = alice.api("/api/characters")
        self.assertEqual(empty["cards"], [])
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["limit"], character_library.MAX_CARDS_PER_USER)

        # Save an unnamed draft halfway through building a CoC investigator.
        draft = alice.api(
            "/api/characters",
            {
                "ruleset": "CoC 7e",
                "rule": "CoC 7th 1920s",
                "status": "draft",
                "template": True,
                "appearance": "棕色旧风衣与怀表",
                "archive": {"背景": "阿卡姆大学档案员", "秘密": "曾见过星之彩"},
                "rawText": "半成品草稿笔记：记得补心理学技能",
            },
        )["card"]
        self.assertEqual(draft["name"], "")
        self.assertEqual(draft["ruleset"], "coc")
        self.assertEqual(draft["rule"], "CoC 7th 1920s")
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["version"], 1)
        self.assertEqual(draft["core"]["SAN"], 60)
        self.assertEqual(draft["resources"]["hp"], "HP")

        # Cannot mark an unnamed draft as ready.
        self.expect_http_payload(
            400, alice, f"/api/characters/{draft['id']}", {"status": "ready"}
        )

        # Logout and login again with a brand-new client: draft persists cleanly.
        alice.api("/api/logout", {})
        self.expect_http_payload(401, alice, "/api/characters")

        alice2 = Player(self.origin)
        alice2.api(
            "/api/login", {"name": "独行车卡者", "password": "vault-test-password"}
        )
        listed = alice2.api("/api/characters")
        self.assertEqual(len(listed["cards"]), 1)
        self.assertEqual(listed["cards"][0]["id"], draft["id"])
        self.assertNotIn("archive", listed["cards"][0])
        self.assertNotIn("rawText", listed["cards"][0])

        # Continue editing after relogin and mark ready.
        updated = alice2.api(
            f"/api/characters/{draft['id']}",
            {
                "name": "亚瑟·彭德尔顿",
                "status": "ready",
                "core": {**draft["core"], "心理学": 55},
                "expectedVersion": 1,
            },
        )["card"]
        self.assertEqual(updated["name"], "亚瑟·彭德尔顿")
        self.assertEqual(updated["status"], "ready")
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["core"]["心理学"], 55)

        # Create a second D&D card and verify filtering.
        dnd = alice2.api(
            "/api/characters",
            {
                "name": "莱拉·晨风",
                "ruleset": "dnd",
                "status": "ready",
                "template": True,
            },
        )["card"]
        self.assertEqual(dnd["ruleset"], "dnd")
        self.assertEqual(dnd["core"]["AC"], 16)

        # Duplicate the CoC card into an independent copy.
        dup = alice2.api(f"/api/characters/{draft['id']}/duplicate", {})["card"]
        self.assertNotEqual(dup["id"], draft["id"])
        self.assertEqual(dup["name"], "亚瑟·彭德尔顿（副本）")
        self.assertEqual(dup["status"], "ready")
        self.assertEqual(dup["core"], updated["core"])
        self.assertEqual(dup["archive"], updated["archive"])

        # Editing duplicate does not affect original.
        alice2.api(
            f"/api/characters/{dup['id']}",
            {"core": {**dup["core"], "HP": 3}, "status": "draft"},
        )
        self.assertEqual(
            alice2.api(f"/api/characters/{draft['id']}")["card"]["core"]["HP"], 10
        )

        # Filter by ruleset / status / query.
        only_dnd = alice2.api("/api/characters?ruleset=dnd")
        self.assertEqual([c["id"] for c in only_dnd["cards"]], [dnd["id"]])
        self.assertEqual(only_dnd["total"], 1)
        self.assertEqual(only_dnd["ownedCount"], 3)

        only_draft = alice2.api("/api/characters?status=draft")
        self.assertEqual([c["id"] for c in only_draft["cards"]], [dup["id"]])

        searched = alice2.api("/api/characters?q=" + urllib.parse.quote("晨风"))
        self.assertEqual([c["id"] for c in searched["cards"]], [dnd["id"]])

        # Delete duplicate.
        deleted = alice2.api(f"/api/characters/{dup['id']}/delete", {})
        self.assertEqual(deleted, {"deleted": dup["id"]})
        self.expect_http_payload(404, alice2, f"/api/characters/{dup['id']}")

    def test_parse_endpoint_reuses_game_parsers_and_is_read_only(self):
        alice = self.make_player("解析测试")
        # Single-line .st in auto mode.
        st_res = alice.api(
            "/api/characters/parse",
            {
                "mode": "auto",
                "text": ".st 力量60敏捷50 HP12 SAN55 侦查65",
                "baseCore": {"HP": 10, "幸运": 45},
            },
        )
        self.assertEqual(
            st_res["core"], {"力量": 60, "敏捷": 50, "HP": 12, "SAN": 55, "侦查": 65}
        )
        self.assertEqual(st_res["archive"], {})
        self.assertEqual(st_res["overwrittenCoreKeys"], ["HP"])
        self.assertEqual(st_res["mergedCore"]["幸运"], 45)
        self.assertEqual(st_res["mergedCore"]["HP"], 12)

        # Multi-line .st in explicit st mode.
        multi_st = alice.api(
            "/api/characters/parse",
            {"mode": "st", "text": ".st STR16 DEX14\n.st HP24 AC16"},
        )
        self.assertEqual(multi_st["core"], {"STR": 16, "DEX": 14, "HP": 24, "AC": 16})

        # Full-text character sheet import with sections and HP/MAX.
        full_text = (
            "调查员阿尔伯特\n"
            ".st 力量55敏捷60 SAN58\n"
            "HP：9/12\n"
            "HP：99\n"
            "【外貌】\n戴金丝眼镜的瘦高男子\n"
            "【背包】\n左轮手枪\n手电筒\n"
            "【秘密】\n暗中调查教会"
        )
        text_res = alice.api(
            "/api/characters/parse",
            {
                "mode": "text",
                "text": full_text,
                "baseArchive": {"背包": "旧地图"},
                "mergeMode": "merge",
            },
        )
        self.assertEqual(
            text_res["core"],
            {"力量": 55, "敏捷": 60, "SAN": 58, "HP": 9, "HP_MAX": 12},
        )
        self.assertEqual(text_res["suggestedAppearance"], "戴金丝眼镜的瘦高男子")
        self.assertEqual(
            text_res["mergedArchive"]["背包"], "旧地图\n左轮手枪\n手电筒"
        )
        self.assertEqual(text_res["archive"]["秘密"], "暗中调查教会")
        self.assertIn("HP：99", text_res["archive"]["导入档案"])
        self.assertTrue(text_res["warnings"])

        # Invalid .st returns 400; nothing was persisted.
        self.expect_http_payload(
            400, alice, "/api/characters/parse", {"mode": "st", "text": ".st 力量80 坏!"}
        )
        self.assertEqual(alice.api("/api/characters")["cards"], [])

    def test_idempotent_create_duplicate_and_version_conflict(self):
        alice = self.make_player("幂等测试")
        req_id = uid()
        payload = {
            "name": "艾琳",
            "ruleset": "coc",
            "status": "ready",
            "core": {"HP": 11},
            "requestId": req_id,
        }

        def submit(_):
            return alice.api("/api/characters", payload)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit, range(4)))
        ids = {r["card"]["id"] for r in results}
        self.assertEqual(len(ids), 1)
        cid = next(iter(ids))
        self.assertEqual(len(alice.api("/api/characters")["cards"]), 1)

        # Mutated payload with same requestId fails with 400.
        self.expect_http_payload(
            400, alice, "/api/characters", {**payload, "name": "改名冲突"}
        )

        # No-op save does not bump version.
        noop = alice.api(f"/api/characters/{cid}", {"name": "艾琳", "expectedVersion": 1})
        self.assertTrue(noop.get("unchanged"))
        self.assertEqual(noop["card"]["version"], 1)

        # Real edit bumps version to 2; stale expectedVersion=1 returns 409.
        saved = alice.api(
            f"/api/characters/{cid}", {"appearance": "红围巾", "expectedVersion": 1}
        )["card"]
        self.assertEqual(saved["version"], 2)
        conflict = self.expect_http_payload(
            409,
            alice,
            f"/api/characters/{cid}",
            {"appearance": "蓝围巾", "expectedVersion": 1},
        )
        self.assertEqual(conflict.get("code"), "version_conflict")

        # Duplicate idempotency via requestId.
        dup_req = uid()
        dup1 = alice.api(
            f"/api/characters/{cid}/duplicate", {"name": "艾琳二号", "requestId": dup_req}
        )
        dup2 = alice.api(
            f"/api/characters/{cid}/duplicate", {"name": "艾琳二号", "requestId": dup_req}
        )
        self.assertEqual(dup1["card"]["id"], dup2["card"]["id"])
        self.assertTrue(dup2.get("replayed"))

        # Stale delete version fails 409; matching version succeeds; replay of deleted create requestId fails 409.
        self.expect_http_payload(
            409, alice, f"/api/characters/{cid}/delete", {"expectedVersion": 1}
        )
        alice.api(f"/api/characters/{cid}/delete", {"expectedVersion": 2})
        deleted_replay = self.expect_http_payload(409, alice, "/api/characters", payload)
        self.assertEqual(deleted_replay.get("code"), "created_card_deleted")

    def test_duplicate_retry_uses_original_request_even_after_source_changed(self):
        player = self.make_player("重试复制")
        source = player.api("/api/characters", {"name": "原卡", "status": "ready"})["card"]
        path = "/api/characters/" + source["id"]
        payload = {"requestId": uid()}
        copy = player.api(path + "/duplicate", payload)["card"]
        player.api(path, {"name": "改名", "status": "draft", "expectedVersion": 1})
        for stage in ("edited", "deleted"):
            if stage == "deleted":
                player.api(path + "/delete", {"expectedVersion": 2})
            with self.subTest(stage=stage):
                replay = player.api(path + "/duplicate", payload)
                self.assertTrue(replay["replayed"])
                self.assertEqual(replay["card"], copy)
                self.expect_http(400, player.api, path + "/duplicate", dict(payload, name="另一张"))
        self.assertEqual(player.api("/api/characters")["ownedCount"], 1)

    def test_capacity_and_size_guards(self):
        alice = self.make_player("容量测试")
        with patch.object(character_library, "MAX_CARDS_PER_USER", 2):
            alice.api("/api/characters", {"name": "卡1"})
            alice.api("/api/characters", {"name": "卡2"})
            self.expect_http_payload(400, alice, "/api/characters", {"name": "卡3"})

        # Oversized payload rejected cleanly.
        huge_archive = {f"栏目{i}": "字" * 10000 for i in range(30)}
        self.expect_http_payload(
            400, alice, "/api/characters", {"name": "巨卡", "archive": huge_archive}
        )

    def test_cross_campaign_isolation_and_raw_text_privacy(self):
        kp = self.make_player("主持")
        pl = self.make_player("双团玩家")
        peer = self.make_player("同桌甲")

        room_a = kp.api("/api/rooms", {"name": "阿卡姆之夜", "ruleset": "coc"})["id"]
        room_b = kp.api("/api/rooms", {"name": "印斯茅斯迷雾", "ruleset": "coc"})["id"]
        kp.action(room_a, "room.settings", {"cardApproval": False})
        kp.action(room_b, "room.settings", {"cardApproval": False})
        for rid in (room_a, room_b):
            inv = kp.api(f"/api/rooms/{rid}")["invite"]
            pl.api("/api/join", {"invite": inv})
            peer.api("/api/join", {"invite": inv})

        card = pl.api(
            "/api/characters",
            {
                "name": "汉斯·克莱因",
                "ruleset": "coc",
                "status": "ready",
                "appearance": "黑色大衣与手提箱",
                "core": {"HP": 12, "HP_MAX": 12, "SAN": 65, "侦查": 70},
                "archive": {"背包": "手电筒\n急救包", "秘密": "跨团绝密档案"},
                "resourceKeys": {"hp": "HP"},
                "rawText": "PRIVATE_RAW_DRAFT_ONLY_NEVER_IN_ROOM",
            },
        )["card"]

        # Preview and bring into both Room A and Room B.
        for rid in (room_a, room_b):
            prev = pl.api(
                f"/api/rooms/{rid}/card-import/preview", {"characterId": card["id"]}
            )
            self.assertTrue(prev["canImport"])
            self.assertTrue(prev["rulesetCheck"]["compatible"])
            self.assertIsNone(prev["existingCard"])
            self.assertNotIn("PRIVATE_RAW_DRAFT_ONLY_NEVER_IN_ROOM", json.dumps(prev))
            res = pl.action(
                rid,
                "game.card_import",
                {
                    "characterId": card["id"],
                    "expectedSourceVersion": card["version"],
                },
            )
            self.assertEqual(res["status"], "applied")
            self.assertFalse(res["replaced"])

        # Mutate Room A heavily: damage HP, remove item, add status, share secret with peer.
        peer_a_seat = peer.api(f"/api/rooms/{room_a}")["me"]["id"]
        pl.action(
            room_a,
            "game.change",
            {"change": {"kind": "core", "key": "HP", "action": "delta", "value": -7}},
        )
        pl.action(
            room_a,
            "game.change",
            {"change": {"kind": "item", "action": "remove", "item": "急救包"}},
        )
        pl.action(
            room_a,
            "game.change",
            {"change": {"kind": "status", "name": "重伤失血", "rounds": 3, "public": True}},
        )
        pl.action(room_a, "game.share", {"key": "秘密", "seats": [peer_a_seat]})

        # Verify Room A reflects mutations, and peer A sees shared secret, but never rawText.
        view_a_pl = pl.api(f"/api/rooms/{room_a}")
        view_a_peer = peer.api(f"/api/rooms/{room_a}")
        self.assertEqual(view_a_pl["game"]["cards"][0]["core"]["HP"], 5)
        self.assertEqual(view_a_pl["game"]["cards"][0]["archive"]["背包"], "手电筒")
        self.assertEqual(view_a_peer["game"]["cards"][0]["archive"]["秘密"], "跨团绝密档案")
        for view in (view_a_pl, view_a_peer, kp.api(f"/api/rooms/{room_a}")):
            self.assertNotIn("PRIVATE_RAW_DRAFT_ONLY_NEVER_IN_ROOM", json.dumps(view))

        # Verify Room B and peer B are 100% unaffected (HP=12, full backpack, no status, secret private!).
        view_b_pl = pl.api(f"/api/rooms/{room_b}")
        view_b_peer = peer.api(f"/api/rooms/{room_b}")
        card_b = view_b_pl["game"]["cards"][0]
        self.assertEqual(card_b["core"]["HP"], 12)
        self.assertEqual(card_b["archive"]["背包"], "手电筒\n急救包")
        self.assertEqual(card_b["statuses"], [])
        self.assertEqual(card_b["shares"], {})
        self.assertEqual(view_b_peer["game"]["cards"][0]["archive"], {})

        # Verify personal original card is completely unaffected.
        personal = pl.api(f"/api/characters/{card['id']}")["card"]
        self.assertEqual(personal["core"]["HP"], 12)
        self.assertEqual(personal["archive"]["背包"], "手电筒\n急救包")

        # Editing and deleting personal card does not touch Room A or Room B.
        pl.api(f"/api/characters/{card['id']}", {"name": "已改名原卡", "core": {"HP": 1}})
        pl.api(f"/api/characters/{card['id']}/delete", {})
        self.assertEqual(pl.api(f"/api/rooms/{room_b}")["game"]["cards"][0]["name"], "汉斯·克莱因")
        self.assertEqual(pl.api(f"/api/rooms/{room_b}")["game"]["cards"][0]["core"]["HP"], 12)

    def test_ruleset_mismatch_and_explicit_replace_protection_clears_old_shares(self):
        kp = self.make_player("规则主持")
        pl = self.make_player("冒险者")
        peer = self.make_player("队友")

        rid = kp.api("/api/rooms", {"name": "龙堡远征", "ruleset": "dnd"})["id"]
        kp.action(rid, "room.settings", {"cardApproval": False})
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        pl.api("/api/join", {"invite": inv})
        peer.api("/api/join", {"invite": inv})
        peer_seat = peer.api(f"/api/rooms/{rid}")["me"]["id"]

        # PL already has an existing card with a status and a shared secret!
        pl.action(rid, "game.card_create", {"name": "旧战士"})
        pl.action(rid, "game.st", {"text": ".st HP20 AC15 STR16"})
        pl.action(
            rid,
            "game.change",
            {"change": {"kind": "archive", "key": "秘密", "value": "旧角色的秘密"}},
        )
        pl.action(rid, "game.share", {"key": "秘密", "seats": [peer_seat]})
        pl.action(
            rid,
            "game.change",
            {"change": {"kind": "status", "name": "中毒", "rounds": 2, "public": True}},
        )
        self.assertEqual(
            peer.api(f"/api/rooms/{rid}")["game"]["cards"][0]["archive"]["秘密"],
            "旧角色的秘密",
        )

        # Create a CoC personal card (mismatched with D&D room).
        coc_card = pl.api(
            "/api/characters",
            {
                "name": "新调查员",
                "ruleset": "coc",
                "status": "ready",
                "core": {"HP": 11, "SAN": 60},
                "archive": {"秘密": "新角色的绝密", "背景": "旅人"},
            },
        )["card"]

        preview = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": coc_card["id"]}
        )
        self.assertTrue(preview["canImport"])
        self.assertFalse(preview["rulesetCheck"]["compatible"])
        self.assertTrue(preview["rulesetCheck"]["requiresAck"])
        self.assertTrue(preview["rulesetCheck"]["hints"])
        self.assertTrue(preview["requiresReplaceConfirm"])
        self.assertEqual(preview["existingCard"]["name"], "旧战士")
        self.assertEqual(preview["existingCard"]["statusesCount"], 1)
        self.assertEqual(preview["existingCard"]["sharedSections"], ["秘密"])
        diff = preview["existingCard"]["diff"]
        self.assertTrue(diff["name"]["changed"])
        self.assertEqual([x["key"] for x in diff["coreAdded"]], ["SAN"])
        self.assertEqual([x["key"] for x in diff["coreChanged"]], ["HP"])
        self.assertCountEqual([x["key"] for x in diff["coreRemoved"]], ["AC", "STR"])
        self.assertEqual(diff["archiveAdded"], ["背景"])
        self.assertEqual(diff["archiveChanged"], ["秘密"])

        # 1. Blocked if ruleset mismatch not acknowledged.
        err = self.expect_http_payload(
            409,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": coc_card["id"]},
            },
        )
        self.assertEqual(err["code"], "ruleset_mismatch")

        # 2. Blocked if seat already has card and replace=False (default).
        err = self.expect_http_payload(
            409,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {
                    "characterId": coc_card["id"],
                    "allowRulesetMismatch": True,
                },
            },
        )
        self.assertEqual(err["code"], "seat_has_card")

        # 3. Blocked if replace=True but missing/stale expectedExistingDigest.
        stale_digest = preview["existingCard"]["digest"]
        pl.action(
            rid,
            "game.change",
            {"change": {"kind": "core", "key": "HP", "action": "delta", "value": -2}},
        )
        err = self.expect_http_payload(
            409,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {
                    "characterId": coc_card["id"],
                    "allowRulesetMismatch": True,
                    "replace": True,
                    "expectedExistingDigest": stale_digest,
                },
            },
        )
        self.assertEqual(err["code"], "existing_card_changed")
        # Original card is still intact!
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"][0]["name"], "旧战士")

        # 4. Re-preview and explicitly confirm replace -> succeeds and clears old statuses & shares!
        fresh = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": coc_card["id"]}
        )
        applied = pl.action(
            rid,
            "game.card_import",
            {
                "characterId": coc_card["id"],
                "allowRulesetMismatch": True,
                "replace": True,
                "expectedExistingDigest": fresh["existingCard"]["digest"],
                "expectedSourceVersion": coc_card["version"],
            },
        )
        self.assertEqual(applied["status"], "applied")
        self.assertTrue(applied["replaced"])
        after_pl = pl.api(f"/api/rooms/{rid}")["game"]["cards"][0]
        after_peer = peer.api(f"/api/rooms/{rid}")["game"]["cards"][0]
        self.assertEqual(after_pl["name"], "新调查员")
        self.assertEqual(after_pl["core"], {"HP": 11, "SAN": 60})
        self.assertEqual(after_pl["statuses"], [])
        self.assertEqual(after_pl["shares"], {})
        # Peer MUST NOT see the new character's "秘密" even though old card shared "秘密"!
        self.assertEqual(after_peer["archive"], {})

    def test_card_approval_flow_reject_cancel_idempotency_and_stale_guard(self):
        kp = self.make_player("审卡主持")
        pl = self.make_player("申请玩家")
        peer = self.make_player("旁观队友")
        ledger_asst = self.make_player("账本助理")

        rid = kp.api("/api/rooms", {"name": "严格审卡团", "ruleset": "coc"})["id"]
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        for p in (pl, peer, ledger_asst):
            p.api("/api/join", {"invite": inv})
        asst_seat = ledger_asst.api(f"/api/rooms/{rid}")["me"]["id"]
        kp.action(
            rid,
            "seat.update",
            {"seat": asst_seat, "role": "assistant", "permissions": ["ledger"]},
        )

        card1 = pl.api(
            "/api/characters",
            {
                "name": "待审调查员",
                "ruleset": "coc",
                "status": "ready",
                "core": {"HP": 10, "SAN": 60},
                "archive": {"秘密": "审批前绝不公开"},
            },
        )["card"]
        card2 = pl.api(
            "/api/characters",
            {
                "name": "替换调查员",
                "ruleset": "coc",
                "status": "ready",
                "core": {"HP": 14, "SAN": 50},
                "archive": {"背景": "退役水手"},
            },
        )["card"]

        # Empty seat + cardApproval=True (default).
        preview = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": card1["id"]}
        )
        self.assertTrue(preview["requiresApproval"])
        self.assertFalse(preview["requiresReplaceConfirm"])

        # Concurrent duplicate submission with the SAME client_id creates only 1 pending request.
        same_cid = uid()

        def submit_same(_):
            return pl.action(
                rid,
                "game.card_import",
                {"characterId": card1["id"], "expectedSourceVersion": card1["version"]},
                key=same_cid,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(submit_same, range(4)))
        req_ids = {r["requestId"] for r in responses}
        self.assertEqual(len(req_ids), 1)
        req_id = next(iter(req_ids))
        self.assertTrue(all(r["status"] == "pending" for r in responses))

        # Before approval: room has NO cards yet, and peer sees NOTHING!
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"], [])
        peer_view = peer.api(f"/api/rooms/{rid}")
        self.assertEqual(peer_view["game"]["cards"], [])
        self.assertEqual(peer_view["game"]["requests"], [])
        self.assertNotIn("待审调查员", json.dumps(peer_view))
        self.assertNotIn("审批前绝不公开", json.dumps(peer_view))

        # A DIFFERENT client_id while pending is rejected with 409 pending_import_exists.
        dup_err = self.expect_http_payload(
            409,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": card2["id"]},
            },
        )
        self.assertEqual(dup_err["code"], "pending_import_exists")

        # PL can withdraw own pending request.
        cancelled = pl.action(rid, "game.request_cancel", {"id": req_id})
        self.assertEqual(cancelled, {"cancelled": req_id})
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"], [])

        # Submit again and KP rejects -> seat stays empty, zero ghost cards.
        pending2 = pl.action(
            rid, "game.card_import", {"characterId": card1["id"]}
        )
        kp.action(rid, "game.review", {"id": pending2["requestId"], "approve": False})
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"], [])

        # Submit again and KP approves -> card is created on PL's seat!
        pending3 = pl.action(
            rid, "game.card_import", {"characterId": card1["id"]}
        )
        kp.action(rid, "game.review", {"id": pending3["requestId"], "approve": True})
        pl_view = pl.api(f"/api/rooms/{rid}")
        self.assertEqual(len(pl_view["game"]["cards"]), 1)
        self.assertEqual(pl_view["game"]["cards"][0]["name"], "待审调查员")

        # Ledger-only assistant sees sanitized summary without secrets.
        asst_ledger = ledger_asst.api(f"/api/rooms/{rid}")["game"]["ledger"]
        self.assertEqual(asst_ledger[-1]["action"], "从个人卡库带入角色卡")
        self.assertNotIn("detail", asst_ledger[-1])

        # IC chat automatically adopts the brought-in character name!
        pl.action(rid, "chat.send", {"channel": "ic", "text": "我推开了地下室的门。"})
        ic_events = [e for e in pl.api(f"/api/rooms/{rid}")["events"] if e["channel"] == "ic"]
        self.assertEqual(ic_events[-1]["identity"], "待审调查员")

        # Now test overwrite under cardApproval: if KP edits original card while overwrite is pending,
        # approval must fail safely rather than silently clobbering KP's edit.
        over_prev = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": card2["id"]}
        )
        over_req = pl.action(
            rid,
            "game.card_import",
            {
                "characterId": card2["id"],
                "replace": True,
                "expectedExistingDigest": over_prev["existingCard"]["digest"],
            },
        )
        # Original card untouched while pending.
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"][0]["name"], "待审调查员")
        # KP changes HP while pending -> approving stale overwrite fails cleanly (400).
        pl_seat_id = pl_view["me"]["id"]
        kp.action(
            rid,
            "game.change",
            {"card": pl_seat_id, "change": {"kind": "core", "key": "HP", "value": 8}},
        )
        self.expect_http_payload(
            400,
            kp,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.review",
                "data": {"id": over_req["requestId"], "approve": True},
            },
        )
        kp.action(rid, "game.review", {"id": over_req["requestId"], "approve": False})
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"][0]["core"]["HP"], 8)

        # Fresh preview + overwrite request + bulk review approve succeeds cleanly!
        fresh_prev = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": card2["id"]}
        )
        fresh_req = pl.action(
            rid,
            "game.card_import",
            {
                "characterId": card2["id"],
                "replace": True,
                "expectedExistingDigest": fresh_prev["existingCard"]["digest"],
            },
        )
        bulk = kp.action(
            rid, "game.review", {"ids": [fresh_req["requestId"]], "approve": True}
        )
        self.assertEqual(bulk["processed"], 1)
        self.assertEqual(bulk["failed"], [])
        self.assertEqual(pl.api(f"/api/rooms/{rid}")["game"]["cards"][0]["name"], "替换调查员")

        # Empty-seat card_create auto-cleans stale replace=False library_import requests,
        # and seat.remove purges active pending library_import requests cleanly.
        pl2 = self.make_player("新入玩家")
        pl2.api("/api/join", {"invite": inv})
        pl2_seat = pl2.api(f"/api/rooms/{rid}")["me"]["id"]
        pl2_card = pl2.api(
            "/api/characters", {"name": "新玩家卡", "ruleset": "coc", "status": "ready"}
        )["card"]
        req_empty = pl2.action(rid, "game.card_import", {"characterId": pl2_card["id"]})
        # KP creates a card on pl2's seat -> stale replace=False import is automatically cleaned!
        kp.action(rid, "game.card_create", {"id": pl2_seat, "seat": pl2_seat, "name": "主持预设卡"})
        self.assertFalse(
            any(
                r["id"] == req_empty["requestId"]
                for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"]
            )
        )
        self.expect_http_payload(
            400,
            kp,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.review",
                "data": {"id": req_empty["requestId"], "approve": True},
            },
        )
        # pl2 can immediately preview & submit an explicit replace import without ghost pending_import_exists!
        pl2_prev = pl2.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": pl2_card["id"]}
        )
        self.assertTrue(pl2_prev["canImport"])
        self.assertEqual(pl2_prev["pendingImportCount"], 0)
        self.assertTrue(pl2_prev["requiresReplaceConfirm"])

        # Separate player to test seat.remove purging an active pending library_import.
        pl3 = self.make_player("离席玩家")
        pl3.api("/api/join", {"invite": inv})
        pl3_seat = pl3.api(f"/api/rooms/{rid}")["me"]["id"]
        pl3_card = pl3.api(
            "/api/characters", {"name": "离席卡", "ruleset": "coc", "status": "ready"}
        )["card"]
        req_leave = pl3.action(rid, "game.card_import", {"characterId": pl3_card["id"]})
        self.assertTrue(
            any(
                r["id"] == req_leave["requestId"] and r["status"] == "pending"
                for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"]
            )
        )
        kp.action(rid, "seat.remove", {"seat": pl3_seat})
        self.assertFalse(
            any(
                r["id"] == req_leave["requestId"]
                for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"]
            )
        )

    def test_privacy_authorization_seat_permissions_and_bridge_isolation(self):
        kp = self.make_player("权限主持")
        pl = self.make_player("普通玩家")
        other = self.make_player("陌生人")
        obs = self.make_player("旁观者")

        rid = kp.api("/api/rooms", {"name": "权限考场", "ruleset": "custom"})["id"]
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        for p in (pl, obs):
            p.api("/api/join", {"invite": inv})
        pl_seat = pl.api(f"/api/rooms/{rid}")["me"]["id"]
        obs_seat = obs.api(f"/api/rooms/{rid}")["me"]["id"]
        kp.action(rid, "seat.update", {"seat": obs_seat, "role": "observer"})

        # Add an AI seat owned by PL and connect a bridge lease.
        ai_info = pl.action(rid, "seat.add", {"name": "AI同伴", "role": "pl"})
        ai_seat = ai_info["seat"]
        ident = Player(self.origin).api(
            "/api/bridge/identify", {"credential": ai_info["credential"]}
        )
        lease = Player(self.origin).api(
            "/api/bridge/connect",
            {"credential": ai_info["credential"], "manifest": ident},
        )["lease"]

        pl_card = pl.api(
            "/api/characters",
            {"name": "玩家私卡", "ruleset": "custom", "status": "ready"},
        )["card"]
        kp_card = kp.api(
            "/api/characters",
            {"name": "主持备卡", "ruleset": "custom", "status": "ready"},
        )["card"]

        # Other user gets 404 on every direct character endpoint (no ID enumeration).
        self.expect_http_payload(404, other, f"/api/characters/{pl_card['id']}")
        self.expect_http_payload(
            404, other, f"/api/characters/{pl_card['id']}", {"name": "窃改"}
        )
        self.expect_http_payload(
            404, other, f"/api/characters/{pl_card['id']}/duplicate", {}
        )
        self.expect_http_payload(
            404, other, f"/api/characters/{pl_card['id']}/delete", {}
        )

        # KP cannot preview or import PL's private card (404).
        self.expect_http_payload(
            404,
            kp,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": pl_card["id"]},
        )
        self.expect_http_payload(
            404,
            kp,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"]},
            },
        )

        # Observer cannot preview or import even their own personal card (403).
        obs_card = obs.api(
            "/api/characters", {"name": "旁观卡", "status": "ready"}
        )["card"]
        self.expect_http_payload(
            403,
            obs,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": obs_card["id"]},
        )
        self.expect_http_payload(
            403,
            obs,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": obs_card["id"]},
            },
        )

        # Regular PL cannot import into AI seat or KP seat (403).
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": pl_card["id"], "seat": ai_seat},
        )
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"], "seat": ai_seat},
            },
        )

        # KP CAN bring KP's own card into an AI seat (and sees eligibleSeats excluding observer),
        # but targeting an observer seat fails with 400.
        kp_prev = kp.api(
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": kp_card["id"], "seat": ai_seat},
        )
        self.assertNotIn(obs_seat, [s["id"] for s in kp_prev["eligibleSeats"]])
        self.assertIn(ai_seat, [s["id"] for s in kp_prev["eligibleSeats"]])
        self.expect_http_payload(
            400,
            kp,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": kp_card["id"], "seat": obs_seat},
        )
        kp_import_cid = uid()
        kp_res = kp.action(
            rid,
            "game.card_import",
            {"characterId": kp_card["id"], "seat": ai_seat},
            key=kp_import_cid,
        )
        self.assertEqual(kp_res["seat"], ai_seat)
        self.assertEqual(kp_res["status"], "applied")

        # Post-demotion receipt replay must not expose target seat metadata.
        kp_seat = kp.api(f"/api/rooms/{rid}")["me"]["id"]
        kp.action(rid, "seat.update", {"seat": pl_seat, "role": "kp"})
        kp.action(rid, "seat.update", {"seat": kp_seat, "role": "pl"})
        replayed = kp.action(
            rid,
            "game.card_import",
            {"characterId": kp_card["id"], "seat": ai_seat},
            key=kp_import_cid,
        )
        self.assertEqual(replayed, {"accepted": True})
        # Restore KP role (room owner can always restore their own seat role).
        kp.action(rid, "seat.update", {"seat": kp_seat, "role": "kp"})

        # AI Bridge cannot access personal library or execute game.card_import!
        bridge = Player(self.origin)
        self.expect_http_payload(401, bridge, "/api/characters", token=lease)
        self.expect_http_payload(
            401,
            bridge,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": pl_card["id"]},
            token=lease,
        )
        # Wake the AI seat so it has a live job, then prove bridge.action still rejects game.card_import with 403!
        pl.action(rid, "chat.send", {"channel": "ic", "text": "@AI同伴 请行动", "mentions": [ai_seat]})
        job_id = bridge.api("/api/bridge/state", token=lease)["jobs"][0]["id"]
        self.expect_http_payload(
            403,
            bridge,
            "/api/bridge/action",
            {
                "id": uid(),
                "job": job_id,
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"]},
            },
            token=lease,
        )

        # Lounge room and archived room both reject preview and import with 403.
        lounge_id = pl.api("/api/lounge", {})["id"]
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{lounge_id}/card-import/preview",
            {"characterId": pl_card["id"]},
        )
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{lounge_id}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"]},
            },
        )

        kp.action(rid, "room.archive", {"archived": True})
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": pl_card["id"]},
        )
        self.expect_http_payload(
            403,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"]},
            },
        )

    def test_unnamed_draft_blocked_in_preview_unless_override_name_given(self):
        kp = self.make_player("草稿主持")
        rid = kp.api("/api/rooms", {"name": "草稿测试团", "ruleset": "custom"})["id"]
        draft = kp.api(
            "/api/characters",
            {"ruleset": "custom", "status": "draft", "core": {"HP": 10}},
        )["card"]
        blocked = kp.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": draft["id"]}
        )
        self.assertFalse(blocked["canImport"])
        self.assertEqual(blocked["blockers"][0]["code"], "missing_name")
        self.expect_http_payload(
            400,
            kp,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": draft["id"]},
            },
        )
        # Providing campaign-local override name unblocks preview and import without mutating draft.
        allowed = kp.api(
            f"/api/rooms/{rid}/card-import/preview",
            {"characterId": draft["id"], "name": "临时命名"},
        )
        self.assertTrue(allowed["canImport"])
        res = kp.action(
            rid,
            "game.card_import",
            {"characterId": draft["id"], "name": "临时命名"},
        )
        self.assertEqual(res["name"], "临时命名")
        self.assertEqual(
            kp.api(f"/api/characters/{draft['id']}")["card"]["name"], ""
        )

    def test_change_and_request_reject_library_import_for_human_and_bridge_and_defense_in_depth(self):
        kp = self.make_player("安全主持")
        pl = self.make_player("普通玩家")
        victim = self.make_player("受害玩家")

        rid = kp.api("/api/rooms", {"name": "防绕过团", "ruleset": "custom"})["id"]
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        for p in (pl, victim):
            p.api("/api/join", {"invite": inv})
        pl_seat = pl.api(f"/api/rooms/{rid}")["me"]["id"]
        victim_seat = victim.api(f"/api/rooms/{rid}")["me"]["id"]

        pl.action(rid, "game.card_create", {"name": "玩家原卡"})
        victim.action(rid, "game.card_create", {"name": "受害者原卡"})

        ai_info = pl.action(rid, "seat.add", {"name": "桥接AI", "role": "pl"})
        ai_seat = ai_info["seat"]
        kp.action(rid, "game.card_create", {"id": ai_seat, "seat": ai_seat, "name": "AI卡"})
        ident = Player(self.origin).api(
            "/api/bridge/identify", {"credential": ai_info["credential"]}
        )
        lease = Player(self.origin).api(
            "/api/bridge/connect",
            {"credential": ai_info["credential"], "manifest": ident},
        )["lease"]
        bridge = Player(self.origin)
        pl.action(rid, "chat.send", {"channel": "ic", "text": "@桥接AI 行动", "mentions": [ai_seat]})
        job_id = bridge.api("/api/bridge/state", token=lease)["jobs"][0]["id"]

        forged_change = {
            "kind": "library_import",
            "seat": victim_seat,
            "name": "劫持卡",
            "appearance": "",
            "core": {"HP": 999},
            "archive": {},
            "resourceKeys": {},
            "replace": False,
            "expectedExistingDigest": None,
        }
        # Human PL cannot sneak library_import via game.change or game.request (400).
        for op in ("game.change", "game.request"):
            self.expect_http_payload(
                400,
                pl,
                f"/api/rooms/{rid}/action",
                {
                    "id": uid(),
                    "op": op,
                    "data": {"card": pl_seat, "change": forged_change},
                },
            )
        # AI Bridge cannot sneak library_import via game.change or game.request (400).
        for op in ("game.change", "game.request"):
            self.expect_http_payload(
                400,
                bridge,
                "/api/bridge/action",
                {
                    "id": uid(),
                    "job": job_id,
                    "op": op,
                    "data": {"card": ai_seat, "change": forged_change},
                },
                token=lease,
            )
        self.assertEqual(kp.api(f"/api/rooms/{rid}")["game"]["requests"], [])

        # Unit-level defense-in-depth in game.review / _apply_library_import:
        # 1) forged cross-seat request from non-cards PL rejected with PermissionError
        kp_obj = {"id": "kp", "name": "主持", "role": "kp", "permissions": []}
        pl_obj = {"id": "pl", "name": "甲", "role": "pl", "permissions": []}
        other_obj = {"id": "other", "name": "乙", "role": "pl", "permissions": []}
        room_state = {
            "seats": {"kp": kp_obj, "pl": pl_obj, "other": other_obj},
            "settings": {"cardApproval": True},
            "game": {
                "mode": "free",
                "round": 0,
                "current": None,
                "initiative": [],
                "collecting": False,
                "reaction": None,
                "proxy": None,
                "cards": {},
                "rolls": [],
                "requests": [
                    {
                        "id": "forged-cross-seat",
                        "card": "other",
                        "seat": "pl",
                        "status": "pending",
                        "change": {
                            "kind": "library_import",
                            "seat": "other",
                            "name": "越权卡",
                            "appearance": "",
                            "core": {},
                            "archive": {},
                            "resourceKeys": {},
                            "replace": False,
                            "expectedExistingDigest": None,
                        },
                    },
                    {
                        "id": "forged-card-mismatch",
                        "card": "wrong-card-id",
                        "seat": "pl",
                        "status": "pending",
                        "change": {
                            "kind": "library_import",
                            "seat": "pl",
                            "name": "错配卡",
                            "appearance": "",
                            "core": {},
                            "archive": {},
                            "resourceKeys": {},
                            "replace": False,
                            "expectedExistingDigest": None,
                        },
                    },
                ],
                "ledger": [],
                "macros": {},
            },
        }
        with self.assertRaises(PermissionError):
            game.apply(
                room_state,
                kp_obj,
                "game.review",
                {"id": "forged-cross-seat", "approve": True},
                lambda *_: None,
            )
        with self.assertRaises(ValueError):
            game.apply(
                room_state,
                kp_obj,
                "game.review",
                {"id": "forged-card-mismatch", "approve": True},
                lambda *_: None,
            )
        self.assertEqual(room_state["game"]["cards"], {})

    def test_import_rechecks_preview_policy_and_room_rules_before_approval(self):
        kp, pl = self.make_player("规则主持"), self.make_player("规则玩家")
        rid = kp.api("/api/rooms", {"name": "切换规则", "ruleset": "coc"})["id"]
        path = "/api/rooms/" + rid
        pl.api("/api/join", {"invite": kp.api(path)["invite"]})
        pl.action(rid, "game.card_create", {"name": "保持不变"})
        cid = pl.api("/api/characters", {"name": "调查员", "ruleset": "coc"})["card"]["id"]
        preview = pl.api(path + "/card-import/preview", {"characterId": cid})
        self.assertTrue(preview["requiresApproval"])
        payload = {
            "characterId": cid, "replace": True,
            "expectedSourceVersion": preview["source"]["version"],
            "expectedExistingDigest": preview["existingCard"]["digest"],
            "expectedRequiresApproval": preview["requiresApproval"],
            "expectedRoomRuleset": preview["room"]["ruleset"],
        }
        for change in ({"cardApproval": False}, {"ruleset": "custom"}):
            with self.subTest(change=change):
                kp.action(rid, "room.settings", change)
                error = self.expect_http_payload(
                    409, pl, path + "/action",
                    {"id": uid(), "op": "game.card_import", "data": payload},
                )
                self.assertEqual(error["code"], "import_context_changed")
            kp.action(rid, "room.settings", {"cardApproval": True, "ruleset": "coc"})
        pending = pl.action(rid, "game.card_import", payload)["requestId"]
        kp.action(rid, "room.settings", {"ruleset": "dnd"})
        for approval in ({"id": pending}, {"ids": [pending]}):
            self.expect_http(400, kp.action, rid, "game.review", dict(approval, approve=True))
        game_view = pl.api(path)["game"]
        self.assertEqual(game_view["cards"][0]["name"], "保持不变")
        self.assertEqual(game_view["requests"][0]["status"], "pending")
        kp.action(rid, "game.review", {"id": pending, "approve": False})
        self.assertTrue(pl.api(path + "/card-import/preview", {"characterId": cid})["rulesetCheck"]["requiresAck"])

    def test_departure_keeps_another_seats_custom_id_review(self):
        kp, pl, guest = (self.make_player(n) for n in ("卡号主持", "持卡人", "离场者"))
        rid = kp.api("/api/rooms", {"name": "自定义卡号"})["id"]
        path = "/api/rooms/" + rid
        invite = kp.api(path)["invite"]
        for user in (pl, guest):
            user.api("/api/join", {"invite": invite})
        cid = guest.api(path)["me"]["id"]
        kp.action(rid, "game.card_create", {"name": "旧名", "id": cid, "seat": pl.api(path)["me"]["id"]})
        pl.action(rid, "game.request", {"card": cid, "change": {"kind": "card_rename", "name": "新名"}})
        pending = pl.api(path)["game"]["requests"][0]["id"]
        kp.action(rid, "seat.remove", {"seat": cid})
        self.assertEqual([r["id"] for r in pl.api(path)["game"]["requests"]], [pending])
        kp.action(rid, "game.review", {"id": pending, "approve": True})
        self.assertEqual(pl.api(path)["game"]["cards"][0]["name"], "新名")

    def test_bulk_review_skips_purged_ghost_requests_after_library_replace(self):
        kp = self.make_player("批量主持")
        pl = self.make_player("批量玩家")

        rid = kp.api("/api/rooms", {"name": "批量测试团", "ruleset": "coc"})["id"]
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        pl.api("/api/join", {"invite": inv})
        pl_seat = pl.api(f"/api/rooms/{rid}")["me"]["id"]

        pl.action(rid, "game.card_create", {"name": "旧卡"})
        kp.action(
            rid,
            "game.change",
            {"card": pl_seat, "change": {"kind": "core", "key": "HP", "value": 10}},
        )

        new_card = pl.api(
            "/api/characters",
            {
                "name": "全新覆盖卡",
                "ruleset": "coc",
                "status": "ready",
                "core": {"HP": 15, "SAN": 70},
            },
        )["card"]
        prev = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": new_card["id"]}
        )
        req_replace = pl.action(
            rid,
            "game.card_import",
            {
                "characterId": new_card["id"],
                "replace": True,
                "expectedExistingDigest": prev["existingCard"]["digest"],
            },
        )["requestId"]
        # Queue an edit and a delete against the OLD card while replace is pending.
        req_edit = pl.action(
            rid,
            "game.change",
            {"change": {"kind": "core", "key": "HP", "value": 1}},
        )["requestId"]
        req_delete = pl.action(rid, "game.card_delete", {})["requestId"]

        # Bulk approve [replace, edit, delete]: replace purges edit & delete,
        # which must NOT execute against the brand-new card and must NOT count as processed!
        bulk = kp.action(
            rid,
            "game.review",
            {"ids": [req_replace, req_edit, req_delete], "approve": True},
        )
        self.assertEqual(bulk["processed"], 1)
        self.assertEqual(bulk["ids"], [req_replace])
        self.assertEqual(bulk["failed"], [])

        cards = pl.api(f"/api/rooms/{rid}")["game"]["cards"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], "全新覆盖卡")
        self.assertEqual(cards[0]["core"]["HP"], 15)
        history = {r["id"]: r for r in pl.api(f"/api/rooms/{rid}")["game"]["requests"]}
        self.assertEqual(history[req_edit]["status"], "cancelled")
        self.assertEqual(history[req_edit]["change"]["value"], 1)
        self.assertEqual(history[req_delete]["status"], "cancelled")
        self.assertEqual(history[req_delete]["reason"], "card_replaced")
        self.assertEqual(
            [r for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"] if r["status"] == "pending"],
            [],
        )

    def test_empty_seat_direct_import_and_custom_card_id_clean_pending_and_observer_demotion_blocks_review(self):
        kp = self.make_player("清理主持")
        pl_a = self.make_player("玩家A")
        pl_b = self.make_player("玩家B")
        pl_c = self.make_player("玩家C")

        rid = kp.api("/api/rooms", {"name": "清理考场", "ruleset": "coc"})["id"]
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        for p in (pl_a, pl_b, pl_c):
            p.api("/api/join", {"invite": inv})
        seat_a = pl_a.api(f"/api/rooms/{rid}")["me"]["id"]
        seat_b = pl_b.api(f"/api/rooms/{rid}")["me"]["id"]
        seat_c = pl_c.api(f"/api/rooms/{rid}")["me"]["id"]

        card_a = pl_a.api(
            "/api/characters", {"name": "A的卡", "ruleset": "coc", "status": "ready"}
        )["card"]
        card_b = pl_b.api(
            "/api/characters", {"name": "B的卡", "ruleset": "coc", "status": "ready"}
        )["card"]
        card_c = pl_c.api(
            "/api/characters", {"name": "C的卡", "ruleset": "coc", "status": "ready"}
        )["card"]
        kp_card = kp.api(
            "/api/characters", {"name": "主持直带卡", "ruleset": "coc", "status": "ready"}
        )["card"]

        # Case 1: pl_a submits empty-seat library_import; KP directly imports into seat_a ->
        # pl_a's stale pending request is cleaned automatically!
        req_a = pl_a.action(rid, "game.card_import", {"characterId": card_a["id"]})["requestId"]
        kp.action(rid, "game.card_import", {"characterId": kp_card["id"], "seat": seat_a})
        self.assertFalse(
            any(
                r["id"] == req_a
                for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"]
            )
        )
        # pl_a is no longer blocked by pending_import_exists.
        prev_a = pl_a.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": card_a["id"]}
        )
        self.assertTrue(prev_a["canImport"])
        self.assertEqual(prev_a["pendingImportCount"], 0)

        # Case 2: pl_b submits empty-seat library_import; KP creates card with CUSTOM id != seat_b ->
        # stale replace=False request targeting seat_b is cleaned automatically!
        req_b = pl_b.action(rid, "game.card_import", {"characterId": card_b["id"]})["requestId"]
        kp.action(
            rid,
            "game.card_create",
            {"id": "custom-seat-b-card", "seat": seat_b, "name": "自定义ID卡"},
        )
        self.assertFalse(
            any(
                r["id"] == req_b
                for r in kp.api(f"/api/rooms/{rid}")["game"]["requests"]
            )
        )
        prev_b = pl_b.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": card_b["id"]}
        )
        self.assertTrue(prev_b["canImport"])
        self.assertEqual(prev_b["existingCard"]["id"], "custom-seat-b-card")
        self.assertEqual(prev_b["pendingImportCount"], 0)

        # Case 3: pl_c submits empty-seat library_import; KP demotes seat_c to observer ->
        # approving req_c is rejected (400) and no card is created on observer seat!
        req_c = pl_c.action(rid, "game.card_import", {"characterId": card_c["id"]})["requestId"]
        kp.action(rid, "seat.update", {"seat": seat_c, "role": "observer"})
        self.expect_http_payload(
            400,
            kp,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.review",
                "data": {"id": req_c, "approve": True},
            },
        )
        self.assertFalse(
            any(
                c.get("seat") == seat_c
                for c in kp.api(f"/api/rooms/{rid}")["game"]["cards"]
            )
        )

    def test_seat_card_id_conflict_with_foreign_seat_blocks_without_leaking(self):
        kp = self.make_player("冲突主持")
        pl = self.make_player("冲突玩家")
        other = self.make_player("异属玩家")

        rid = kp.api("/api/rooms", {"name": "冲突团", "ruleset": "custom"})["id"]
        kp.action(rid, "room.settings", {"cardApproval": False})
        inv = kp.api(f"/api/rooms/{rid}")["invite"]
        pl.api("/api/join", {"invite": inv})
        other.api("/api/join", {"invite": inv})
        pl_seat = pl.api(f"/api/rooms/{rid}")["me"]["id"]
        other_seat = other.api(f"/api/rooms/{rid}")["me"]["id"]

        # KP creates a non-NPC card whose id collides with pl_seat, but whose seat belongs to other_seat!
        kp.action(
            rid,
            "game.card_create",
            {"id": pl_seat, "seat": other_seat, "name": "异属秘密卡名"},
        )
        kp.action(
            rid,
            "game.change",
            {
                "card": pl_seat,
                "change": {"kind": "archive", "key": "秘密", "value": "FOREIGN_SECRET_MARKER"},
            },
        )

        pl_card = pl.api(
            "/api/characters", {"name": "玩家自卡", "ruleset": "custom", "status": "ready"}
        )["card"]

        # Preview must block with seat_card_conflict and NEVER leak the foreign card's name, secret, or digest!
        prev = pl.api(
            f"/api/rooms/{rid}/card-import/preview", {"characterId": pl_card["id"]}
        )
        self.assertFalse(prev["canImport"])
        self.assertEqual(prev["blockers"][0]["code"], "seat_card_conflict")
        self.assertIsNone(prev["existingCard"])
        self.assertFalse(prev["requiresReplaceConfirm"])
        self.assertFalse(prev["eligibleSeats"][0]["hasCard"])
        self.assertIsNone(prev["eligibleSeats"][0]["cardName"])
        self.assertNotIn("异属秘密卡名", json.dumps(prev, ensure_ascii=False))
        self.assertNotIn("FOREIGN_SECRET_MARKER", json.dumps(prev, ensure_ascii=False))

        # Direct game.card_import is also rejected (400) and leaves foreign card intact.
        err = self.expect_http_payload(
            400,
            pl,
            f"/api/rooms/{rid}/action",
            {
                "id": uid(),
                "op": "game.card_import",
                "data": {"characterId": pl_card["id"], "replace": True},
            },
        )
        self.assertNotIn("异属秘密卡名", json.dumps(err, ensure_ascii=False))
        other_view = other.api(f"/api/rooms/{rid}")["game"]["cards"][0]
        self.assertEqual(other_view["name"], "异属秘密卡名")
        self.assertEqual(other_view["archive"]["秘密"], "FOREIGN_SECRET_MARKER")

    def test_parse_st_replace_preserves_base_archive_and_returns_mode(self):
        alice = self.make_player("解析模式测试")
        base_archive = {"背景": "已有完整背景", "秘密": "已有秘密"}

        st_replace = alice.api(
            "/api/characters/parse",
            {
                "mode": "st",
                "text": ".st 力量70 敏捷60 HP12",
                "baseCore": {"旧属性": 10, "HP": 8},
                "baseArchive": base_archive,
                "mergeMode": "replace",
            },
        )
        self.assertEqual(st_replace["mode"], "st")
        self.assertEqual(st_replace["mergedCore"], {"力量": 70, "敏捷": 60, "HP": 12})
        self.assertEqual(st_replace["mergedArchive"], base_archive)

        auto_st_replace = alice.api(
            "/api/characters/parse",
            {
                "mode": "auto",
                "text": ".st STR18 DEX14",
                "baseArchive": base_archive,
                "mergeMode": "replace",
            },
        )
        self.assertEqual(auto_st_replace["mode"], "st")
        self.assertEqual(auto_st_replace["mergedArchive"], base_archive)

        text_replace = alice.api(
            "/api/characters/parse",
            {
                "mode": "text",
                "text": "HP: 10\n【背包】\n火把",
                "baseArchive": base_archive,
                "mergeMode": "replace",
            },
        )
        self.assertEqual(text_replace["mode"], "text")
        self.assertEqual(text_replace["mergedArchive"], {"背包": "火把"})


if __name__ == "__main__":
    unittest.main()
