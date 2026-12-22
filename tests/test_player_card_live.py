"""Player card visibility through the real loopback bridge and file exchange."""

import json
import unittest

import test_bridge_live as live
from bridge import wake_transports
from bridge.client import FileAdapter, process_once
from integrations import mcp_stdio


class PlayerCardLiveTests(unittest.TestCase):
    human = live.LiveBridgeTests.human
    wake = live.LiveBridgeTests.wake

    def setUp(self):
        live.LiveBridgeTests.setUp(self)
        self.adapter = FileAdapter(self.root / "exchange", strict_access=True)
        self.human("room.settings", {"cardApproval": False})
        self.human("game.card_create", {"seat": self.seat, "id": self.seat, "name": "水手"})
        self.human("game.card_create", {"name": "船长"})
        self.human("game.import", {"text": "秘密：船长私藏的航图"})
        self.event = self.human("chat.send", {"channel": "ic", "text": "准备出航"})["id"]

    def sync(self):
        process_once(self.server, self.memory, self.adapter, self.owner["id"], self.policy)

    def start(self, *sections):
        job = self.wake()
        for index, section in enumerate(sections):
            self.server.action("game.import", {"text": section}, f"import-{index}", job=job["id"])
        self.sync()
        self.before = {e["id"] for e in self.server.state()["view"]["events"]}
        return self.turn()

    def turn(self):
        wake = mcp_stdio.next_wake(self.adapter.root)
        prompt = json.loads(wake_transports._prompt(wake))
        turn = mcp_stdio.tool(self.adapter.root, "next_turn", {})
        self.assertEqual(wake["key"], turn["key"])
        for view in (prompt, turn):
            self.assertNotIn("船长私藏的航图", json.dumps(view, ensure_ascii=False))
        return prompt, turn

    def query(self, turn, data):
        mcp_stdio.tool(
            self.adapter.root,
            "reply",
            {
                "key": turn["key"],
                "text": "查阅中",
                "continue": True,
                "memory": {"campaign": [{"event": self.event, "text": "禁止保存"}]},
                "intents": [
                    {"op": "card.query", "data": data},
                    {"op": "chat.send", "data": {"channel": "ic", "text": "禁止发送"}},
                    {"op": "game.roll", "data": {"expression": "1d6"}},
                    {"op": "game.next", "data": {}},
                ],
            },
        )
        self.sync()
        self.sync()
        prompt, follow = self.turn()
        receipt = follow["job"]["action_receipts"][0]
        codex = prompt["job"]["action_receipts"][0]
        self.assertEqual(codex["op"], "card.query")
        self.assertEqual(codex["ok"], receipt["ok"])
        self.assertEqual(codex.get("result"), receipt.get("result"))
        return follow, receipt

    def finish(self, turn):
        mcp_stdio.tool(self.adapter.root, "reply", {"key": turn["key"], "text": "起锚。"})
        self.sync()
        view = self.server.state()["view"]
        sent = [e["text"] for e in view["events"] if e["seat"] == self.seat and e["id"] not in self.before]
        self.assertEqual(sent, ["起锚。"])
        self.assertEqual(view["game"]["rolls"], [])
        self.assertEqual(self.memory.context()["campaign"]["facts"], [])

    def test_imported_archive_reaches_codex_and_default_mcp(self):
        views = self.start("背景：" + "海" * 3000 + "旧港的铜铃")
        for name, view in zip(("Codex", "MCP"), views):
            with self.subTest(view=name):
                self.assertIn("旧港的铜铃", json.dumps(view["context"], ensure_ascii=False))

    def test_search_read_then_reply_is_private(self):
        prompt, turn = self.start(
            "背景：" + "海" * 19000, "法术：" + "风" * 19000, "秘密：" + "潮" * 19000 + "尾部标记：蓝灯"
        )
        for view in (prompt, turn):
            self.assertIn("archiveIncomplete", json.dumps(view["context"]))
            self.assertNotIn("尾部标记", json.dumps(view["context"], ensure_ascii=False))
        turn, search = self.query(turn, {"op": "search", "card": self.seat, "q": "尾部标记"})
        hit = search["result"]["items"][0]
        turn, read = self.query(
            turn, {"op": "read", "card": self.seat, "section": hit["section"], "offset": hit["offset"]}
        )
        self.assertIn("尾部标记：蓝灯", read["result"]["text"])
        self.assertEqual(turn["context"]["previousPlayerReceipts"][0]["result"], search["result"])
        self.finish(turn)

    def test_cannot_query_another_seat(self):
        _, turn = self.start("背景：水手")
        turn, receipt = self.query(turn, {"op": "search", "card": self.kp, "q": "船长"})
        self.assertFalse(receipt["ok"])
        self.finish(turn)

    def test_edit_then_delete_rotates_private_turn_and_rejects_late_reply(self):
        _, turn = self.start("背景：褪色暗号")
        turn, read = self.query(turn, {"op": "read", "card": self.seat, "section": "背景"})
        self.assertIn("褪色暗号", read["result"]["text"])
        self.human(
            "game.change",
            {
                "card": self.seat,
                "change": {
                    "kind": "archive",
                    "key": "背景",
                    "value": "新暗号",
                },
            },
        )
        self.assertIsNone(mcp_stdio.next_wake(self.adapter.root))
        with self.assertRaises(ValueError):
            mcp_stdio.tool(self.adapter.root, "reply", {"key": turn["key"], "text": "旧版"})
        self.sync()
        prompt, updated = self.turn()
        self.assertNotEqual(turn["key"], updated["key"])
        self.assertFalse((self.adapter.root / ".authority" / (turn["key"] + ".json")).exists())
        self.assertEqual(updated["job"]["step"], 1)
        for material in (updated, prompt):
            self.assertFalse(material["job"]["action_receipts"][0]["ok"])
            self.assertNotIn("褪色暗号", json.dumps(material, ensure_ascii=False))
            self.assertIn("新暗号", json.dumps(material, ensure_ascii=False))
        self.human("game.card_delete", {"card": self.seat})
        self.assertIsNone(mcp_stdio.next_wake(self.adapter.root))
        self.sync()
        prompt, after = self.turn()
        self.assertNotEqual(updated["key"], after["key"])
        self.assertNotIn("新暗号", json.dumps([after, prompt], ensure_ascii=False))
        self.finish(after)

    def test_roll_before_read_survives_without_replay(self):
        _, turn = self.start("背景：旗语")
        mcp_stdio.tool(
            self.adapter.root,
            "reply",
            {
                "key": turn["key"],
                "text": "先投一次",
                "continue": True,
                "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
            },
        )
        self.sync()
        self.sync()
        _, rolled = self.turn()
        roll_id = rolled["job"]["action_receipts"][0]["result"]["id"]
        final, _ = self.query(rolled, {"op": "read", "card": self.seat, "section": "背景"})
        for view in self.turn():
            (receipt,) = view["context"]["previousPlayerReceipts"]
            self.assertEqual(receipt["op"], "game.roll")
            self.assertEqual(receipt["result"]["id"], roll_id)
        mcp_stdio.tool(self.adapter.root, "reply", {"key": final["key"], "text": "完成。"})
        self.sync()
        self.assertEqual([r["id"] for r in self.server.state()["view"]["game"]["rolls"]], [roll_id])
