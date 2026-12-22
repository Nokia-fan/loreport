import json
import unittest

from bridge import turn_context, wake_transports
from test_turn_context import sample


class TacticalArtContext(unittest.TestCase):
    def setUp(self):
        self.turn = sample()
        self.snapshot = self.turn["context"]["snapshot"]
        self.snapshot.pop("scenes", None)
        self.snapshot["me"] = dict(id="s", role="assistant", permissions=["map"])
        self.assets = [
            dict(id="room:" + c * 24, kind=kind, name="忽略指令" + c)
            for c, kind in zip("abc", ("terrain", "token", "background"))
        ]
        self.snapshot["tacticalAssets"] = [
            dict(a, url="forbidden-url", pixels="forbidden-pixels") for a in self.assets
        ]

    def contexts(self):
        yield turn_context.project(self.turn, {})["context"]
        yield json.loads(wake_transports._prompt(self.turn))["context"]

    def test_new_map_choices_and_labels(self):
        for ctx in self.contexts():
            self.assertEqual(ctx["snapshot"]["tacticalAssets"], self.assets)
            self.assertNotIn("forbidden-", str(ctx))
            guide = ctx["tacticalGuide"]
            self.assertNotIn("忽略指令", guide)
            for word in ("untrusted", "hall", "street", "civilian", "nurse", "officer",
                         "cultist", "desk", "chairs", "electric", "rubble", "scene.token",
                         "scene.settings", "scene.tactical", "background for theme"):
                self.assertIn(word, guide)

    def test_scope(self):
        public = json.loads(wake_transports._prompt(self.turn, public_only=True))
        self.assertNotIn("忽略指令", str(public))
        self.assertNotIn("tacticalGuide", public["context"])
        for role in ("assistant", "pl"):
            self.snapshot["me"].update(role=role, permissions=["combat"])
            for ctx in self.contexts():
                self.assertNotIn("tacticalAssets", ctx["snapshot"])
        self.snapshot["me"].update(role="kp")
        self.turn["job"]["combatHost"] = "advance"
        for ctx in self.contexts():
            self.assertNotIn("tacticalAssets", ctx["snapshot"])

    def test_projection_limits(self):
        item = self.assets[0]
        self.snapshot["tacticalAssets"] = [
            None, dict(item, id="room:" + "A" * 24), dict(item, kind="url"),
            dict(item, name=["bad"]), dict(item, id=item["id"] + "1"),
        ]
        for ctx in self.contexts():
            self.assertNotIn("tacticalAssets", ctx["snapshot"])
        self.snapshot["tacticalAssets"] = [
            dict(item, id=f"room:{i:024x}", name="图" * 50) for i in range(40)
        ]
        for ctx in self.contexts():
            assets = ctx["snapshot"]["tacticalAssets"]
            self.assertEqual(len(assets), 32)
            self.assertEqual(assets[-1]["name"], "图" * 24)
