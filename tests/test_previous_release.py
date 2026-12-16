"""Optional live upgrade check. Point BYOH_PREVIOUS_SOURCE at a trusted prior checkout."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from test_room import Player
from server import make_server
from storage import uid


PREVIOUS = os.environ.get("BYOH_PREVIOUS_SOURCE")
PREVIOUS_SERVER = """
from pathlib import Path
import sys
from threading import Thread
from server import agent_download, make_server

db, bundle = map(Path, sys.argv[1:])
bundle.write_bytes(agent_download()[0])
with make_server("127.0.0.1", 0, db) as site:
    listener = Thread(target=site.serve_forever)
    listener.start()
    print(site.server_port, flush=True)
    try:
        sys.stdin.readline()
    finally:
        site.shutdown()
        listener.join()
"""


@unittest.skipUnless(PREVIOUS, "set BYOH_PREVIOUS_SOURCE to a trusted previous release")
class PreviousReleaseTests(unittest.TestCase):
    def test_actual_database_and_downloaded_bridge_across_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "old.sqlite3"
            bundle = Path(tmp) / "previous.pyz"
            # The previous server, DB and profile are completely isolated from existing rooms.
            with subprocess.Popen(
                [sys.executable, "-c", PREVIOUS_SERVER, str(db), str(bundle)],
                cwd=PREVIOUS,
                env=dict(os.environ, HOME=tmp, USERPROFILE=tmp),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            ) as process:
                try:
                    port = int(process.stdout.readline())
                    old = f"http://127.0.0.1:{port}"
                    keeper, player = Player(old), Player(old)
                    for client, name in [
                        (keeper, "Old keeper"),
                        (player, "Old player"),
                    ]:
                        client.api(
                            "/api/register",
                            {"name": name, "password": "synthetic-password-123"},
                        )
                    rid = keeper.api("/api/rooms", {"name": "Previous release"})["id"]
                    path = f"/api/rooms/{rid}"
                    player.api("/api/join", {"invite": keeper.api(path)["invite"]})
                    player.action(
                        rid, "game.card_create", {"name": "Original investigator"}
                    )
                    keeper.action(
                        rid,
                        "module.save",
                        {"kind": "module", "name": "Envelope", "text": "GM only"},
                    )
                    scene = keeper.action(
                        rid, "scene.create", {"name": "Noticeboard", "kind": "board"}
                    )["id"]
                    keeper.action(
                        rid,
                        "scene.node",
                        {
                            "scene": scene,
                            "kind": "clue",
                            "title": "Red door",
                            "visibility": "all",
                        },
                    )
                    request = uid()
                    payload = {"channel": "ic", "text": "Original clue"}
                    event = player.action(rid, "chat.send", payload, request)
                    keeper.action(
                        rid,
                        "timeline.edit",
                        {"event": event["id"], "text": "Corrected clue"},
                    )
                    old_view = [client.api(path) for client in (keeper, player)]
                    exports = [
                        player.api(path + "/export?mode=" + mode)
                        for mode in ("full", "story")
                    ]
                finally:
                    process.communicate("\n", timeout=15)
                self.assertEqual(process.returncode, 0)
            with make_server("127.0.0.1", 0, db) as site:
                loop = Thread(target=site.serve_forever)
                loop.start()
                try:
                    keeper.base = player.base = f"http://127.0.0.1:{site.server_port}"
                    # The v3 media projection is additive. Check the exact defaults
                    # as well as every field returned by the previous release.
                    for view in old_view:
                        for member in [view["me"], *view["seats"]]:
                            member.setdefault("avatar", None)
                            member.setdefault("avatarId", None)
                        view.setdefault("npcIdentities", [])
                        view.setdefault("desktopBackground", {
                            "effective": {"url": None, "source": "default", "assetId": None},
                            "personal": {"mode": "inherit", "url": None, "assetId": None},
                            "shared": {"url": None, "assetId": None},
                            "canManageShared": view["me"]["role"] == "kp",
                        })
                    self.assertEqual(
                        [client.api(path) for client in (keeper, player)], old_view
                    )
                    self.assertEqual(
                        [
                            player.api(path + "/export?mode=" + mode)
                            for mode in ("full", "story")
                        ],
                        exports,
                    )
                    self.assertEqual(
                        player.action(rid, "chat.send", payload, request), event
                    )
                    self.assertEqual(
                        player.api(path)["revision"], old_view[1]["revision"]
                    )
                    player.action(
                        rid,
                        "chat.send",
                        {"channel": "ic", "text": "Post-upgrade event"},
                    )
                    newest = player.api(path)["events"][-1]
                    self.assertGreater(newest["id"], event["id"])
                    self.assertEqual(newest["text"], "Post-upgrade event")
                finally:
                    site.shutdown()
                    loop.join()
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchall(), [("ok",)]
                )
                self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])

            # Exercise the actual previous bundle against this release. This scenario pairs a
            # real worker, moves rooms, sends replies, reloads memory, and drops stale work.
            from test_portable_bridge import PortableBridgeTests

            case = PortableBridgeTests()
            self.addCleanup(case.doCleanups)
            case.setUp()
            Path(case.command[1]).write_bytes(bundle.read_bytes())
            case.test_downloaded_worker_one_stdio_session_for_legacy_room_second_room_and_lounge()
