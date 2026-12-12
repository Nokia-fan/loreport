"""SQL and API checks for event writes, catch-up, export and combat chat."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import game
import room
import scenes
from server import App, export
from storage import Database, load_room, save


class RoomHotPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / "site.sqlite")
        self.addCleanup(self.db.close)
        self.app = App(self.db)
        with self.db.transaction(True) as con:
            self.rid = room.create(
                con, {"id": "owner", "name": "Host"}, {"name": "Combat fixture"}
            )["id"]
            state = load_room(con, self.rid)
            self.kp = next(iter(state["seats"]))
            ai = room.make_seat("owner", "Agent", "pl", "ai")
            self.ai = ai["id"]
            ai.update(status="online", wake="free")
            state["seats"][self.ai] = ai
            room.seen(con, state, ai)
            kp = state["seats"][self.kp]

            def ignore_event(text, audience=None):
                pass

            game.apply(state, ai, "game.card_create", {"name": "Scout"}, ignore_event)
            game.apply(state, kp, "game.card_create", {"name": "Keeper"}, ignore_event)
            state["game"]["cards"][self.kp]["archive"]["private-source"] = (
                "secret archive"
            )
            state["game"]["cards"][self.kp]["core"].update(HP=7, HP_MAX=8)
            reader = room.make_seat("reader", "Reader", "assistant")
            self.reader = reader["id"]
            state["seats"][self.reader] = reader
            game.apply(state, kp, "game.mode", {"mode": "combat"}, ignore_event)
            game.apply(
                state,
                kp,
                "game.unit",
                {"id": "current-unit", "name": "Scout", "seat": self.ai, "score": 10},
                ignore_event,
            )
            game.apply(state, kp, "game.next", {}, ignore_event)
            self.field = scenes.apply(
                state,
                kp,
                "scene.create",
                {"kind": "map", "name": "Field"},
                ignore_event,
            )["id"]
            scenes.apply(
                state,
                kp,
                "scene.settings",
                {"scene": self.field, "fog": False},
                ignore_event,
            )
            scenes.apply(
                state,
                kp,
                "scene.token",
                {
                    "scene": self.field,
                    "initiative": "current-unit",
                    "name": "Scout",
                    "x": 20,
                    "y": 20,
                },
                ignore_event,
            )
            self.secret_scene = scenes.apply(
                state,
                kp,
                "scene.create",
                {"kind": "board", "name": "Secrets", "visibility": [self.kp]},
                ignore_event,
            )["id"]
            state["modules"]["large-module"] = {
                "id": "large-module",
                "kind": "module",
                "name": "Background",
                "text": "cold-module-payload" * 1000,
            }
            save(con, state)

    def action(self, op, data):
        with self.db.transaction(True) as con:
            state = load_room(con, self.rid)
            return self.app.action(
                con,
                state,
                state["seats"][self.kp],
                {"op": op, "id": room.uid(), "data": data},
            )

    def reader_view(self, statements=None):
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            if statements is not None:
                con._connection.set_trace_callback(statements.append)
            try:
                return room.project(
                    con, state, state["seats"][self.reader], with_events=False
                )
            finally:
                if statements is not None:
                    con._connection.set_trace_callback(None)

    def keeper_card(self, view):
        return next(card for card in view["game"]["cards"] if card["seat"] == self.kp)

    def test_campaign_projection_reuses_only_unchanged_authorized_sections(self):
        with (
            patch.object(room.game, "project", wraps=game.project) as game_projects,
            patch.object(
                room.scenes, "project", wraps=scenes.project
            ) as scene_projects,
        ):
            first = self.reader_view()
            first["game"]["cards"].clear()
            first["scenes"]["items"].clear()
            self.action(
                "chat.send", {"channel": "ooc", "text": "Retain cold projection"}
            )
            public = self.reader_view()
            self.assertGreater(public["revision"], first["revision"])
            self.assertEqual(
                (game_projects.call_count, scene_projects.call_count), (1, 1)
            )
        self.assertEqual(self.keeper_card(public)["archive"], {})
        self.assertEqual(
            [scene["id"] for scene in public["scenes"]["items"]], [self.field]
        )
        self.assertTrue(public["scenes"]["items"][0]["tokens"])

        self.action(
            "seat.update", {"seat": self.reader, "permissions": ["cards", "map"]}
        )
        granted = self.reader_view()
        self.assertEqual(
            self.keeper_card(granted)["archive"]["private-source"], "secret archive"
        )
        self.assertIn(
            self.secret_scene, [scene["id"] for scene in granted["scenes"]["items"]]
        )

        self.action("seat.update", {"seat": self.reader, "permissions": []})
        revoked = self.reader_view()
        self.assertEqual(self.keeper_card(revoked)["archive"], {})
        self.assertEqual(
            [scene["id"] for scene in revoked["scenes"]["items"]], [self.field]
        )

        self.action("room.settings", {"teamHP": "exact"})
        self.assertEqual(self.keeper_card(self.reader_view())["hp"], 7)
        self.action("game.unit", {"id": "current-unit", "hidden": True})
        self.assertEqual(self.reader_view()["scenes"]["items"][0]["tokens"], [])
        self.action("scene.settings", {"scene": self.secret_scene, "visibility": "all"})
        self.assertIn(
            self.secret_scene,
            [scene["id"] for scene in self.reader_view()["scenes"]["items"]],
        )

    def test_combat_chat_and_job_use_hot_state_and_insert_event_once(self):
        statements = []
        with self.db.transaction(True) as con:
            con._connection.set_trace_callback(statements.append)
            try:
                state = load_room(con, self.rid)
                kp = state["seats"][self.kp]
                ai = state["seats"][self.ai]
                result = self.app.action(
                    con,
                    state,
                    kp,
                    {
                        "op": "chat.send",
                        "id": "combat-chat",
                        "data": {
                            "channel": "ic",
                            "text": "Make your move",
                            "mentions": [self.ai],
                        },
                    },
                )
                jobs = self.app.jobs(con, state, ai)
                revision = state["revision"]
                self.assertEqual(jobs[0]["event"]["id"], result["id"])
                self.assertEqual(jobs[0]["event"]["revision"], revision)
                self.assertEqual(jobs[0]["event"]["identity"], "主持 · Host")
            finally:
                con._connection.set_trace_callback(None)
        sql = [statement.lower().strip() for statement in statements]
        self.assertFalse(any("room_sections" in statement for statement in sql))
        writes = [
            statement
            for statement in sql
            if statement.startswith(("insert into events", "update events"))
        ]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("insert into events"))
        self.assertIn("returning id", writes[0])
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            events = room.events(con, state, state["seats"][self.kp], revision - 1)
            self.assertEqual([event["id"] for event in events], [result["id"]])

    def test_free_chat_aliases_are_hot_and_reflect_current_templates(self):
        self.action("game.mode", {"mode": "free"})
        template = self.action("module.save", {"kind": "npc", "name": "Gatekeeper"})
        self.action("module.save", {"kind": "monster", "name": "Echo"})
        self.action("module.save", {"kind": "npc", "name": "Echo"})
        self.assertEqual(self.reader_view()["npcAliases"], [])

        def send_as(alias):
            statements = []
            with self.db.transaction(True) as con:
                state = load_room(con, self.rid)
                con._connection.set_trace_callback(statements.append)
                try:
                    return self.app.action(
                        con,
                        state,
                        state["seats"][self.reader],
                        {
                            "op": "chat.send",
                            "id": room.uid(),
                            "data": {"channel": "ic", "text": "Take care", "as": alias},
                        },
                    )
                finally:
                    con._connection.set_trace_callback(None)
                    self.assertFalse(any("room_sections" in sql for sql in statements))

        with self.assertRaises(PermissionError):
            send_as("Gatekeeper")
        self.action("seat.update", {"seat": self.reader, "permissions": ["npc"]})
        projection_sql = []
        permitted = self.reader_view(projection_sql)
        self.assertEqual(permitted["npcAliases"], ["Gatekeeper", "Echo", "Echo"])
        self.assertEqual(permitted["modules"], [])
        self.assertFalse(
            any("room_sections" in sql and "'modules'" in sql for sql in projection_sql)
        )

        result = send_as("Gatekeeper")
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            event = room.events(con, state, state["seats"][self.reader])[-1]
        self.assertEqual(event["id"], result["id"])
        self.assertEqual((event["identity"], event["portrayal"]), ("Gatekeeper", "npc"))

        self.action("module.save", {"id": template["id"], "name": "Warden"})
        self.assertEqual(self.reader_view()["npcAliases"], ["Warden", "Echo", "Echo"])
        with self.assertRaises(PermissionError):
            send_as("Gatekeeper")
        send_as("Warden")

        self.action("module.delete", {"id": template["id"]})
        self.assertEqual(self.reader_view()["npcAliases"], ["Echo", "Echo"])
        with self.assertRaises(PermissionError):
            send_as("Warden")

    def export_sql(self, mode):
        statements = []
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            con._connection.set_trace_callback(statements.append)
            try:
                body = export(con, state, state["seats"][self.kp], mode)
            finally:
                con._connection.set_trace_callback(None)
        return body, statements

    def test_export_query_count_and_visibility_survive_timeline_corrections(self):
        with self.db.transaction(True) as con:
            state = load_room(con, self.rid)
            kp = state["seats"][self.kp]
            command = room.Commands(con, state, kp)
            first = command.record(kp, "ic", "original (out-of-character aside)")
            save(con, state)
        self.assertEqual(len(self.export_sql("full")[1]), 1)
        self.assertEqual(len(self.export_sql("story")[1]), 1)

        with self.db.transaction(True) as con:
            state = load_room(con, self.rid)
            kp = state["seats"][self.kp]
            command = room.Commands(con, state, kp)
            command.run(
                "timeline.edit",
                {
                    "event": first["id"],
                    "text": "corrected (out-of-character aside)",
                },
            )
            hidden = command.record(kp, "ic", "hidden marker")
            command.run("timeline.edit", {"event": hidden["id"], "hide": True})
            command.record(kp, "system", "private system marker", audience=[self.kp])
            command.record(kp, "dm/fixture", "private DM marker", audience=[self.kp])
            command.record(kp, "ooc", "public OOC marker")
            for index in range(50):
                command.record(kp, "ic", f"public event {index}")
            save(con, state)

        full, full_queries = self.export_sql("full")
        story, story_queries = self.export_sql("story")
        self.assertEqual(len(full_queries), 1)
        self.assertEqual(len(story_queries), 1)
        for report in (full, story):
            self.assertIn(b"corrected", report)
            self.assertIn(b"public event 49", report)
            for marker in (
                b"original",
                b"hidden marker",
                b"private system",
                b"private DM",
            ):
                self.assertNotIn(marker, report)
        self.assertIn(b"out-of-character aside", full)
        self.assertIn(b"public OOC marker", full)
        self.assertNotIn(b"out-of-character aside", story)
        self.assertNotIn(b"public OOC marker", story)

        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            events = room.events(con, state, state["seats"][self.kp], first["revision"])
            self.assertEqual(events[0]["id"], first["id"])
            self.assertEqual(events[0]["version"], 2)
            self.assertEqual(events[1]["id"], hidden["id"])
            self.assertEqual(events[1]["text"], "")


if __name__ == "__main__":
    unittest.main()
