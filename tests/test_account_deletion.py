"""Account removal through the real HTTP and local admin entry points on temporary sites."""

import contextlib
import io
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from unittest.mock import patch

import admin
import room
from server import make_server
from storage import digest, encode, load_room, save, uid
from tests import test_agent_accounts
from tests.test_room import Player


class AccountDeletionTests(unittest.TestCase):
    def setUp(self):
        site = self.site = test_agent_accounts.AgentAccountTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.a = site.site_admin()
        self.a_id = self.a.api("/api/me")["user"]["id"]
        self.b = site.owner
        self.b_id = site.owner_id
        self.path = f"/api/admin/users/{self.b_id}/delete"
        self.rid = site.make_room(player=self.a)
        site.join(self.rid, self.b, host=self.a)
        self.b_seat = site.room_view(self.rid)["me"]["id"]

    def confirm(self, preview=None):
        if preview is None:
            preview = self.a.api(self.path)
        return {"impact": preview["impact"], "confirmName": preview["user"]["name"]}

    def agent(self, owner, name, rid=None, role="pl"):
        item = owner.api("/api/agents", {"name": name, "requestId": uid()})
        path = f'/api/agents/{item["id"]}'
        if rid:
            owner.api(path + "/room", {"room": rid, "role": role})
        code = owner.api(path + "/pair", {"requestId": uid()})["code"]
        token = self.site.redeem(code)["token"]
        target = self.site.target(token)
        return item["id"], token, target["seat"], self.site.enter(token, target)

    def connect_legacy(self, owner, rid, name, role="kp"):
        sid = owner.action(rid, "seat.add", {"name": name, "role": role})["seat"]
        credential = owner.action(rid, "seat.key", {"seat": sid})["credential"]
        identity = self.site.bridge.api("/api/bridge/identify", {"credential": credential})
        lease = self.site.bridge.api("/api/bridge/connect", {
            "credential": credential, "manifest": identity,
        })["lease"]
        return sid, lease

    def room_preview(self, rid, preview=None):
        if preview is None:
            preview = self.a.api(self.path)
        return next(r for r in preview["rooms"] if r["id"] == rid), preview

    def test_same_named_agents_live_jobs_and_archives_survive_only_for_their_owner(self):
        a, a_token, a_seat, a_lease = self.agent(self.a, "Echo", self.rid)
        b, b_token, b_seat, b_lease = self.agent(self.b, "Echo", self.rid)
        other = self.site.make_agent(name="Other")
        code = self.site.pair(other)["code"]
        old = self.site.make_room("Archived", player=self.a)
        self.site.join(old, self.b, self.a)
        old_seat = self.site.action(other, "room", room=old)["activeSeat"]
        self.b.action(old, "game.card_create", {"name": "Archived character"})
        self.b.api(
            "/api/characters",
            {
                "name": "Private Draft Secret Name",
                "ruleset": "coc",
                "status": "draft",
                "core": {"HP": 11, "SAN": 65},
                "archive": {"秘密": "personal secret vault marker"},
                "rawText": "raw secret draft note",
                "requestId": uid(),
            },
        )
        self.a.api(
            "/api/characters",
            {
                "name": "Admin Survivor Card",
                "ruleset": "dnd",
                "status": "ready",
                "core": {"HP": 24, "AC": 16},
            },
        )
        self.a.action(old, "room.archive", {"archived": True})
        self.a.api(f"/api/admin/rooms/{old}", {"archived": True})
        self.b.action(self.rid, "chat.send", {"text": "history remains"})
        self.a.action(self.rid, "chat.send", {"text": "mention both", "mentions": [a_seat, b_seat]})
        a_job = self.site.state(a_lease)["jobs"][0]["id"]
        a_access = self.site.target(a_token)["accessRevision"]
        b_job = self.site.state(b_lease)["jobs"][0]["id"]
        preview = self.a.api(self.path)
        self.assertEqual({e["id"] for e in preview["agents"]}, {b, other["id"]})
        self.assertEqual({r["id"] for r in preview["rooms"]}, {self.rid, old, room.LOUNGE})
        affected = {s["id"] for r in preview["rooms"] for s in r["seats"]}
        self.assertIn(old_seat, affected)
        self.assertNotIn(a_seat, affected)
        self.assertNotIn("history remains", encode(preview))
        self.assertNotIn("Archived character", encode(preview))
        self.assertNotIn("Private Draft Secret Name", encode(preview))
        self.assertNotIn("personal secret vault marker", encode(preview))
        self.assertEqual(preview["characterCards"], 1)
        result = self.a.api(self.path, self.confirm(preview))
        self.assertEqual(result["counts"], {
            "agents": 2, "characterCards": 1, "avatars": 0, "backgrounds": 0,
            "rooms": 3, "seats": len(affected), "memberships": 3, "returned": 0,
        })
        self.assertIsNone(self.b.api("/api/me")["user"])
        self.assertEqual([u["id"] for u in self.a.api("/api/admin/users")["items"]], [self.a_id])
        self.site.expect_http(401, self.site.redeem, code)
        self.site.expect_http(401, self.site.target, b_token)
        self.site.expect_http(401, self.site.state, b_lease)
        self.site.expect_http(401, self.site.reply, b_lease, b_job)
        self.assertEqual(self.site.target(a_token)["seat"], a_seat)
        self.assertEqual(self.site.state(a_lease)["jobs"][0]["id"], a_job)
        self.site.bridge.api("/api/bridge/action", {
            "id": uid(), "op": "bridge.reply", "accessRevision": a_access,
            "data": {"job": a_job, "text": "surviving connection"},
        }, token=a_lease)
        self.assertEqual(self.a.api("/api/agents")["agents"][0]["id"], a)
        self.assertEqual(
            [c["name"] for c in self.a.api("/api/characters")["cards"]],
            ["Admin Survivor Card"],
        )
        log = self.a.api("/api/admin/audit")["items"][0]
        self.assertEqual((log["action"], log["actorId"], log["targetId"]),
                         ("user.delete", self.a_id, self.b_id))
        self.assertGreater(log["at"], 0)
        self.assertEqual(log["details"], {"name": "Owner", "result": "deleted", "counts": result["counts"]})
        for secret in (code, b_lease, b_token, test_agent_accounts.PASSWORD, "history remains"):
            self.assertNotIn(secret, encode(log))
        with self.site.db.transaction() as con:
            # Other users' historical idempotency results may refer to a departed
            # seat. Their request IDs must continue to suppress a duplicate send.
            for table, columns in (
                ("users", "id"), ("agent_accounts", "id,owner"), ("members", "user,seat"),
                ("agent_creations", "agent,owner"), ("agent_pairs", "agent,code_hash"),
                ("agent_seats", "agent,seat"), ("room_seats", "seat,owner,admin,agent_id"),
                ("keys", "key,seat"), ("receipts", "seat"), ("sessions", "user"),
                ("character_cards", "owner"), ("character_card_creations", "owner"),
                ("avatar_assets", "owner_user"), ("background_assets", "owner_user"),
                ("room_backgrounds", "user_id"),
                ("room_attachments", "uploader_user,uploader_seat"),
            ):
                ids = {value for row in con.execute(f"SELECT {columns} FROM {table}") for value in row}
                self.assertFalse(ids.intersection({self.b_id, b, other["id"], *affected,
                                                   digest(code), digest(b_lease)}), table)
        # Boot an independent server with fresh caches and runtime over the committed data.
        with make_server("127.0.0.1", 0, self.site.db.path) as reopened:
            thread = threading.Thread(target=reopened.serve_forever, daemon=True)
            thread.start()
            try:
                survivor = Player(f"http://127.0.0.1:{reopened.server_port}")
                self.site.auth(survivor, "Site admin", "login")
                view = survivor.api(f"/api/rooms/{self.rid}")
                self.assertTrue({"history remains", "surviving connection"}.issubset(
                    {event["text"] for event in view["events"]}))
                archive = survivor.api(f"/api/rooms/{old}")
                self.assertTrue(archive["siteArchived"])
                self.assertTrue(any(c["name"] == "Archived character" and c["seat"] is None
                                    for c in archive["game"]["cards"]))
                self.site.expect_http(401, survivor.api, "/api/bridge/state", token=b_lease)
                with reopened.app.db.transaction() as con:
                    for rid in (self.rid, old, room.LOUNGE):
                        state = load_room(con, rid)
                        self.assertFalse(affected.intersection(state["seats"]))
                        for lane in ("jobs", "drafts", "mentions"):
                            self.assertFalse(any(work["seat"] in affected
                                                 for work in state.get("scheduler", {}).get(lane, {}).values()))
                    self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                reopened.shutdown()
                thread.join(5)

    def test_no_delete_while_handoff_or_last_host_is_needed(self):
        self.a.action(self.rid, "seat.update", {"seat": self.b_seat, "role": "kp"})
        mine = self.site.room_view(self.rid, self.a)["me"]["id"]
        self.a.action(self.rid, "seat.update", {"seat": mine, "role": "pl"})
        host = self.b.action(self.rid, "seat.add", {"name": "Owned KP", "role": "kp"})["seat"]
        preview = self.a.api(self.path)
        self.assertTrue(preview["rooms"][0]["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        self.assertIn(host, [s["id"] for s in self.site.room_view(self.rid)["seats"]])
        self.a.action(self.rid, "seat.update", {"seat": mine, "role": "kp"})
        owned = self.site.make_room()
        self.site.join(owned, self.a)
        successor = self.site.room_view(owned, self.a)["me"]["id"]
        endpoint = self.path.removesuffix("/delete") + "/transfer-room"
        old = self.confirm()
        proposed = {"roomId": owned, "successorId": self.a_id, "impact": old["impact"]}
        self.site.expect_http(400, self.a.api, endpoint, proposed)
        self.site.expect_http(409, self.a.api, self.path, old)
        self.b.action(owned, "seat.update", {"seat": successor, "role": "kp"})
        self.site.expect_http(409, self.a.api, endpoint, proposed)
        latest = self.confirm()
        self.a.api(endpoint, dict(proposed, impact=latest["impact"]))
        self.assertEqual(self.site.room_view(owned)["owner"], self.a_id)
        self.site.expect_http(409, self.a.api, self.path, latest)
        self.a.api(self.path, self.confirm())
        self.assertEqual(self.site.room_view(owned, self.a)["owner"], self.a_id)

    def test_private_history_keeps_its_original_audience_after_departure(self):
        rid = self.rid
        c = Player(self.site.origin)
        self.site.auth(c, "Third")
        self.site.join(rid, c, self.a)
        c_seat = self.site.room_view(rid, c)["me"]["id"]
        self.a.action(rid, "room.settings", {"listen": "off"})
        bot = self.b.action(rid, "seat.add", {"name": "Old AI"})["seat"]
        self.b.action(rid, "thread.create", {"members": [bot], "text": "entire group leaving"})
        channel = self.b.action(rid, "thread.create", {"members": [c_seat], "text": "group message"})["channel"]
        with self.site.db.transaction(True) as con:
            state = load_room(con, rid)
            author = state["seats"][self.b_seat]
            room.Commands(con, state, author).record(author, channel, "one recipient only", [c_seat])
            save(con, state)

        def messages(player):
            view = self.site.room_view(rid, player)
            self.assertNotIn("_departures", encode(view))
            return {e["text"] for e in view["events"] if e["channel"].startswith("dm/")}

        self.assertEqual(messages(self.a), set())
        self.a.action(rid, "room.settings", {"listen": "read"})
        before = messages(self.a)
        self.assertEqual(before, {"entire group leaving", "group message"})
        self.a.api(self.path, self.confirm())
        self.assertEqual(messages(self.a), before)
        self.assertEqual(messages(c), {"group message", "one recipient only"})
        self.assertEqual(self.site.room_view(rid, c)["threads"][0]["members"], [c_seat])
        self.a.action(rid, "room.settings", {"listen": "off"})
        c.action(rid, "chat.send", {"channel": channel, "text": "new membership"})
        self.assertEqual(messages(self.a), set())
        self.a.action(rid, "room.settings", {"listen": "read"})
        self.assertEqual(messages(self.a), before | {"new membership"})
        new_b = Player(self.site.origin)
        self.site.auth(new_b, "Owner")
        self.site.join(rid, new_b, self.a)
        self.assertEqual(messages(new_b), set())

    def test_host_losing_its_manager_cannot_cover_the_last_host(self):
        sid = self.a.action(self.rid, "seat.add", {"name": "Borrowed KP", "role": "kp"})["seat"]
        self.a.action(self.rid, "seat.update", {"seat": sid, "admin": self.b_id})
        self.a.action(self.rid, "seat.update", {"seat": self.b_seat, "role": "kp"})
        self.a.action(self.rid, "seat.update", {
            "seat": self.site.room_view(self.rid, self.a)["me"]["id"], "role": "pl",
        })
        credential = self.b.action(self.rid, "seat.key", {"seat": sid})["credential"]
        identity = self.site.bridge.api("/api/bridge/identify", {"credential": credential})
        self.site.bridge.api("/api/bridge/connect", {"credential": credential, "manifest": identity})
        preview = self.a.api(self.path)
        self.assertTrue(preview["rooms"][0]["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

    def test_delegated_legacy_seat_returns_to_owner_and_old_access_is_cleared(self):
        rid = self.rid
        mine = self.a.action(rid, "seat.add", {"name": "Delegated"})["seat"]
        theirs = self.b.action(rid, "seat.add", {"name": "Owned"})["seat"]
        self.b.action(rid, "seat.update", {"seat": theirs, "admin": self.a_id})
        self.a.action(rid, "seat.update", {"seat": mine, "admin": self.b_id})
        credential = self.b.action(rid, "seat.key", {"seat": mine})["credential"]
        offer = self.b.action(rid, "seat.pair", {"seat": mine})["code"]
        info = self.site.bridge.api("/api/bridge/identify", {"credential": credential})
        lease = self.site.bridge.api("/api/bridge/connect", {
            "credential": credential, "manifest": info,
        })["lease"]
        terminal = {"channel": "terminal/" + mine, "text": "private control"}
        self.b.action(rid, "chat.send", terminal)
        self.assertTrue(self.site.room_view(rid)["controls"])
        self.assertEqual(self.a.api(self.path, self.confirm())["counts"]["returned"], 1)
        view = self.site.room_view(rid, self.a)
        seats = {s["id"]: s for s in view["seats"]}
        self.assertNotIn(theirs, seats)
        self.assertEqual(seats[mine]["admin"], self.a_id)
        self.assertEqual(seats[mine]["status"], "handover")
        self.assertFalse(view["controls"])
        self.site.expect_http(401, self.site.bridge.api, "/api/bridge/identify", {"credential": credential})
        self.site.expect_http(401, self.site.bridge.api, "/api/bridge/redeem", {"code": offer})
        self.site.expect_http(401, self.site.state, lease)
        self.assertIn("credential", self.a.action(rid, "seat.key", {"seat": mine}))

    def test_audit_failure_rolls_back_rooms_authority_and_runtime(self):
        agent, token, sid, lease = self.agent(self.b, "Rollback", self.rid)
        self.b.action(self.rid, "chat.send", {"channel": "terminal/" + sid, "text": "private marker"})
        self.a.action(self.rid, "chat.send", {"text": "trigger", "mentions": [sid]})
        job = self.site.state(lease)["jobs"][0]["id"]
        expected = self.confirm()
        db = self.site.db
        actor = self.a.api("/api/me")["user"]
        before = []
        with db.transaction() as con:
            before.extend(con.iterdump())
        notifications = []
        db.add_room_listener(lambda rid, revision: notifications.append(rid))
        with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic failure"):
            with patch.object(admin, "audit", side_effect=sqlite3.OperationalError("synthetic failure")):
                with db.transaction(True) as con:
                    admin.handle(con, actor, self.path, True, {}, expected)
        self.assertEqual(notifications, [])
        with db.transaction() as con:
            self.assertEqual(list(con.iterdump()), before)
        self.assertIn("private marker", encode(self.site.room_view(self.rid)["controls"]))
        self.assertEqual(self.site.target(token)["seat"], sid)
        self.assertEqual(self.site.state(lease)["jobs"][0]["id"], job)
        self.a.api(self.path, expected)
        with db.transaction() as con:
            self.assertFalse(con.runtime.records(self.rid))
            self.assertFalse(con.runtime.recently_seen(self.rid, sid))
        self.assertEqual(set(notifications), {self.rid, room.LOUNGE})
        self.assertNotIn(agent, encode(self.a.api("/api/admin/audit")))

    def test_pending_reset_and_simultaneous_submissions(self):
        reset = self.a.api(self.path.removesuffix("delete") + "password", {"requestId": uid()})
        confirm = self.confirm()
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(4)
            try:
                return self.a.api(self.path, confirm)["deleted"]
            except HTTPError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            self.assertCountEqual([f.result() for f in futures], [True, 404])
        self.site.expect_http(403, self.b.api, "/api/password-reset", {
            "token": reset["resetToken"], "password": test_agent_accounts.PASSWORD,
        })
        with self.site.db.transaction() as con:
            self.assertIsNone(con.execute("SELECT 1 FROM password_resets WHERE user_id=?", (self.b_id,)).fetchone())
        actions = [entry["action"] for entry in self.a.api("/api/admin/audit")["items"]]
        self.assertEqual(actions.count("user.delete"), 1)

    def test_new_access_after_preview_requires_confirmation_again(self):
        agent = self.site.make_agent()
        confirm = self.confirm()
        self.site.pair(agent)
        self.site.expect_http(409, self.a.api, self.path, confirm)
        confirm = self.confirm()
        other_browser = Player(self.site.origin)
        self.site.auth(other_browser, "Owner", "login")
        self.site.expect_http(409, self.a.api, self.path, confirm)
        self.assertEqual(other_browser.api("/api/me")["user"]["id"], self.b_id)

    def test_personal_card_changes_require_confirmation_for_the_target_only(self):
        cards = "/api/characters"
        original = self.b.api(cards, {"name": "Original private card"})["card"]
        preview = self.a.api(self.path)
        self.assertEqual(preview["characterCards"], 1)
        self.assertNotIn(original["id"], encode(preview))
        self.assertNotIn(original["name"], encode(preview))

        self.b.api(f"{cards}/{original['id']}/delete", {})
        replacement = self.b.api(cards, {"name": "Replacement private card"})["card"]
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        self.assertEqual(self.b.api(f"{cards}/{replacement['id']}")["card"], replacement)

        updated_preview = self.a.api(self.path)
        self.assertEqual(updated_preview["characterCards"], 1)
        self.assertNotIn(replacement["id"], encode(updated_preview))
        self.assertNotIn(replacement["name"], encode(updated_preview))
        self.b.api(f"{cards}/{replacement['id']}", {"name": "Edited private card"})
        self.site.expect_http(409, self.a.api, self.path, self.confirm(updated_preview))

        current_preview = self.a.api(self.path)
        survivor = self.a.api(cards, {"name": "Surviving card"})["card"]
        result = self.a.api(self.path, self.confirm(current_preview))
        self.assertEqual(result["counts"]["characterCards"], 1)
        self.assertEqual(self.a.api(f"{cards}/{survivor['id']}")["card"], survivor)

    def test_account_deletion_cleans_personal_media_and_preserves_shared_campaign_media(self):
        import base64
        import io
        from PIL import Image

        def tiny_png(rgb):
            buf = io.BytesIO()
            Image.new("RGB", (24, 24), rgb).save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        # User B creates personal avatar, AI avatar, personal room background,
        # staged chat image, and bound chat image; also becomes KP temporarily to create an NPC avatar.
        user_av = self.b.api("/api/me/avatar", {"data": tiny_png((200, 50, 50))})
        ai_item = self.site.make_agent(name="AvatarAI")
        ai_av = self.b.api(f"/api/agents/{ai_item['id']}/avatar", {"data": tiny_png((50, 200, 50))})
        personal_bg = self.b.api(
            f"/api/rooms/{self.rid}/background",
            {"data": tiny_png((50, 50, 200)), "scope": "personal"},
        )
        shared_bg = self.a.api(
            f"/api/rooms/{self.rid}/background",
            {"data": tiny_png((120, 120, 40)), "scope": "room"},
        )
        staged_att = self.b.api(
            f"/api/rooms/{self.rid}/attachments",
            {"data": tiny_png((90, 90, 90)), "filename": "secret-unsent-clue.png"},
        )["attachment"]
        bound_att = self.b.api(
            f"/api/rooms/{self.rid}/attachments",
            {"data": tiny_png((180, 180, 10)), "filename": "shared-table-clue.png"},
        )["attachment"]
        self.b.action(
            self.rid,
            "chat.send",
            {"channel": "ic", "text": "带图发言保留", "attachments": [bound_att["id"]]},
        )
        # User B as assistant with npc perm uploads an NPC avatar and speaks in IC
        self.a.action(
            self.rid,
            "seat.update",
            {"seat": self.b_seat, "role": "assistant", "permissions": ["npc"]},
        )
        npc = self.b.action(self.rid, "npc.save", {"name": "酒馆老板"})["npc"]
        npc_av = self.b.api(
            f"/api/rooms/{self.rid}/npcs/{npc['id']}/avatar",
            {"data": tiny_png((140, 80, 180))},
        )
        self.b.action(
            self.rid,
            "chat.send",
            {"channel": "ic", "text": "欢迎光临", "asNpc": npc["id"]},
        )

        # Preview counts owned avatars/backgrounds without leaking URLs/IDs/filenames
        preview = self.a.api(self.path)
        self.assertEqual(preview["avatars"], 2)  # user + agent (not shared NPC)
        self.assertEqual(preview["backgrounds"], 1)
        encoded_preview = encode(preview)
        for secret in (
            user_av["avatarId"],
            ai_av["avatarId"],
            personal_bg["desktopBackground"]["personal"]["assetId"],
            "secret-unsent-clue.png",
            "shared-table-clue.png",
        ):
            self.assertNotIn(secret, encoded_preview)

        # Uploading a new personal background invalidates preview (409)
        self.b.api(
            f"/api/rooms/{self.rid}/background",
            {"data": tiny_png((60, 70, 80)), "scope": "personal"},
        )
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Re-preview and delete account B
        fresh = self.a.api(self.path)
        result = self.a.api(self.path, self.confirm(fresh))
        self.assertEqual(result["counts"]["avatars"], 2)
        self.assertEqual(result["counts"]["backgrounds"], 1)

        # Zero user_id or departed seat_id remains in any media table
        with self.site.db.transaction() as con:
            for table, cols in (
                ("avatar_assets", "owner_user"),
                ("background_assets", "owner_user"),
                ("room_backgrounds", "user_id"),
                ("room_attachments", "uploader_user,uploader_seat"),
            ):
                ids = {v for r in con.execute(f"SELECT {cols} FROM {table}") for v in r}
                self.assertFalse(ids.intersection({self.b_id, self.b_seat}), table)
            # Staged upload was deleted; bound chat image, NPC avatar, and shared room bg survive
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM room_attachments WHERE id=?", (staged_att["id"],)
                ).fetchone()
            )
            self.assertIsNotNone(
                con.execute(
                    "SELECT 1 FROM room_attachments WHERE id=?", (bound_att["id"],)
                ).fetchone()
            )
            self.assertIsNotNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (npc_av["avatarId"],)
                ).fetchone()
            )
            self.assertIsNotNone(
                con.execute(
                    "SELECT 1 FROM background_assets WHERE id=?",
                    (shared_bg["desktopBackground"]["shared"]["assetId"],),
                ).fetchone()
            )
            # User and agent avatars were deleted
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (user_av["avatarId"],)
                ).fetchone()
            )
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (ai_av["avatarId"],)
                ).fetchone()
            )
        # Surviving admin A can still fetch bound chat image, shared NPC avatar, and shared background
        with self.a.client.open(self.site.origin + bound_att["url"], timeout=10) as r:
            self.assertEqual(r.status, 200)
        with self.a.client.open(self.site.origin + npc_av["avatar"], timeout=10) as r:
            self.assertEqual(r.status, 200)
        with self.a.client.open(
            self.site.origin + shared_bg["desktopBackground"]["shared"]["url"],
            timeout=10,
        ) as r:
            self.assertEqual(r.status, 200)

    def test_account_deletion_reused_request_id_across_accounts_and_rejoin_no_integrity_error(self):
        import base64
        import io
        from PIL import Image

        def tiny_png(rgb):
            buf = io.BytesIO()
            Image.new("RGB", (24, 24), rgb).save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        # User C joins the same room as B; both B and C upload bound chat images with identical requestId!
        c = Player(self.site.origin)
        c_id = self.site.auth(c, "SecondDeparting")["id"]
        self.site.join(self.rid, c, self.a)
        shared_req_id = "shared-upload-req-001"
        att_b1 = self.b.api(
            f"/api/rooms/{self.rid}/attachments",
            {"data": tiny_png((10, 20, 30)), "filename": "b1.png", "requestId": shared_req_id},
        )["attachment"]
        self.b.action(
            self.rid,
            "chat.send",
            {"channel": "ic", "text": "B首图", "attachments": [att_b1["id"]]},
        )
        # B leaves and rejoins the same room (getting a fresh seat ID) and reuses the SAME requestId!
        self.b.action(self.rid, "room.leave", {})
        self.site.join(self.rid, self.b, self.a)
        att_b2 = self.b.api(
            f"/api/rooms/{self.rid}/attachments",
            {"data": tiny_png((40, 50, 60)), "filename": "b2.png", "requestId": shared_req_id},
        )["attachment"]
        self.b.action(
            self.rid,
            "chat.send",
            {"channel": "ic", "text": "B重进图", "attachments": [att_b2["id"]]},
        )
        # C also uploads a bound image using the exact same requestId
        att_c = c.api(
            f"/api/rooms/{self.rid}/attachments",
            {"data": tiny_png((70, 80, 90)), "filename": "c1.png", "requestId": shared_req_id},
        )["attachment"]
        c.action(
            self.rid,
            "chat.send",
            {"channel": "ic", "text": "C图", "attachments": [att_c["id"]]},
        )

        # Delete BOTH B and C -> must NOT trigger UNIQUE constraint failure on room_attachments_req!
        self.assertTrue(self.a.api(self.path, self.confirm())["deleted"])
        c_path = f"/api/admin/users/{c_id}/delete"
        c_preview = self.a.api(c_path)
        self.assertTrue(
            self.a.api(
                c_path,
                {"impact": c_preview["impact"], "confirmName": c_preview["user"]["name"]},
            )["deleted"]
        )
        with self.site.db.transaction() as con:
            rows = con.execute(
                "SELECT id,uploader_user,uploader_seat,request_id FROM room_attachments WHERE room=?",
                (self.rid,),
            ).fetchall()
            self.assertEqual({r["id"] for r in rows}, {att_b1["id"], att_b2["id"], att_c["id"]})
            for row in rows:
                self.assertEqual(row["uploader_user"], "")
                self.assertEqual(row["uploader_seat"], "")
                self.assertIsNone(row["request_id"])

    def test_local_preview_neither_creates_a_file_nor_upgrades_an_older_database(self):
        path = self.site.db.path.with_name("previous admin.sqlite3")
        args = ["--db", str(path), "delete", "Legacy", "--preview"]
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            admin.main(args)
        self.assertFalse(path.exists())
        with contextlib.closing(sqlite3.connect(path)) as con:
            con.execute("CREATE TABLE users(id TEXT PRIMARY KEY,name TEXT,salt BLOB,password BLOB)")
            con.execute("INSERT INTO users VALUES(?,?,NULL,NULL)", (uid(), "Legacy"))
            con.commit()
        original = path.read_bytes()
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            admin.main(args)
        self.assertEqual(path.read_bytes(), original)

    def local(self, *args, answer=None, status=0):
        output = io.StringIO()
        with (contextlib.redirect_stdout(output), contextlib.redirect_stderr(output),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch("builtins.input", side_effect=answer if callable(answer) else None, return_value=answer) as ask):
            code = 0
            try:
                admin.main(["--db", str(self.site.db.path), *args])
            except SystemExit as exc:
                code = exc.code
            self.assertEqual(code, status, output.getvalue())
            if answer is None:
                ask.assert_not_called()
        return output.getvalue()

    def test_local_preview_cancel_mismatch_last_admin_and_reconfirmation(self):
        preview = self.local("delete", "Owner", "--preview")
        self.assertIn(self.b_id, preview)
        self.assertIn(self.b_seat, preview)
        self.assertIn(self.rid, preview)
        self.assertIn("保留", preview)
        self.assertIn("取消", self.local("delete", "Owner", answer=""))
        self.assertIn("不匹配", self.local("delete", "Owner", answer="Owner ", status=1))
        self.assertIn("至少一名", self.local("delete", "Site admin", status=1))

        def change_during_prompt(_):
            self.site.make_agent(name="Added during preview")
            return "Owner"

        self.assertIn("重新预览", self.local("delete", "Owner", answer=change_during_prompt, status=1))
        self.assertEqual(self.b.api("/api/me")["user"]["id"], self.b_id)
        run = subprocess.run(
            [sys.executable, "-B", "-m", "admin", "--db", str(self.site.db.path), "delete", "Owner"],
            input="Owner\n", text=True, encoding="utf-8", capture_output=True, timeout=10,
        )
        self.assertEqual(run.returncode, 1)
        self.assertIn("交互式终端", run.stderr)
        result = self.local("delete", "Owner", answer="Owner")
        self.assertIn("已删除账号", result)
        self.assertIn("Added during preview", result)
        self.assertIsNone(self.b.api("/api/me")["user"])
        self.assertEqual(self.a.api("/api/admin/audit")["items"][0]["action"], "user.delete")

    def test_local_return_never_reactivates_pre_delegation_terminal_work(self):
        rid = self.rid
        seat = self.a.action(rid, "seat.add", {"name": "Handed back"})["seat"]
        request = self.a.action(rid, "control.request", {"seat": seat, "operation": "memory.list"})
        self.a.action(rid, "chat.send", {"channel": "terminal/" + seat, "text": "prior request"})
        self.a.action(rid, "seat.update", {"seat": seat, "admin": self.b_id})
        self.b.action(rid, "chat.send", {"channel": "terminal/" + seat, "text": "private to B"})
        previous = self.b.action(rid, "seat.key", {"seat": seat})["credential"]
        identify = self.site.bridge.api("/api/bridge/identify", {"credential": previous})
        lease = self.site.bridge.api("/api/bridge/connect", {
            "credential": previous, "manifest": identify,
        })["lease"]
        self.local("delete", "Owner", answer="Owner")
        self.site.expect_http(401, self.site.state, lease)
        item = self.a.action(rid, "seat.key", {"seat": seat})
        info = self.site.bridge.api("/api/bridge/identify", {"credential": item["credential"]})
        fresh = self.site.bridge.api("/api/bridge/connect", {
            "credential": item["credential"], "manifest": info,
        })["lease"]
        active = self.site.state(fresh)
        self.assertFalse(active["control"])
        self.assertFalse(active["jobs"])
        self.assertNotIn("private to B", encode(self.site.room_view(rid, self.a)["controls"]))
        self.site.expect_http(403, self.site.bridge.api, "/api/bridge/action", {
            "id": uid(), "op": "bridge.control_result",
            "data": {"request": request["id"], "text": "late result"},
        }, token=fresh)

    def test_local_handoff_does_not_delete_and_old_confirmation_does_not_follow_name(self):
        owned = self.site.make_room()
        self.site.join(owned, self.a)
        successor = self.site.room_view(owned, self.a)["me"]["id"]
        self.b.action(owned, "seat.update", {"seat": successor, "role": "kp"})
        self.assertIn("需交接", self.local("delete", "Owner", status=1))
        self.local("transfer-room", "Owner", owned, self.a_id, answer="wrong", status=1)
        self.assertEqual(self.site.room_view(owned)["owner"], self.b_id)
        self.local("transfer-room", "Owner", owned, self.a_id, answer="Site admin")
        self.assertEqual(self.site.room_view(owned)["owner"], self.a_id)
        new_b = Player(self.site.origin)

        def replace_during_prompt(_):
            self.a.api(self.path, self.confirm())
            self.site.auth(new_b, "Owner")
            return "Owner"

        self.assertIn("不存在", self.local("delete", "Owner", answer=replace_during_prompt, status=1))
        self.assertNotEqual(new_b.api("/api/me")["user"]["id"], self.b_id)

    def test_rejects_member_self_wrong_name_stale_scope_and_replay(self):
        self.site.expect_http(403, self.b.api, self.path)
        self.site.expect_http(403, self.b.api, self.path, {})
        own = f"/api/admin/users/{self.a_id}/delete"
        self.site.expect_http(403, self.a.api, own, {"confirmName": "Site admin", "impact": "x"})
        review = self.a.api(self.path)
        confirm = self.confirm(review)
        self.site.expect_http(400, self.a.api, self.path, dict(confirm, confirmName="owner"))
        self.site.expect_http(400, self.a.api, self.path, {"confirmName": "Owner"})
        self.site.make_agent()
        self.site.expect_http(409, self.a.api, self.path, confirm)
        self.assertEqual(self.b.api("/api/me")["user"]["id"], self.b_id)
        final = self.confirm()
        self.a.action(self.rid, "chat.send", {"text": "unrelated new message"})
        self.assertTrue(self.a.api(self.path, final)["deleted"])
        replacement = Player(self.site.origin)
        later = self.site.auth(replacement, "Owner")
        self.assertNotEqual(later["id"], self.b_id)
        self.site.expect_http(404, self.a.api, self.path, final)
        self.assertEqual(replacement.api("/api/me")["user"]["id"], later["id"])

    def test_ai_kp_remaining_host_requires_matching_lease_type_and_valid_lobby_assignment(self):
        self.a.action(self.rid, "seat.update", {"seat": self.b_seat, "role": "kp"})
        a_seat = self.site.room_view(self.rid, self.a)["me"]["id"]
        self.a.action(self.rid, "seat.update", {"seat": a_seat, "role": "pl"})

        # Lobby AI KP: valid agent_lease + active owner in open room covers the room.
        aid, _token, lobby_sid, _lease = self.agent(self.a, "Lobby KP", self.rid, role="kp")
        item, _ = self.room_preview(self.rid)
        self.assertEqual(item["blockers"], [])

        # Mismatched key type ('lease' instead of 'agent_lease') must not satisfy remaining_host.
        with self.site.db.transaction(True) as con:
            con.execute(
                "UPDATE keys SET type='lease' WHERE room=? AND seat=? AND type='agent_lease'",
                (self.rid, lobby_sid),
            )
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        with self.site.db.transaction(True) as con:
            con.execute(
                "UPDATE keys SET type='agent_lease' WHERE room=? AND seat=? AND type='lease'",
                (self.rid, lobby_sid),
            )
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])

        # Invalid valid_lease (revoked token_hash, moved active_room, or missing seat binding)
        # must fail even while a stale agent_lease key and online seat status remain.
        with self.site.db.transaction(True) as con:
            saved_token = con.execute(
                "SELECT token_hash FROM agent_accounts WHERE id=?", (aid,)
            ).fetchone()["token_hash"]
            con.execute("UPDATE agent_accounts SET token_hash=NULL WHERE id=?", (aid,))
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        with self.site.db.transaction(True) as con:
            con.execute(
                "UPDATE agent_accounts SET token_hash=?, active_room=NULL WHERE id=?",
                (saved_token, aid),
            )
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        with self.site.db.transaction(True) as con:
            con.execute("UPDATE agent_accounts SET active_room=? WHERE id=?", (self.rid, aid))
            con.execute("DELETE FROM agent_seats WHERE agent=? AND room=?", (aid, self.rid))
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        with self.site.db.transaction(True) as con:
            con.execute("INSERT INTO agent_seats VALUES(?,?,?)", (aid, self.rid, lobby_sid))
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])
        self.a.action(self.rid, "seat.remove", {"seat": lobby_sid})

        # Legacy AI KP: valid 'lease' covers the room, but 'agent_lease' must not.
        legacy_sid, _legacy_lease = self.connect_legacy(self.a, self.rid, "Legacy KP", role="kp")
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])
        with self.site.db.transaction(True) as con:
            con.execute(
                "UPDATE keys SET type='agent_lease' WHERE room=? AND seat=? AND type='lease'",
                (self.rid, legacy_sid),
            )
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))
        with self.site.db.transaction(True) as con:
            con.execute(
                "UPDATE keys SET type='lease' WHERE room=? AND seat=? AND type='agent_lease'",
                (self.rid, legacy_sid),
            )
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])
        self.assertTrue(self.a.api(self.path, self.confirm())["deleted"])

    def test_ai_kp_cannot_cover_last_human_host_without_active_owner(self):
        owner_c = Player(self.site.origin)
        c_id = self.site.auth(owner_c, "Room owner")["id"]
        rid = self.site.make_room("Shared", player=owner_c)
        self.site.join(rid, self.a, owner_c)
        self.site.join(rid, self.b, owner_c)
        c_seat = self.site.room_view(rid, owner_c)["me"]["id"]
        b_seat = self.site.room_view(rid, self.b)["me"]["id"]
        owner_c.action(rid, "seat.update", {"seat": b_seat, "role": "kp"})
        owner_c.action(rid, "seat.update", {"seat": c_seat, "role": "pl"})
        _aid, _token, lobby_sid, _lobby_lease = self.agent(self.a, "Active Lobby KP", rid)
        owner_c.action(rid, "seat.update", {"seat": lobby_sid, "role": "kp"})
        legacy_sid, _legacy_lease = self.connect_legacy(self.a, rid, "Active Legacy KP", role="pl")
        owner_c.action(rid, "seat.update", {"seat": legacy_sid, "role": "kp"})
        self.assertEqual(self.room_preview(rid)[0]["blockers"], [])

        # Disabling the room owner leaves no active human steward even with live Lobby + Legacy AI KPs.
        self.a.api(f"/api/admin/users/{c_id}", {"disabled": True})
        item, preview = self.room_preview(rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # A reset_required owner is also inactive and cannot steward the room.
        self.a.api(f"/api/admin/users/{c_id}", {"disabled": False})
        reset = self.a.api(f"/api/admin/users/{c_id}/password", {"requestId": uid()})
        item, preview = self.room_preview(rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Disabled owner + archived room + live Legacy AI KP is likewise blocked.
        self.b.action(rid, "room.archive", {"archived": True})
        self.a.api(f"/api/admin/users/{c_id}", {"disabled": True})
        item, preview = self.room_preview(rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Re-enabling the owner, completing password reset, and unarchiving restores stewardship.
        self.a.api(f"/api/admin/users/{c_id}", {"disabled": False})
        reset = self.a.api(f"/api/admin/users/{c_id}/password", {"requestId": uid()})
        owner_c.api("/api/password-reset", {
            "token": reset["resetToken"], "password": test_agent_accounts.PASSWORD,
        })
        self.site.auth(owner_c, "Room owner", "login")
        owner_c.action(rid, "room.archive", {"archived": False})
        self.assertEqual(self.room_preview(rid)[0]["blockers"], [])
        self.assertTrue(self.a.api(self.path, self.confirm())["deleted"])

    def test_ai_kp_cannot_cover_last_human_host_in_archived_or_site_archived_room(self):
        self.a.action(self.rid, "seat.update", {"seat": self.b_seat, "role": "kp"})
        a_seat = self.site.room_view(self.rid, self.a)["me"]["id"]
        self.a.action(self.rid, "seat.update", {"seat": a_seat, "role": "pl"})
        legacy_sid, legacy_lease = self.connect_legacy(self.a, self.rid, "Archive KP", role="kp")
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])

        # Campaign-archived room: Legacy AI KP keeps its lease but cannot unarchive or run campaign ops.
        self.a.action(self.rid, "room.archive", {"archived": True})
        self.site.expect_http(403, self.site.bridge.api, "/api/bridge/action", {
            "id": uid(), "op": "room.archive", "data": {"archived": False},
        }, token=legacy_lease)
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Site-archived room: even a stale lease row in keys cannot satisfy remaining_host.
        self.a.action(self.rid, "room.archive", {"archived": False})
        self.a.api(f"/api/admin/rooms/{self.rid}", {"archived": True})
        with self.site.db.transaction(True) as con:
            con.execute(
                "INSERT INTO keys VALUES(?,?,?,?,?)",
                (digest("stale-site-archive-lease"), self.rid, legacy_sid, "lease", int(time.time()) + 3600),
            )
        item, preview = self.room_preview(self.rid)
        self.assertTrue(item["blockers"])
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Restoring site-archive and archiving again: the active human owner (as steward)
        # can promote themselves to human KP while archived, unblocking deletion.
        self.a.api(f"/api/admin/rooms/{self.rid}", {"archived": False})
        self.a.action(self.rid, "room.archive", {"archived": True})
        self.a.action(self.rid, "seat.update", {"seat": a_seat, "role": "kp"})
        self.assertEqual(self.room_preview(self.rid)[0]["blockers"], [])
        self.assertTrue(self.a.api(self.path, self.confirm())["deleted"])

    def test_expired_session_purge_by_unrelated_login_does_not_stale_preview(self):
        # Active session creation and revocation must still invalidate an existing preview.
        preview = self.a.api(self.path)
        second_browser = Player(self.site.origin)
        self.site.auth(second_browser, "Owner", "login")
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        preview = self.a.api(self.path)
        self.a.api(f"/api/admin/users/{self.b_id}/sessions", {})
        self.site.expect_http(409, self.a.api, self.path, self.confirm(preview))

        # Re-establish one active session plus two expired sessions (past and boundary).
        self.site.auth(self.b, "Owner", "login")
        now = int(time.time())
        expired_keys = (digest("expired-past-session"), digest("expired-boundary-session"))
        with self.site.db.transaction(True) as con:
            con.execute("INSERT INTO sessions VALUES(?,?,?)", (expired_keys[0], self.b_id, now - 60))
            con.execute("INSERT INTO sessions VALUES(?,?,?)", (expired_keys[1], self.b_id, now))
            before = {
                r["key"]
                for r in con.execute("SELECT key FROM sessions WHERE user=?", (self.b_id,))
            }
        self.assertTrue(set(expired_keys).issubset(before))

        preview = self.a.api(self.path)
        # Unrelated user registration and login run Database.session()'s global expiry purge.
        outsider = Player(self.site.origin)
        self.site.auth(outsider, "Outsider")
        outsider_login = Player(self.site.origin)
        self.site.auth(outsider_login, "Outsider", "login")

        with self.site.db.transaction() as con:
            remaining = {
                r["key"]
                for r in con.execute("SELECT key FROM sessions WHERE user=?", (self.b_id,))
            }
        self.assertFalse(remaining.intersection(expired_keys))
        self.assertEqual(len(remaining), 1)

        # Confirmation using the pre-purge preview must succeed without a spurious 409.
        result = self.a.api(self.path, self.confirm(preview))
        self.assertTrue(result["deleted"])
        with self.site.db.transaction() as con:
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM sessions WHERE user=?", (self.b_id,)).fetchone()[0],
                0,
            )
