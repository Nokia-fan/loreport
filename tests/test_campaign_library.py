"""Campaign library security and integration checks using isolated databases."""

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

import library_ingest
from storage import Database, SCHEMA_VERSION, uid
from test_library_ingest import archive, encoded, file
import test_room
from test_room import Player


class CampaignLibraryTests(unittest.TestCase):
    def setUp(self):
        test_room.LiveRoom.setUp(self)
        self.route = self.path + "/library"

    def denied(self, status, player, path, body=None):
        with self.assertRaises(HTTPError) as exc:
            player.api(path, body)
        self.assertEqual(exc.exception.code, status)

    def upload(self, *items, version="0"):
        return self.kp.api(self.route + "/import", {"version": version, "files": list(items)})

    def update(self, inventory, index=0, **changes):
        row = inventory["files"][index]
        data = {k: row[k] for k in ("id", "kind", "summary", "pinned", "current")}
        return self.kp.api(self.route + "/update", dict(data, version=inventory["version"], **changes))

    def test_import_atomic_path_conflicts_and_stale_write(self):
        valid = file("港口/传闻.md")
        for invalid in (
            {"files": [valid, file("bad.exe")]},
            {"zip": encoded(archive(("a.txt", b"ok"), ("../x.txt", b"no")))},
        ):
            self.denied(400, self.kp, self.route + "/import", dict(invalid, version="0"))
        self.assertFalse(self.kp.api(self.route)["files"])
        inventory = self.upload(valid)
        self.denied(
            400,
            self.kp,
            self.route + "/import",
            {
                "version": inventory["version"],
                "files": [file("港口/传闻.MD"), file("额外.md")],
            },
        )
        self.denied(409, self.kp, self.route + "/import", {"version": "0", "files": [file()]})
        self.assertEqual(self.kp.api(self.route), inventory)

    def test_same_owner_distinct_rooms_and_denied_preview(self):
        inventory = self.upload(file("设定.md", b"campaign-one-only"))
        fid = inventory["files"][0]["id"]
        other = self.kp.api("/api/rooms", {"name": "新战役"})["id"]
        path = "/api/rooms/" + other + "/library"
        other_docs = self.kp.api(path + "/import", {"version": "0", "files": [file("设定.md", b"second")]})
        self.assertEqual(self.kp.api(path + "/query", {"op": "search", "q": "campaign-one"})["items"], [])
        self.denied(404, self.kp, path + "/query", {"op": "read", "id": fid})
        self.denied(404, self.kp, path + "/delete", {"version": other_docs["version"], "id": fid})
        self.assertNotIn("library", self.view(self.pl))
        self.assertNotIn("campaign-one-only", json.dumps(self.view(self.kp)))
        self.denied(401, Player(self.kp.base), self.route)
        self.denied(403, self.pl, self.route)
        for action in ("import", "delete", "query", "update"):
            self.denied(
                403, self.pl, self.route + "/" + action, {"version": inventory["version"], "id": fid}
            )
        self.assertEqual(self.kp.api(self.route), inventory)

    def test_denied_upload_never_reads_json(self):
        with patch("server.Handler.body") as read_body:
            for player, status in ((Player(self.kp.base), 401), (self.pl, 403)):
                self.denied(status, player, self.route + "/import", {"files": [file()]})
            read_body.assert_not_called()

    def test_assistant_revoked_during_validation(self):
        seat = self.view(self.pl)["me"]["id"]
        self.kp.action(
            self.room, "seat.update", {"seat": seat, "role": "assistant", "permissions": ["modules"]}
        )
        self.assertEqual(self.pl.api(self.route)["files"], [])
        parse = library_ingest.parse_upload

        def revoke(data):
            self.kp.action(self.room, "seat.update", {"seat": seat, "permissions": []})
            return parse(data)

        with patch.object(library_ingest, "parse_upload", revoke):
            self.denied(403, self.pl, self.route + "/import", {"version": "0", "files": [file()]})
        self.assertEqual(self.kp.api(self.route)["files"], [])
        self.kp.action(self.room, "room.archive", {"archived": True})
        self.denied(403, self.kp, self.route)

    def test_search_and_read_cursors_keep_unicode_and_literal_hits(self):
        original = ("🌊" * 9000 + "秘密[1].*\n") + "深海abc" * 75
        doc = self.upload(file("世界/设定.md", original.encode()))["files"][0]

        def query(**data):
            return self.kp.api(self.route + "/query", data)

        self.assertEqual(query(op="search", q="[1].*")["items"][0]["offset"], 9002)
        hits, offset = [], 0
        while offset is not None:
            page = query(op="search", q="深海", offset=offset)
            hits.extend(hit["offset"] for hit in page["items"])
            offset = page["next"]
        self.assertEqual(len(set(hits)), 75)
        text, offset = "", 0
        while offset is not None:
            page = query(op="read", id=doc["id"], offset=offset)
            text += page["text"]
            self.assertLessEqual(
                len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()), 12000
            )
            offset = page["next"]
        self.assertEqual(text, original)
        for key, value in (("limit", -1), ("offset", True), ("room", self.room), ("path", "x")):
            self.denied(400, self.kp, self.route + "/query", {"op": "read", "id": doc["id"], key: value})

    def test_versioned_writes_consistent_current_and_pinned(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(self.upload, file(f"{i}.txt")) for i in range(2)]
        self.assertEqual(sorted(t.exception().code if t.exception() else 200 for t in tasks), [200, 409])
        inventory = self.kp.api(self.route)
        inventory = self.upload(*(file(f"章{i}.md") for i in range(4)), version=inventory["version"])
        for i in range(4):
            inventory = self.update(inventory, i, pinned=True, current=True, kind="chapter", summary="新章")
        self.assertEqual(sum(f["pinned"] for f in inventory["files"]), 4)
        self.assertEqual(sum(f["current"] for f in inventory["files"]), 1)
        with self.assertRaises(HTTPError) as exc:
            self.update(inventory, 4, pinned=True)
        self.assertEqual(exc.exception.code, 400)
        self.assertEqual(self.kp.api(self.route), inventory)

    def test_list_and_quota(self):
        inventory = self.upload(*(file(f"线索/{i}.md") for i in range(256)))
        self.denied(
            400, self.kp, self.route + "/import", {"version": inventory["version"], "files": [file()]}
        )
        ids, offset = [], 0
        while offset is not None:
            page = self.kp.api(self.route + "/query", {"op": "list", "offset": offset})
            ids.extend(i["id"] for i in page["items"])
            offset = page["next"]
        self.assertEqual(ids, [i["id"] for i in inventory["files"]])


class UpgradeTests(unittest.TestCase):
    def test_v4_to_v5_reopens_with_existing_campaign(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            db = Database(path)
            try:
                with db.transaction(True) as con:
                    import room

                    rid = room.create(con, {"id": uid(), "name": "主持"}, {"name": "风暴"})["id"]
            finally:
                db.close()
            with sqlite3.connect(path) as con:
                before = con.execute("SELECT body,revision FROM rooms WHERE id=?", (rid,)).fetchone()
                con.executescript("DROP TABLE campaign_documents; PRAGMA user_version=4;")
            con.close()
            for _ in range(2):
                db = Database(path)
                try:
                    with db.transaction() as con:
                        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                        self.assertEqual(
                            tuple(
                                con.execute("SELECT body,revision FROM rooms WHERE id=?", (rid,)).fetchone()
                            ),
                            before,
                        )
                        self.assertEqual(
                            con.execute("SELECT count(*) FROM campaign_documents").fetchone()[0], 0
                        )
                        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    db.close()
