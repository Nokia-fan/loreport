"""Exercise the SQLite upgrade and snapshot boundary on disposable databases."""

import base64
import hashlib
import sqlite3
import unittest
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from room import create
from room_runtime import RoomRuntime
from storage import (
    Database,
    SCHEMA_VERSION,
    after_commit,
    cached_campaign_projection,
    combat_state,
    encode,
    insert_room,
    load_map_image,
    load_room,
    npc_aliases,
    save,
)


def fixture(rid="room", revision=7):
    return {
        "id": rid,
        "revision": revision,
        "invite": "invite-" + rid,
        "name": "雾港",
        "owner": "owner",
        "archived": False,
        "seats": {
            "kp": {
                "id": "kp",
                "name": "主持",
                "role": "kp",
                "kind": "human",
                "owner": "owner",
                "admin": "owner",
                "permissions": ["combat"],
            },
            "ai": {
                "id": "ai",
                "name": "调查员",
                "role": "pl",
                "kind": "ai",
                "owner": "member",
                "admin": "owner",
                "agentId": "registered-agent",
            },
        },
        "settings": {"frozen": False},
        "game": {
            "mode": "combat",
            "current": "unit",
            "round": 3,
            "initiative": [
                {"id": "unit", "name": "调查员", "seat": "ai", "hidden": True},
            ],
            "ledger": [{"detail": {"value": "秘" * 15000}}],
        },
        "scenes": {"items": []},
        "modules": {"unknown": {"metadata": [None, False, "🪞", 2**80]}},
        "legacyFields": {"value": [[], {}, None, {"name": "线索"}]},
    }


class SQLiteUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "isolated.sqlite3"

    def connect(self, *, pool_size=0):
        database = Database(self.path, pool_size=pool_size)
        self.addCleanup(database.close)
        return database

    def write_legacy_database(self, rooms):
        with closing(sqlite3.connect(self.path)) as con:
            con.executescript("""
                CREATE TABLE rooms(id TEXT PRIMARY KEY,invite TEXT UNIQUE,revision INTEGER,updated INTEGER,body TEXT);
                CREATE TABLE members(room TEXT,user TEXT,seat TEXT,PRIMARY KEY(room,user));
                CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,room TEXT,body TEXT);
                CREATE INDEX events_revision ON events(room,json_extract(body,'$.revision'));
                CREATE TABLE corrections(event INTEGER,version INTEGER,body TEXT,PRIMARY KEY(event,version));
                CREATE TABLE map_assets(room TEXT,key TEXT,body BLOB,PRIMARY KEY(room,key));
                CREATE TABLE audio_assets(room TEXT,key TEXT,mime TEXT,body BLOB,PRIMARY KEY(room,key));
                CREATE TABLE receipts(room TEXT,seat TEXT,client_id TEXT,signature TEXT,result TEXT,
                    PRIMARY KEY(room,seat,client_id));
            """)
            con.executemany("INSERT INTO rooms VALUES(?,?,?,?,?)", rooms)
            event = {
                "id": 19,
                "revision": 6,
                "version": 2,
                "acl": {"permission": "combat"},
            }
            con.execute("INSERT INTO events VALUES(?,?,?)", (19, "room", encode(event)))
            con.execute(
                "INSERT INTO corrections VALUES(19,1,?)", ('{"text":"before"}',)
            )
            con.execute(
                "INSERT INTO map_assets VALUES(?,?,?)",
                ("room", "existing-image", b"png"),
            )
            con.execute(
                "INSERT INTO audio_assets VALUES(?,?,?,?)",
                ("room", "audio", "audio/ogg", b"ogg"),
            )
            con.execute("INSERT INTO members VALUES('room','owner','kp')")
            con.execute("INSERT INTO receipts VALUES('room','kp','retry','same','{}')")
            con.commit()
        return event

    def test_migrates_legacy_records_without_advancing_revision(self):
        campaign = fixture()
        campaign["modules"].update(
            first={"kind": "npc", "name": "塔守"},
            second={"kind": "monster", "name": "塔守"},
            third={"kind": "npc", "name": "药师"},
        )
        campaign["scenes"]["items"].append(
            {"id": "scene", "image": "map:existing-image"}
        )
        lounge = fixture("lounge", 12)
        lounge.update(kind="lounge", game=None)
        del lounge["scenes"]
        event = self.write_legacy_database(
            [
                ("room", campaign["invite"], 7, 1, encode({**campaign, "revision": 6})),
                ("lounge", lounge["invite"], 12, 2, encode(lounge)),
            ]
        )
        db = self.connect()
        with db.transaction() as con:
            self.assertEqual(
                con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(dict(load_room(con, "room")), campaign)
            self.assertEqual(dict(load_room(con, "lounge")), lounge)
            self.assertEqual(
                npc_aliases(load_room(con, "room")), ["塔守", "塔守", "药师"]
            )
            self.assertEqual(npc_aliases(load_room(con, "lounge")), [])
            row = con.execute(
                "SELECT name,kind,owner,archived,seat_count,updated,body FROM rooms WHERE id='room'"
            ).fetchone()
            self.assertEqual(tuple(row)[:6], ("雾港", "campaign", "owner", 0, 2, 1))
            self.assertNotIn("modules", row["body"])
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT name,role,owner,admin,agent_id FROM room_seats WHERE room='room' AND seat='ai'"
                    ).fetchone()
                ),
                ("调查员", "pl", "member", "owner", "registered-agent"),
            )
            self.assertEqual(
                tuple(con.execute("SELECT id,revision,body FROM events").fetchone()),
                (19, 6, encode(event)),
            )
            self.assertEqual(
                con.execute("SELECT body FROM corrections").fetchone()[0],
                '{"text":"before"}',
            )
            self.assertEqual(
                con.execute("SELECT body FROM audio_assets").fetchone()[0], b"ogg"
            )
            self.assertEqual(
                con.execute("SELECT seat FROM members").fetchone()[0], "kp"
            )
            self.assertEqual(
                con.execute("SELECT signature FROM receipts").fetchone()[0], "same"
            )
            room = load_room(con, "room")
            load_map_image(con, room, "scene")
            self.assertEqual(room["scenes"]["items"][0]["image"], "cG5n")
            self.assertEqual(
                load_room(con, "room")["scenes"]["items"][0]["image"],
                "map:existing-image",
            )
            plan = con.execute(
                """EXPLAIN QUERY PLAN SELECT id FROM events
                                   WHERE room=? AND revision>? AND revision<=?""",
                ("room", 5, 7),
            ).fetchone()
            self.assertIn("events_revision", plan["detail"])
        second = self.connect()
        with second.transaction() as con:
            self.assertEqual(dict(load_room(con, "room")), campaign)
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM room_seats").fetchone()[0], 4
            )

    def test_corrupt_legacy_body_rolls_back_all_schema_changes(self):
        room = fixture()
        self.write_legacy_database(
            [
                ("room", room["invite"], 7, 1, encode(room)),
                ("z-broken", "bad-invite", 1, 2, "{bad"),
            ]
        )
        with self.assertRaisesRegex(ValueError, "cannot migrate room z-broken"):
            Database(self.path, pool_size=2)
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(
                con.execute("SELECT body FROM rooms WHERE id='room'").fetchone()[0],
                encode(room),
            )
            self.assertEqual(
                [row[1] for row in con.execute("PRAGMA table_info(rooms)")],
                ["id", "invite", "revision", "updated", "body"],
            )
            self.assertIn(
                "json_extract",
                con.execute(
                    "SELECT sql FROM sqlite_master WHERE name='events_revision'"
                ).fetchone()[0],
            )

    def test_hot_save_avoids_cold_sql_and_retains_section_versions(self):
        db = self.connect(pool_size=2)
        room = fixture()
        room["modules"]["keeper"] = {"kind": "npc", "name": "塔守"}
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])
            cold = [
                tuple(r)
                for r in con.execute(
                    "SELECT section,revision,body FROM room_sections ORDER BY section"
                )
            ]
        statements = []
        with db.transaction(True) as con:
            con._connection.set_trace_callback(statements.append)
            try:
                current = load_room(con, "room")
                self.assertEqual(combat_state(current)["mode"], "combat")
                self.assertEqual(npc_aliases(current), ["塔守"])
                self.assertIn("modules", current)
                current["settings"]["frozen"] = True
                current["seats"]["ai"]["role"] = "assistant"
                save(con, current)
            finally:
                con._connection.set_trace_callback(None)
        self.assertFalse(any("room_sections" in statement for statement in statements))
        with db.transaction() as con:
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute(
                        "SELECT section,revision,body FROM room_sections ORDER BY section"
                    )
                ],
                cold,
            )
            self.assertEqual(
                con.execute(
                    "SELECT role FROM room_seats WHERE room='room' AND seat='ai'"
                ).fetchone()[0],
                "assistant",
            )
            self.assertEqual(load_room(con, "room")["revision"], 8)

    def test_module_changes_refresh_aliases(self):
        db = self.connect()
        room = fixture()
        room["modules"]["keeper"] = {"kind": "npc", "name": "塔守"}
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])
        with db.transaction(True) as con:
            current = load_room(con, "room")
            current["modules"]["keeper"]["name"] = "新塔守"
            current["modules"]["beast"] = {"kind": "monster", "name": "林兽"}
            self.assertEqual(npc_aliases(current), ["新塔守", "林兽"])
            save(con, current)
        with db.transaction(True) as con:
            current = load_room(con, "room")
            self.assertEqual(npc_aliases(current), ["新塔守", "林兽"])
            del current["modules"]["keeper"]
            save(con, current)
        with db.transaction() as con:
            current = load_room(con, "room")
            self.assertEqual(npc_aliases(current), ["林兽"])
            self.assertEqual(npc_aliases(room), ["塔守"])

    def test_cold_cache_reuses_section_across_hot_revisions(self):
        db = self.connect(pool_size=2)
        room = fixture()
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])

        statements = []
        for revision in (7, 8):
            with db.transaction() as con:
                con._connection.set_trace_callback(statements.append)
                try:
                    current = load_room(con, "room")
                    self.assertEqual(current["revision"], revision)
                    self.assertEqual(current["game"]["ledger"], room["game"]["ledger"])
                    current["game"]["ledger"].clear()
                finally:
                    con._connection.set_trace_callback(None)
            with db.transaction(True) as con:
                current = load_room(con, "room")
                current["settings"]["frozen"] = revision == 7
                save(con, current)

        self.assertEqual(
            sum("SELECT body FROM room_sections" in sql for sql in statements), 1
        )

    def test_campaign_cache_is_detached_and_uses_cold_content_and_authority(self):
        db = self.connect(pool_size=2)
        room = fixture()
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])
        builds = []

        def read_projection(con, state, sid="kp"):
            seat = state["seats"][sid]

            def build():
                result = {
                    "game": {"round": state["game"]["round"]},
                    "scenes": state.get("scenes", {}),
                    "seat": seat["id"],
                    "role": seat["role"],
                }
                builds.append(result["role"])
                return result

            return cached_campaign_projection(con, state, seat, build)

        with db.transaction() as con:
            view = read_projection(con, load_room(con, "room"))
            view["game"]["round"] = 999
        with db.transaction(True) as con:
            current = load_room(con, "room")
            current["name"] = "unrelated chat revision"
            save(con, current)
        with db.transaction() as con:
            view = read_projection(con, load_room(con, "room"))
            self.assertEqual(view["game"]["round"], 3)
            self.assertEqual(builds, ["kp"])
            other_seat = read_projection(con, load_room(con, "room"), "ai")
            self.assertEqual(other_seat["seat"], "ai")
        with db.transaction(True) as con:
            current = load_room(con, "room")
            current["seats"]["kp"]["role"] = "observer"
            save(con, current)
        with db.transaction() as con:
            view = read_projection(con, load_room(con, "room"))
            self.assertEqual(view["role"], "observer")
            self.assertEqual(builds, ["kp", "pl", "observer"])
        with self.assertRaisesRegex(ValueError, "abort"):
            with db.transaction(True) as con:
                current = load_room(con, "room")
                current["settings"]["teamHP"] = "exact"
                current["game"]["round"] = 8
                self.assertEqual(read_projection(con, current)["game"]["round"], 8)
                save(con, current)
                raise ValueError("abort")
        with db.transaction() as con:
            current = load_room(con, "room")
            self.assertEqual(read_projection(con, current)["game"]["round"], 3)
            self.assertEqual(builds, ["kp", "pl", "observer", "observer"])
            current["game"]["round"] = 9
            self.assertEqual(read_projection(con, current)["game"]["round"], 9)
        with db.transaction(True) as con:
            current = load_room(con, "room")
            current["scenes"]["items"].append({"id": "next"})
            save(con, current)
        with db.transaction() as con:
            view = read_projection(con, load_room(con, "room"))
            self.assertEqual(view["scenes"]["items"], [{"id": "next"}])
            self.assertEqual(len(builds), 6)

    def test_snapshots_and_detached_sections_across_independent_writers(self):
        db = self.connect(pool_size=2)
        other = self.connect(pool_size=2)
        room = fixture()
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])
        with db.transaction() as old:
            prior = load_room(old, "room")
            with other.transaction(True) as writer:
                new = load_room(writer, "room")
                new["game"]["round"] = 4
                new["modules"]["unknown"]["metadata"][0] = "new"
                new["seats"]["kp"]["permissions"].clear()
                save(writer, new)
            self.assertEqual(prior["revision"], 7)
            self.assertEqual(combat_state(prior)["round"], 3)
            self.assertEqual(prior["game"]["round"], 3)
            self.assertIsNone(prior["modules"]["unknown"]["metadata"][0])
            prior["modules"]["unknown"]["metadata"][0] = "reader mutation"
            prior["seats"]["kp"]["permissions"].append("leak")
            reread = load_room(old, "room")
            self.assertIsNone(reread["modules"]["unknown"]["metadata"][0])
            self.assertEqual(reread["seats"]["kp"]["permissions"], ["combat"])
        with db.transaction() as con:
            current = load_room(con, "room")
            self.assertEqual(current["revision"], 8)
            self.assertEqual(combat_state(current)["round"], 4)
            self.assertEqual(current["game"]["round"], 4)
            self.assertEqual(current["modules"]["unknown"]["metadata"][0], "new")
            self.assertEqual(current["seats"]["kp"]["permissions"], [])
        with self.assertRaisesRegex(RuntimeError, "has ended"):
            current["scenes"]

    def test_rollback_does_not_cache_or_publish_reused_revision(self):
        db = self.connect(pool_size=2)
        room = fixture()
        notifications = []
        db.add_room_listener(lambda rid, rev: notifications.append((rid, rev)))
        with db.transaction(True) as con:
            insert_room(con, room, room["invite"])
        self.assertEqual(notifications, [("room", 7)])
        with self.assertRaisesRegex(ValueError, "abort fixture"):
            with db.transaction(True) as con:
                current = load_room(con, "room")
                current["name"] = "aborted"
                current["game"]["round"] = 90
                save(con, current)
                uncommitted = load_room(con, "room")
                self.assertEqual(uncommitted["revision"], 8)
                self.assertEqual(uncommitted["game"]["round"], 90)
                after_commit(con, lambda: notifications.append("unexpected"))
                raise ValueError("abort fixture")
        self.assertEqual(notifications, [("room", 7)])
        with db.transaction(True) as con:
            current = load_room(con, "room")
            current["name"] = "committed"
            current["game"]["round"] = 4
            save(con, current, notify=False)
            after_commit(con, lambda: notifications.append("explicit"))
        with db.transaction() as con:
            current = load_room(con, "room")
            self.assertEqual(current["revision"], 8)
            self.assertEqual(current["name"], "committed")
            self.assertEqual(current["game"]["round"], 4)
        self.assertEqual(notifications, [("room", 7), "explicit"])

    def test_reuses_read_and_write_connections_and_extracts_maps(self):
        db = self.connect(pool_size=2)
        room = fixture()
        with db.transaction(True) as con:
            writer = con._connection
            insert_room(con, room, room["invite"])
        with db.transaction() as con:
            reader = con._connection
            self.assertIsNot(reader, writer)
            self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("DELETE FROM rooms")
        with db.transaction() as con:
            self.assertIs(con._connection, reader)
        image = b"fixture-map"
        key = hashlib.sha256(image).hexdigest()
        with db.transaction(True) as con:
            self.assertIs(con._connection, writer)
            current = load_room(con, "room")
            current["scenes"]["items"].append(
                {"id": "new-scene", "image": base64.b64encode(image).decode()}
            )
            save(con, current)
        with db.transaction() as con:
            current = load_room(con, "room")
            self.assertEqual(current["scenes"]["items"][0]["image"], "map:" + key)
            self.assertEqual(
                con.execute("SELECT body FROM map_assets").fetchone()[0], image
            )
        db.close()
        with self.assertRaisesRegex(RuntimeError, "storage is closed"):
            with db.transaction():
                self.fail("closed database opened a connection")
        for con in (reader, writer):
            with self.assertRaises(sqlite3.ProgrammingError):
                con.execute("SELECT 1")

    def test_bound_runtime_cannot_be_replaced_or_overridden(self):
        db = self.connect(pool_size=2)
        original, other = RoomRuntime(), RoomRuntime()
        db.bind_runtime(original)
        db.bind_runtime(original)
        with self.assertRaisesRegex(RuntimeError, "different room runtime"):
            db.bind_runtime(other)
        with self.assertRaisesRegex(RuntimeError, "different room runtime"):
            with db.transaction(runtime=other):
                self.fail("different runtime was admitted")
        with db.transaction() as con:
            con.runtime.seen("room", "kp")
        with db.transaction() as con:
            self.assertTrue(con.runtime.recently_seen("room", "kp"))

    def test_v1_to_v2_upgrade_adds_character_library_without_advancing_rooms_and_existing_only_blocks(self):
        # Construct a v1 database by opening fresh then downgrading user_version to 1 and dropping v2 tables.
        initial = self.connect()
        room = fixture()
        with initial.transaction(True) as con:
            insert_room(con, room, room["invite"])
            con.execute("DROP TABLE character_cards")
            con.execute("DROP TABLE character_card_creations")
            con.execute("PRAGMA user_version=1")
        initial.close()

        # existing_only=True must reject an un-upgraded v1 database without modifying it.
        before_bytes = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "数据库版本不匹配"):
            Database(self.path, existing_only=True)
        self.assertEqual(self.path.read_bytes(), before_bytes)

        # Normal open upgrades v1 -> v2 atomically without bumping room revision.
        upgraded = self.connect()
        with upgraded.transaction() as con:
            self.assertEqual(
                con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(dict(load_room(con, "room")), room)
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue(
                {"character_cards", "character_card_creations"}.issubset(tables)
            )
            indexes = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            self.assertIn("character_cards_owner_updated", indexes)
        # existing_only=True now succeeds cleanly.
        readonly = Database(self.path, existing_only=True)
        self.addCleanup(readonly.close)
        with readonly.transaction() as con:
            self.assertEqual(
                con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )

    def test_v2_to_v3_upgrade_adds_media_tables_and_columns_without_advancing_rooms_and_existing_only_blocks(
        self,
    ):
        # Construct a genuine v2 database: no avatar_id on users/agent_accounts, no v3 media tables.
        initial = self.connect()
        room = fixture()
        room["game"]["cards"] = {"guide": {"id": "guide", "name": "旧向导", "npc": True}}
        with initial.transaction(True) as con:
            insert_room(con, room, room["invite"])
            # The previous release cached no NPC identities in its hot summary.
            con.execute("UPDATE rooms SET combat=json_remove(combat, '$.npcCards')")
            for table in (
                "room_attachments",
                "avatar_assets",
                "room_avatar_refs",
                "background_assets",
                "room_backgrounds",
            ):
                con.execute(f"DROP TABLE {table}")
            # Recreate users & agent_accounts without avatar_id to match true v2 schema.
            con.execute(
                """CREATE TABLE users_v2(
                     id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE,
                     salt BLOB, password BLOB,
                     site_role TEXT NOT NULL DEFAULT 'member' CHECK(site_role IN ('member','admin')),
                     disabled INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1)),
                     reset_required INTEGER NOT NULL DEFAULT 0 CHECK(reset_required IN (0,1))
                   )"""
            )
            con.execute("DROP TABLE users")
            con.execute("ALTER TABLE users_v2 RENAME TO users")
            con.execute(
                """CREATE TABLE agent_accounts_v2(
                     id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                     persona TEXT NOT NULL, active_room TEXT,
                     generation INTEGER NOT NULL DEFAULT 0, token_hash TEXT UNIQUE
                   )"""
            )
            con.execute("DROP TABLE agent_accounts")
            con.execute("ALTER TABLE agent_accounts_v2 RENAME TO agent_accounts")
            con.execute("PRAGMA user_version=2")
        initial.close()

        # existing_only=True must reject an un-upgraded v2 database without modifying a byte.
        before_bytes = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "数据库版本不匹配"):
            Database(self.path, existing_only=True)
        self.assertEqual(self.path.read_bytes(), before_bytes)

        # Normal open upgrades v2 -> v3 cleanly without bumping room revision.
        upgraded = self.connect()
        with upgraded.transaction() as con:
            state = load_room(con, "room")
            self.assertEqual(combat_state(state)["npcCards"]["guide"]["name"], "旧向导")
            self.assertEqual(state["revision"], room["revision"])
            self.assertEqual(
                con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(dict(load_room(con, "room")), room)
            for table in ("users", "agent_accounts"):
                cols = {c["name"] for c in con.execute(f"PRAGMA table_info({table})")}
                self.assertIn("avatar_id", cols)
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue(
                {
                    "room_attachments",
                    "avatar_assets",
                    "room_avatar_refs",
                    "background_assets",
                    "room_backgrounds",
                }.issubset(tables)
            )
            indexes = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            self.assertTrue(
                {
                    "room_attachments_event",
                    "room_attachments_staged",
                    "room_attachments_req",
                    "avatar_assets_owner",
                    "avatar_assets_room",
                    "room_avatar_refs_avatar",
                    "background_assets_room_owner",
                    "room_backgrounds_user",
                }.issubset(indexes)
            )
        readonly = Database(self.path, existing_only=True)
        self.addCleanup(readonly.close)
        with readonly.transaction() as con:
            self.assertEqual(
                con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION
            )


class RoomTransactionAdapterTests(unittest.TestCase):
    def test_room_workflows_use_public_transaction_methods(self):
        class MemoryTransaction:
            def __init__(self):
                self.rooms = {}
                self.members = []
                self.callbacks = []

            def execute(self, query, parameters):
                if query != "INSERT INTO members VALUES(?,?,?)":
                    raise AssertionError(query)
                self.members.append(parameters)

            def load_room(self, rid):
                return deepcopy(self.rooms[rid])

            def insert_room(self, room, invite):
                self.rooms[room["id"]] = deepcopy(room)

            def save_room(self, room, *, notify=True):
                if notify:
                    raise AssertionError("notify=False was not forwarded")
                room["revision"] += 1
                self.rooms[room["id"]] = deepcopy(room)

            def event_rows(self, rid, since=None, through=None, start_id=0):
                return iter(())

            def after_commit(self, callback):
                self.callbacks.append(callback)

        @contextmanager
        def transaction():
            unit = MemoryTransaction()
            yield unit
            for callback in unit.callbacks:
                callback()

        published = []
        with transaction() as unit:
            rid = create(unit, {"id": "owner", "name": "Owner"}, {"name": "Alternate"})[
                "id"
            ]
            current = load_room(unit, rid)
            self.assertEqual(unit.members[0][:2], (rid, "owner"))
            current["name"] = "Saved name"
            save(unit, current, notify=False)
            self.assertEqual(load_room(unit, rid)["revision"], 2)
            self.assertEqual(load_room(unit, rid)["name"], "Saved name")
            self.assertEqual(list(unit.event_rows(rid, since=1, through=2)), [])
            view = cached_campaign_projection(unit, current, {}, lambda: {"scenes": []})
            self.assertEqual(view, {"scenes": []})
            after_commit(unit, lambda: published.append(rid))
            self.assertEqual(published, [])
        self.assertEqual(published, [rid])
