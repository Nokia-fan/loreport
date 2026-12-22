"""Native battle maps. No external models or persistent accounts."""

import copy
import io
import json
import re
import unittest
from pathlib import Path
from urllib.error import HTTPError

from PIL import Image

import game
import scenes
import tactical
from bridge import turn_context, wake_transports
from storage import uid


def example(name):
    path = Path(__file__).resolve().parents[1] / "web/v3/media/tactical" / f"{name}.json"
    return json.loads(path.read_text("utf-8"))


class TacticalTests(unittest.TestCase):
    def setUp(self):
        self.kp = {"id": "gm", "role": "kp", "kind": "human"}
        self.pl = {"id": "p", "role": "pl", "kind": "human"}
        self.other = {"id": "q", "role": "pl", "kind": "human"}
        self.mapper = {"id": "map", "role": "assistant", "permissions": ["map"]}
        self.room = {
            "seats": {s["id"]: s for s in (self.kp, self.pl, self.other, self.mapper)},
            "settings": {},
        }
        self.events = []

    def emit(self, text, audience=None):
        self.events.append((text, audience))

    def act(self, who, op, **data):
        apply = game.apply if op.startswith("game.") else scenes.apply
        return apply(self.room, who, op, data, self.emit)

    def create(self, **extra):
        data = dict(version=1, name="渡口", activate=True, rows=["...."] * 4, fog=False)
        sid = self.act(self.kp, "scene.tactical", **{**data, **extra})["id"]
        self.map = {"scene": sid}
        return sid

    def view(self, who=None):
        return scenes.project(self.room, who or self.kp)["items"][-1]

    def test_examples_and_native_maps(self):
        for name in ("harbor", "marsh", "keep"):
            sid = self.create(**example(name))
            view = self.view()
            self.assertEqual(view["kind"], "map")
            self.assertEqual(view["tactical"]["rows"], example(name)["rows"])
            self.assertEqual(view["tokens"][-1]["size"], 1 if name == "keep" else 2)
            self.assertEqual(view["id"], sid)
        with self.assertRaisesRegex(ValueError, "scene.tactical"):
            self.act(self.kp, "scene.create", name="错误建图", kind="map", rows=["..", ".."])
        self.assertEqual(len(self.room["scenes"]["items"]), 3)
        original = self.act(self.kp, "scene.create", name="旧地图", kind="map")
        self.assertNotIn("tactical", self.view())
        self.assertEqual(scenes.project(self.room, self.kp)["active"], sid)
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.settings", scene=original["id"], tiles={"B3": "#"})

    def test_published_examples_work_in_order(self):
        docs = Path(__file__).resolve().parents[1] / "docs"
        text = (docs / "tactical-maps.md").read_text("utf-8")
        blocks = [json.loads(raw) for raw in re.findall(r"```json\n(.*?)\n```", text, re.S)]
        create, linked, bind, move, receipt, edit, shot = blocks
        self.act(self.kp, "game.unit", name="弓手", id="hunter", seat="p")
        sid = self.act(self.kp, create["op"], **create["data"])["id"]
        actor = self.view()["tokens"][0]
        self.assertEqual(actor["at"], linked["at"])
        refs = {"SCENE_ID": sid, "TOKEN_ID": actor["id"], "UNIT_ID": "hunter", "SEAT_ID": "p"}

        def run(who, intent):
            data = {k: refs.get(v, v) if isinstance(v, str) else v for k, v in intent["data"].items()}
            return self.act(who, intent["op"], **data)

        run(self.kp, bind)
        self.assertEqual(run(self.pl, move), receipt)
        run(self.kp, edit)
        self.assertEqual(self.view()["tactical"]["rows"][3][4], "!")
        refs["OTHER_TOKEN_ID"] = self.view()["tokens"][-1]["id"]
        cue = shot["data"]["tactical"]
        scene, effect = scenes.prepare_effect(
            self.room, self.pl, {k: refs.get(v, v) for k, v in cue.items()}, False)
        self.assertEqual(scene["id"], sid)
        self.assertEqual(effect["to"], "F2")
        schema = json.loads((docs / "tactical-map.schema.json").read_text("utf-8"))
        self.assertEqual(set(schema["properties"]), tactical.MAP_FIELDS)
        fields = schema["$defs"]["token"]["properties"]
        self.assertEqual(set(fields), tactical.TOKEN_FIELDS)
        self.assertEqual(fields["art"]["oneOf"][0]["enum"], list(tactical.ART))
        self.assertEqual(schema["properties"]["theme"]["oneOf"][0]["enum"], list(tactical.THEMES))
        entry = schema["properties"]["legend"]["additionalProperties"]["properties"]["art"]
        self.assertEqual(entry["oneOf"][0]["enum"], list(tactical.PROPS))
        for definition in (fields["art"], schema["properties"]["theme"], entry):
            self.assertEqual(definition["oneOf"][1], {"$ref": "#/$defs/roomAsset"})

    def test_art_examples_keep_rendering_independent_from_rules(self):
        kinds = set()
        figures = set()
        for name in ("hall", "street"):
            spec = example(name)
            self.create(**spec)
            board = self.view(self.pl)["tactical"]
            self.assertEqual(board["theme"], name)
            self.assertEqual(board["legend"], spec["legend"])
            for y, row in enumerate(board["rows"]):
                for x, symbol in enumerate(row):
                    if symbol in board["legend"]:
                        entry = board["legend"][symbol]
                        self.assertEqual(tactical.kind(board, (x, y)), entry["kind"])
                        kinds.add(entry["art"])
            figures.update(t["art"] for t in self.view(self.pl)["tokens"])
        self.assertEqual(kinds, set(tactical.PROPS))
        self.assertTrue({"civilian", "nurse", "officer", "cultist"} <= figures)
        root = Path(__file__).resolve().parents[1] / "web/v3/media/tactical"
        for key in kinds | {"hall", "street", "civilian", "nurse", "officer", "cultist"}:
            with Image.open(root / (key + ".webp")) as image:
                self.assertEqual(image.format, "WEBP")
                image.load()
                if key not in ("hall", "street"):
                    self.assertEqual(image.getchannel("A").getextrema(), (0, 255))

    def test_invalid_specs_atomic_and_permissions(self):
        sid = self.create()
        before = copy.deepcopy(self.room)
        actor = {"name": "卫兵", "at": "A1", "size": 2}
        for change in [
            {"name": ""}, {"version": 2}, {"version": True}, {"activate": "true"},
            {"rows": ["..", "."]}, {"rows": [True, True]}, {"rows": [".."] * 25},
            {"rows": ["??", ".."]}, {"rows": ["Z.", ".."]}, {"url": "file:///tmp"},
            {"legend": {"#": {"kind": "floor", "name": "墙"}}},
            {"legend": {"Z": {"kind": "none", "name": "空"}}},
            {"tokens": [actor, {"at": "B2", "name": "冲突"}]},
            *[{"tokens": [{**actor, **field}]} for field in (
                {"at": "D4"}, {"at": "A0"}, {"size": True}, {"size": 5},
                {"seat": []}, {"initiative": {}}, {"initiative": "missing"},
                {"id": "A"}, {"art": "https://example.com"}, {"hp": 10**400},
            )],
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.create(**change)
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.tactical", **example("harbor"))
        self.assertEqual(before, self.room)
        self.assertEqual(self.events, [("创建了场景", None)])
        self.act(self.mapper, "scene.tactical", **{**example("marsh"), "activate": False})
        self.assertEqual(scenes.project(self.room, self.kp)["active"], sid)

    def test_multi_cell_route_occupancy_corners_and_terrain(self):
        self.create(rows=["..#..", ".....", "..#..", "..#.."],
                    tokens=[{"name": "巨兽", "at": "A1", "seat": "p", "size": 2}])
        token = self.view()["tokens"][0]
        move = {**self.map, "id": token["id"]}
        with self.assertRaises(ValueError):
            self.act(self.pl, "scene.move", **move, to="D1")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.settings", **self.map, tiles={"B2": "#", "C1": "."})
        self.assertEqual(self.view()["tactical"]["rows"][0], "..#..")
        self.act(self.kp, "scene.settings", **self.map, tiles={"C1": "~"})
        result = self.act(self.pl, "scene.move", **move, to="d1")
        self.assertEqual(result["cost"], 5)
        self.assertEqual(self.view()["tokens"][0]["at"], "D1")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.token", **move, at="E1")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.settings", **self.map, grid_size=20)
        self.create(rows=[".#", "+."], tokens=[{"name": "信使", "at": "A1"}])
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.move", **self.map, id=self.view()["tokens"][0]["id"],
                     x=810, y=860, path=[{"x": 900, "y": 900}])

    def test_private_terrain_fog_and_hidden_initiative(self):
        self.act(self.kp, "game.unit", id="secret", name="密探", hidden=True)
        self.act(self.kp, "game.unit", id="hero", name="调查员", seat="p")
        self.create(
            fog=True, rows=["...X"] * 4, legend={"X": {"name": "陷坑", "kind": "hazard"}},
            tokens=[{"initiative": "hero", "at": "A1", "sight": 275},
                    {"initiative": "secret", "at": "B1"}],
        )
        sid = self.map["scene"]
        pl = self.view(self.pl)
        self.assertEqual(pl["tactical"]["rows"][0], "..??")
        self.assertEqual(pl["tactical"]["legend"], {})
        self.assertNotIn("陷坑", json.dumps(pl, ensure_ascii=False))
        self.assertEqual([t["name"] for t in pl["tokens"]], ["调查员"])
        self.assertEqual(self.view(self.other)["tactical"]["rows"][0], "????")
        self.assertNotIn("密探", json.dumps(self.view(self.mapper), ensure_ascii=False))
        with self.assertRaises(ValueError):
            self.act(self.mapper, "scene.tactical", name="泄漏", version=1, rows=[".."] * 2,
                     tokens=[{"at": "A1", "initiative": "secret"}])

        def image():
            return Image.open(io.BytesIO(scenes.image(self.room, self.pl, sid)))

        self.assertEqual(image().getpixel((875, 125)), (18, 21, 28))
        prior = scenes.image_etag(self.room, self.pl, sid)
        self.act(self.kp, "scene.settings", **self.map, fog=False)
        self.assertNotEqual(prior, scenes.image_etag(self.room, self.pl, sid))
        self.assertNotEqual(image().getpixel((875, 125)), (18, 21, 28))
        with self.assertRaises(ValueError):
            self.act(self.pl, "scene.move", **self.map, id=pl["tokens"][0]["id"], to="B1")
        self.assertEqual(self.view(self.pl)["tokens"][0]["at"], "A1")

    def test_linked_initiative_and_revalidate_on_approval(self):
        self.act(self.kp, "game.unit_batch", units=[
            {"name": "游侠", "id": "hunter", "seat": "p", "score": 15},
            {"name": "学者", "id": "scholar", "seat": "q", "score": 9},
        ])
        self.create(tokens=[{"at": "A1", "initiative": "hunter"}, {"at": "D4", "initiative": "scholar"}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        one, two = self.view(self.pl)["tokens"]
        self.assertEqual(self.view(self.pl)["current"], one["id"])
        self.room["settings"]["map_move_approval"] = True
        with self.assertRaises(PermissionError):
            self.act(self.other, "scene.move", **self.map, id=two["id"], to="A4")
        with self.assertRaises(PermissionError):
            self.act(self.other, "scene.move", **self.map, id=one["id"], to="A4")
        def request():
            receipt = self.act(self.pl, "scene.move", **self.map, id=one["id"], to="B1")
            self.assertTrue(receipt["pending"])
            proposal = self.view(self.pl)["proposals"][-1]
            self.assertNotIn("_turn", proposal)
            return {**self.map, "id": proposal["id"], "decision": "accept"}
        first = request()
        visible = wake_transports._project_scene(scenes.project(self.room, self.kp), self.kp)
        self.assertEqual(visible["proposals"][0], {
            "id": first["id"], "seat": "p", "tokenId": one["id"], "to": "B1", "cost": 1,
        })
        self.assertNotIn("proposals", wake_transports._project_scene(
            scenes.project(self.room, self.other), self.other))
        self.act(self.kp, "scene.settings", **self.map, tiles={"B1": "#"})
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **first)
        self.act(self.kp, "scene.approve", **{**first, "decision": "reject"})
        self.act(self.kp, "scene.settings", **self.map, tiles={"B1": "."})
        self.act(self.kp, "scene.approve", **request())
        self.assertEqual(self.view()["tokens"][0]["at"], "B1")
        self.act(self.pl, "scene.move", **self.map, id=one["id"], to="B2")
        late = self.view()["proposals"][-1]["id"]
        self.act(self.kp, "game.next")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **self.map, id=late, decision="accept")
        self.assertEqual(self.view()["current"], two["id"])

    def test_hiding_a_scout_stops_new_exploration_without_erasing_old_sight(self):
        self.act(self.kp, "game.unit", id="scout", name="斥候", seat="p")
        sid = self.create(
            fog=True, rows=["...X"] * 4, legend={"X": {"name": "陷阱", "kind": "hazard"}},
            tokens=[{"at": "A1", "initiative": "scout", "sight": 275},
                    {"at": "D2", "name": "守卫"}],
        )
        tid = self.view(self.pl)["tokens"][0]["id"]
        self.act(self.kp, "game.unit", id="scout", hidden=True)
        before = self.view(self.pl)
        self.assertEqual(before["tactical"]["rows"][:2], ["..??", ".???"])
        self.act(self.kp, "scene.move", scene=sid, id=tid, to="D1")
        after = self.view(self.pl)
        self.assertEqual(after["tactical"], before["tactical"])
        self.assertEqual(after["tactical"]["legend"], {})
        self.assertEqual(after["tokens"], [])
        image = Image.open(io.BytesIO(scenes.image(self.room, self.pl, sid)))
        self.assertEqual(image.getpixel((875, 125)), (18, 21, 28))
        self.act(self.kp, "game.unit", id="scout", hidden=False)
        self.assertIn("X", self.view(self.pl)["tactical"]["legend"])

    def test_ai_fog_changes_cannot_blind_a_live_proxy_or_reveal_more(self):
        self.act(self.kp, "game.unit", id="hero", name="弓手", seat="p", controller="q")
        self.create(fog=False, tokens=[dict(at="A1", initiative="hero", sight=500)])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        bot = {**self.kp, "kind": "ai"}
        with self.assertRaises(PermissionError):
            self.act(bot, "scene.settings", **self.map, fog=True)
        self.act(bot, "scene.fog", **self.map, mode="reveal", x=0, y=0, w=250, h=250)
        self.act(bot, "scene.settings", **self.map, fog=True)
        for op, changes in [("scene.fog_reset", {}), ("scene.fog", dict(mode="cover", x=0, y=0, w=250, h=250))]:
            with self.assertRaises(PermissionError):
                self.act(bot, op, **self.map, **changes)
        self.assertEqual(self.view(self.other)["tactical"]["rows"][0], ".???")
        self.assertTrue(self.view(self.other)["tokens"][0]["canAct"])
        self.act(self.kp, "scene.fog_reset", **self.map)
        self.assertEqual(self.view(self.other)["tokens"], [])

    def test_controller_can_move_but_does_not_inherit_sight_or_keep_old_approval(self):
        self.act(self.kp, "game.unit", id="hero", name="弓手", seat="p", controller="q")
        self.create(fog=True, tokens=[{"at": "A1", "initiative": "hero", "sight": 275}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        token = self.view(self.pl)["tokens"][0]
        move = {**self.map, "id": token["id"], "to": "B1"}
        self.assertFalse(token["canAct"])
        self.assertEqual(self.view(self.other)["tokens"], [])
        self.act(self.kp, "scene.fog", **self.map, mode="reveal", x=250, y=0, w=250, h=250)
        for seat in self.pl, self.other:
            with self.assertRaises(PermissionError):
                self.act(seat, "scene.move", **move)
        self.act(self.kp, "scene.settings", **self.map, fog=False)
        self.assertTrue(self.view(self.other)["tokens"][0]["canAct"])
        self.room["settings"]["map_move_approval"] = True
        self.assertTrue(self.act(self.other, "scene.move", **move)["pending"])
        proposal = self.view()["proposals"][0]
        self.assertEqual(proposal["seat"], "q")
        self.act(self.kp, "game.unit", id="hero", controller=None)
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **self.map, id=proposal["id"], decision="accept")
        self.assertEqual(self.view()["tokens"][0]["at"], "A1")
        self.assertTrue(self.view(self.pl)["tokens"][0]["canAct"])
        self.assertFalse(self.view(self.other)["tokens"][0]["canAct"])
        self.act(self.kp, "game.unit", id="hero", controller="q")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **self.map, id=proposal["id"], decision="accept")
        self.act(self.other, "scene.move", **move)
        fresh = self.view()["proposals"][-1]
        self.act(self.kp, "scene.approve", **self.map, id=fresh["id"], decision="accept")
        self.assertEqual(self.view()["tokens"][0]["at"], "B1")

    def test_only_one_unambiguous_token_can_substitute_for_an_unbound_unit(self):
        self.act(self.kp, "game.unit", id="hero", name="战士", seat="p")
        self.create(tokens=[{"at": "A1", "name": "甲", "seat": "p"}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        first = self.view(self.pl)["tokens"][0]
        self.assertTrue(first["canAct"])
        self.act(self.kp, "scene.token", **self.map, name="乙", seat="p", at="D1")
        self.assertIsNone(self.view(self.pl)["current"])
        self.assertFalse(any(t["canAct"] for t in self.view(self.pl)["tokens"]))
        self.act(self.kp, "scene.token", **self.map, id=first["id"], initiative="hero")
        one, two = self.view(self.pl)["tokens"]
        self.assertEqual(self.view(self.pl)["current"], one["id"])
        for who, expected in ((one, True), (two, False)):
            self.assertEqual(who["canAct"], expected)
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.move", **self.map, id=two["id"], to="C1")
        with self.assertRaises(PermissionError):
            scenes.prepare_effect(self.room, self.pl, {
                **self.map, "mode": "ranged", "actor": two["id"], "target": one["id"], "to": "A1",
            }, False)
        self.act(self.kp, "game.reaction", seat="q", reason="闪避")
        self.assertFalse(any(t["canAct"] for t in self.view(self.pl)["tokens"]))

    def test_map_only_removal_does_not_transfer_a_turn_to_a_loose_piece(self):
        self.act(self.kp, "game.unit", id="hero", name="法师", seat="p")
        self.create(tokens=[{"at": "A1", "initiative": "hero"},
                            {"at": "B1", "name": "魔宠", "seat": "p"}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        hero, pet = self.view(self.pl)["tokens"]
        remove = {**self.map, "id": hero["id"], "collection": "tokens"}
        with self.assertRaises(PermissionError):
            self.act({**self.kp, "kind": "ai"}, "scene.remove", **remove)
        self.act(self.kp, "scene.remove", **remove)
        self.assertEqual(self.room["game"]["current"], "hero")
        self.assertIsNone(self.view(self.pl)["current"])
        self.assertFalse(self.view(self.pl)["tokens"][0]["canAct"])
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.move", **self.map, id=pet["id"], to="C1")
        self.act(self.kp, "scene.token", **self.map, name="法师", seat="p", at="A1", initiative="hero")
        self.assertTrue(self.view(self.pl)["tokens"][-1]["canAct"])

    def test_module_map_recipe_available_while_ruling_but_not_while_advancing(self):
        from test_turn_context import sample

        turn = sample()
        turn["job"].update(channel="ic", combatHost="ruling", hostBatch=[])
        snapshot = turn["context"]["snapshot"]
        snapshot.update(me=self.kp, library={"version": "1", "index": [], "count": 2})
        for value in (turn_context.project(turn, {}), json.loads(wake_transports._prompt(turn))):
            guide = value["context"]["tacticalGuide"]
            self.assertIn("library.query", guide)
            self.assertIn("scene.tactical", guide)
            self.assertIn('"scale":5', guide)
            self.assertIn("hidden", guide)
            self.assertIn("context.tacticalGuide", wake_transports._codex_instructions(value))
            self.assertIn("Do not end", value["context"]["combatGuide"])
        turn["job"]["combatHost"] = "advance"
        for value in (turn_context.project(turn, {}), json.loads(wake_transports._prompt(turn))):
            self.assertNotIn("tacticalGuide", value["context"])
        turn["job"].pop("combatHost")
        for change in (dict(me=self.pl), dict(me={**self.mapper, "permissions": ["combat"]}),
                       dict(me=self.kp, archived=True), dict(me=self.kp, kind="lounge")):
            scoped = {"job": turn["job"], "context": {"snapshot": {**snapshot, **change}}}
            self.assertFalse(wake_transports.tactical_instructions(scoped))

    def test_model_receives_only_seat_projection(self):
        from test_turn_context import sample

        self.create(**example("marsh"))
        turn = sample()
        snapshot = turn["context"]["snapshot"]
        snapshot["me"] = self.kp
        snapshot["scenes"] = scenes.project(self.room, self.kp)
        for result in (turn_context.project(turn, {}), json.loads(wake_transports._prompt(turn))):
            context = result["context"]
            self.assertIn("scene.tactical", context["tacticalGuide"])
            scene = context["snapshot"]["scene"]
            self.assertEqual(scene["tactical"]["rows"], example("marsh")["rows"])
            self.assertEqual(scene["tokens"][-1]["size"], 2)
        public = json.loads(wake_transports._prompt(turn, public_only=True))["context"]
        self.assertNotIn("tacticalGuide", public)
        self.assertNotIn("tactical", public["snapshot"]["scene"])
        self.assertNotIn("tokens", public["snapshot"]["scene"])

    def test_private_map_in_player_context_obeys_seat_and_public_mode(self):
        self.create(visibility=["p"], tokens=[{"name": "旅人", "at": "A1", "seat": "p"}])
        snapshot = scenes.project(self.room, self.pl)
        project = wake_transports._project_scene
        self.assertEqual(project(snapshot, self.pl)["tokens"][0]["at"], "A1")
        self.assertIsNone(project(snapshot, self.pl, public_only=True))
        self.assertIsNone(project(snapshot, self.other))
        self.assertIsNone(project(snapshot, self.kp, public_only=True))

    def test_ai_cannot_displace_a_fallback_actor(self):
        self.act(self.kp, "game.unit", id="hero", name="旅人", seat="p")
        self.create(tokens=[{"at": "A1", "seat": "p", "name": "旅人"}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        ai = {**self.kp, "kind": "ai"}
        for extra in ({"seat": "p"}, {"initiative": "hero"}):
            with self.assertRaises(PermissionError):
                self.act(ai, "scene.token", **self.map, name="替身", at="B1", **extra)
        actor, = self.view(self.pl)["tokens"]
        self.assertTrue(actor["canAct"])
        self.act(ai, "scene.token", **self.map, id=actor["id"], status="祝福")
        self.assertEqual(self.view(self.pl)["tokens"][0]["status"], "祝福")

    def test_many_bindings_never_displace_the_current_actor(self):
        self.act(self.kp, "game.unit", id="hero", name="旅人", seat="p")
        for _ in range(70):
            self.create(tokens=[{"at": "A1", "initiative": "hero"}])
        self.act(self.kp, "game.mode", mode="combat")
        self.act(self.kp, "game.next")
        snapshot = scenes.project(self.room, self.kp)
        compact = wake_transports._project_scene(snapshot, self.kp, budget=6000)
        self.assertLessEqual(len(wake_transports._encode(compact)), 6000)
        actor, = compact["tokens"]
        self.assertEqual(actor["id"], compact["current"])
        self.assertTrue(actor["alsoTruncated"])
        self.assertNotIn("also", actor)
        detail = wake_transports._project_scene(snapshot, self.kp, budget=16000)
        self.assertEqual(len(detail["tokens"][0]["also"]), 69)

    def test_maximum_map_respects_model_byte_budget_and_keeps_priority_tokens(self):
        tokens = [{"name": "旅人", "at": tactical.label((i % 24, i // 24))} for i in range(64)]
        tokens[-2]["seat"] = "p"
        self.create(rows=["." * 24] * 24, tokens=tokens)
        snapshot = scenes.project(self.room, self.pl)
        item = snapshot["items"][0]
        item["current"] = item["tokens"][-1]["id"]
        item["marks"] = [{"text": "桥头"}] * 20
        expected = [t["id"] for t in reversed(item["tokens"][-2:])]
        for length in range(1, 81):
            for token in item["tokens"]:
                token["name"] = "客" * length
            scene = wake_transports._project_scene(snapshot, self.pl, budget=6000)
            self.assertLessEqual(len(wake_transports._encode(scene)), 6000)
            self.assertTrue(scene["tokensTruncated"])
            self.assertEqual([t["id"] for t in scene["tokens"][:2]], expected)


class TacticalBridgeTests(unittest.TestCase):
    def setUp(self):
        from test_wake_mentions import WakeMentionTests

        self.site = WakeMentionTests()
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()

    def test_ai_assistant_cannot_take_over_the_underlying_player_turn(self):
        from test_auto_host import player

        t = self.site
        url = "/api/rooms/" + t.rid
        guest = player(t.user, t.rid)
        sid = guest.api(url)["me"]["id"]
        bot = t.act("seat.add", name="助理")
        t.act("seat.update", seat=bot["seat"], role="assistant", permissions=["combat", "map"])
        lease = t.connect(bot)
        t.act("game.unit", id="hero", name="调查员", score=60, seat=sid)
        board = t.act("scene.tactical", version=1, name="走廊", rows=["...."] * 4, fog=False,
                      tokens=[dict(at="A1", name="调查员", seat=sid)])["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")
        guest.action(t.rid, "chat.send", dict(channel="ic", text="我掩护队友", mentions=[bot["seat"]]))
        job, = t.jobs(lease)
        for op, changes in [
            ("game.unit", dict(id="hero", seat=None)),
            ("game.unit", dict(id="hero", hidden=True)),
            ("game.unit_batch", dict(units=[dict(id="hero", active=False)])),
            ("game.unit_remove", dict(id="hero")),
            ("game.end_turn", {}),
        ]:
            with self.subTest(op=op, data=changes):
                with self.assertRaises(HTTPError) as err:
                    t.bridge(lease, op, job["id"], **changes)
                self.assertEqual(err.exception.code, 403)
        piece, = guest.api(url)["scenes"]["items"][0]["tokens"]
        self.assertTrue(piece["canAct"])
        t.bridge(lease, "scene.token", job["id"], scene=board, id=piece["id"], art="officer")
        self.assertEqual(guest.api(url)["scenes"]["items"][0]["tokens"][0]["art"], "officer")

    def test_ai_cannot_edit_an_inactive_map_to_displace_a_player(self):
        from test_auto_host import player

        t = self.site
        url = "/api/rooms/" + t.rid
        guest = player(t.user, t.rid)
        owner = guest.api(url)["me"]["id"]
        bot = t.act("seat.add", role="kp", name="裁判")
        lease = t.connect(bot)
        t.act("game.unit", id="hero", name="调查员", score=80, seat=owner)
        layout = dict(version=1, rows=["...."] * 4, fog=False)
        first = t.act("scene.tactical", name="前厅", **layout,
                      tokens=[dict(at="B2", initiative="hero")])["id"]
        second = t.act("scene.tactical", name="长廊", **layout, activate=False)["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")
        actor, = guest.api(url)["scenes"]["items"][0]["tokens"]
        self.assertTrue(actor["canAct"])
        guest.action(t.rid, "chat.send", dict(channel="ic", text="看看旁边走廊", mentions=[bot["seat"]]))
        job, = t.jobs(lease)
        self.assertEqual(job["combatHost"], "ruling")
        t.bridge(lease, "scene.activate", job["id"], scene=second)
        for op, payload in [
            ("scene.token", dict(id=actor["id"], seat=None)),
            ("scene.token", dict(id=actor["id"], initiative=None)),
            ("scene.remove", dict(id=actor["id"], collection="tokens")),
            ("scene.settings", dict(visibility=[])),
            ("scene.delete", {}),
        ]:
            with self.subTest(op=op, data=payload):
                with self.assertRaises(HTTPError) as err:
                    t.bridge(lease, op, job["id"], scene=first, **payload)
                self.assertEqual(err.exception.code, 403)
        t.bridge(lease, "scene.token", job["id"], scene=first, id=actor["id"], art="civilian", status="掩护")
        t.bridge(lease, "scene.activate", job["id"], scene=first)
        t.reply(lease, job["id"])
        view = guest.api(url)
        saved, = view["scenes"]["items"][0]["tokens"]
        self.assertEqual((saved["seat"], saved["initiative"], saved["art"], saved["status"]),
                         (owner, "hero", "civilian", "掩护"))
        self.assertTrue(saved["canAct"])
        self.assertEqual(view["game"]["current"], "hero")
        guest.action(t.rid, "scene.move", dict(scene=first, id=actor["id"], to="C2"))

    def test_ai_preserves_reacting_pieces_and_can_retire_an_unrelated_monster(self):
        from test_auto_host import player

        t = self.site
        url = "/api/rooms/" + t.rid
        guest = player(t.user, t.rid)
        owner = guest.api(url)["me"]["id"]
        bot = t.act("seat.add", role="kp", name="裁判")
        lease = t.connect(bot)
        t.act("game.unit_batch", units=[
            dict(id="enemy", name="狼", score=80), dict(id="hero", name="猎人", score=50, seat=owner),
            dict(id="out", name="已撤离的斥候", score=40)])
        board = t.act("scene.tactical", name="荒地", version=1, rows=["...."] * 4, fog=False,
                      tokens=[dict(at="A1", initiative="enemy"), dict(at="D1", initiative="hero"),
                              dict(at="B4", seat=owner, name="猎犬"), dict(at="D4", initiative="out")])["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")
        t.act("game.reaction", seat=owner, reason="闪避")
        pieces = guest.api(url)["scenes"]["items"][0]["tokens"]
        hero, dog, retired = (piece["id"] for piece in pieces[1:])
        self.assertEqual([p["id"] for p in pieces if p["canAct"]], [hero, dog])
        guest.action(t.rid, "chat.send", dict(channel="ic", text="我闪避", mentions=[bot["seat"]]))
        job, = t.jobs(lease)
        self.assertEqual(job["combatHost"], "ruling")
        for op, payload in [
            ("scene.token", dict(scene=board, id=dog, seat=None)),
            ("scene.token", dict(scene=board, id=hero, seat=None)),
            ("scene.remove", dict(scene=board, collection="tokens", id=dog)),
            ("game.unit_remove", dict(id="hero", scene=board, token=hero)),
            ("game.unit", dict(id="hero", hidden=True)),
            ("game.unit_batch", dict(units=[dict(id="hero", hidden=True)])),
        ]:
            with self.subTest(op=op, data=payload):
                with self.assertRaises(HTTPError) as err:
                    t.bridge(lease, op, job["id"], **payload)
                self.assertEqual(err.exception.code, 403)
        t.bridge(lease, "scene.token", job["id"], scene=board, id=hero, status="闪避中", art="officer")
        t.bridge(lease, "game.unit_remove", job["id"], scene=board, id="out", token=retired)
        t.reply(lease, job["id"])
        view = guest.api(url)
        self.assertEqual(view["game"]["current"], "enemy")
        self.assertEqual(view["game"]["reaction"]["seat"], owner)
        live = view["scenes"]["items"][0]["tokens"]
        self.assertEqual([p["id"] for p in live if p["canAct"]], [hero, dog])
        self.assertNotIn(retired, {p["id"] for p in live})
        guest.action(t.rid, "scene.move", dict(scene=board, id=hero, to="C1"))
        guest.action(t.rid, "game.end_turn", {})
        t.act("scene.token", scene=board, id=dog, seat=None)
        self.assertIsNone(guest.api(url)["game"]["reaction"])

    def test_retirement_is_atomic_scoped_and_requires_both_permissions(self):
        from test_auto_host import player

        t = self.site
        url = "/api/rooms/" + t.rid
        guest = player(t.user, t.rid)
        sid = guest.api(url)["me"]["id"]
        t.act("game.unit", id="beast", name="守卫", score=10)
        t.act("game.unit", id="hero", name="英雄", seat=sid, score=20)
        data = dict(version=1, name="庭院", rows=["...."] * 4, fog=False,
                    tokens=[{"at": "A1", "initiative": "hero"},
                            {"at": "D1", "initiative": "beast", "hp": 0, "max_hp": 8}])
        first = t.act("scene.tactical", **data)["id"]
        other = t.act("scene.tactical", **data, activate=False)["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")

        def projection():
            state = t.user.api(url)
            return state["game"]["initiative"], state["scenes"]

        initial = projection()
        boards = initial[1]["items"]
        body = dict(id="beast", scene=first, token=boards[0]["tokens"][1]["id"])
        second = dict(scene=other, token=boards[1]["tokens"][1]["id"])
        complete = {**body, "also": [second]}
        owner = t.user.api(url)
        gm_scene = wake_transports._project_scene(owner["scenes"], owner["me"])
        self.assertEqual(gm_scene["tokens"][1]["also"], [second])
        player_view = guest.api(url)
        pl_scene = wake_transports._project_scene(player_view["scenes"], player_view["me"])
        self.assertNotIn("also", pl_scene["tokens"][1])
        self.assertNotIn("tokens", wake_transports._project_scene(
            owner["scenes"], owner["me"], public_only=True))
        for invalid in [
            {"id": "beast"}, body, {**body, "also": [body]},
            {**complete, "token": boards[0]["tokens"][0]["id"]},
            {**complete, "also": [dict(second, token="wrong")]},
            {**complete, "also": [None]},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError) as err:
                t.act("game.unit_remove", **invalid)
            self.assertEqual(err.exception.code, 400)
            self.assertEqual(projection(), initial)
        for permissions in [["map"], ["combat"]]:
            t.act("seat.update", seat=sid, role="assistant", permissions=permissions)
            with self.assertRaises(HTTPError) as denied:
                guest.action(t.rid, "game.unit_remove", complete)
            self.assertEqual(denied.exception.code, 403)
            self.assertEqual(projection(), initial)
        t.act("seat.update", seat=sid, role="assistant", permissions=["map", "combat"])
        guest.action(t.rid, "game.unit_remove", complete)
        roster, scenes_view = projection()
        self.assertEqual([u["id"] for u in roster], ["hero"])
        for item in scenes_view["items"]:
            self.assertEqual([u["initiative"] for u in item["tokens"]], ["hero"])
            self.assertEqual(item["current"], item["tokens"][0]["id"])
            t.act("scene.token", scene=item["id"], name="替补", at="D1")

    def test_ai_ruling_removes_confirmed_monster_once_but_preserves_live_player(self):
        from test_auto_host import player

        t = self.site
        url = "/api/rooms/" + t.rid
        guest = player(t.user, t.rid)
        sid = guest.api(url)["me"]["id"]
        bot = t.act("seat.add", role="kp", name="裁判")
        lease = t.connect(bot)
        t.act("game.unit", id="hero", name="冒险者", seat=sid, score=20)
        t.act("game.unit", id="beast", name="守卫", score=12)
        board = t.act("scene.tactical", name="岗哨", version=1, rows=["...."] * 4,
                      fog=False, tokens=[{"at": "A1", "initiative": "hero"},
                                         {"at": "D1", "initiative": "beast", "hp": 0}])["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")
        hero, beast = guest.api(url)["scenes"]["items"][0]["tokens"]
        request = {"expression": "1d20", "tactical": dict(
            actor=hero["id"], target=beast["id"], to="D1", scene=board, mode="ranged")}
        guest.action(t.rid, "game.roll", request)
        guest.action(t.rid, "chat.send", dict(
            text="主持确认守卫退场。", channel="ic", mentions=[bot["seat"]]))
        job, = t.jobs(lease)
        self.assertEqual(job["combatHost"], "ruling")
        snap = t.user.api("/api/bridge/state", token=lease)["view"]
        self.assertTrue(snap["scenes"]["items"][0]["effects"])
        ctx = {"job": job, "context": {"snapshot": snap}}
        for prompt in (turn_context.project(ctx, {}), json.loads(wake_transports._prompt(ctx))):
            self.assertIn("game.unit_remove", prompt["context"]["tacticalGuide"])
            self.assertIn("Do not end", prompt["context"]["combatGuide"])
        for op, data in [
            ("scene.token", dict(scene=board, id=hero["id"], initiative=None)),
            ("scene.token", dict(scene=board, id=hero["id"], seat=None)),
            ("game.unit_remove", dict(id="hero", scene=board, token=hero["id"])),
            ("scene.remove", dict(scene=board, collection="tokens", id=hero["id"])),
            ("game.next", {}),
        ]:
            with self.assertRaises(HTTPError) as denied:
                t.bridge(lease, op, job["id"], **data)
            self.assertEqual(denied.exception.code, 403)
        body = {"op": "game.unit_remove", "id": uid(), "job": job["id"],
                "data": dict(id="beast", scene=board, token=beast["id"])}
        result = t.user.api("/api/bridge/action", body, token=lease)
        self.assertEqual(result, t.user.api("/api/bridge/action", body, token=lease))
        t.reply(lease, job["id"], "已退场")
        for user in (guest, t.user):
            snap = user.api(url)
            scene = snap["scenes"]["items"][0]
            self.assertEqual(scene["effects"], [])
            self.assertEqual([piece["id"] for piece in scene["tokens"]], [hero["id"]])
            self.assertEqual([u["id"] for u in snap["game"]["initiative"]], ["hero"])
            self.assertEqual(snap["game"]["current"], "hero")
            self.assertFalse(snap["game"]["ended"])
            self.assertEqual(len(snap["game"]["rolls"]), 1)
            self.assertEqual(sum(e["text"] == "先攻单位已移除" for e in snap["events"]), 1)
        guest.action(t.rid, "scene.move", dict(scene=board, id=hero["id"], to="D1"))
        self.assertEqual(guest.api(url)["scenes"]["items"][0]["tokens"][0]["at"], "D1")

    def test_removing_the_acting_unit_keeps_the_next_turn_and_character_sheet(self):
        t = self.site
        url = "/api/rooms/" + t.rid
        t.act("game.card_create", id="foe-card", npc=True, name="卫兵")
        t.act("game.unit_batch", units=[
            dict(id="first", name="甲", score=20),
            dict(id="guard", name="卫兵", card="foe-card", score=10),
            dict(id="next", name="乙", score=5),
        ])
        board = t.act("scene.tactical", name="广场", version=1, rows=["...."] * 4,
                      fog=False, tokens=[{"at": "B2", "initiative": "guard", "size": 2}])["id"]
        t.act("game.mode", mode="combat")
        t.act("game.next")
        t.act("game.next")
        t.act("game.proxy", id="guard")
        token = t.user.api(url)["scenes"]["items"][0]["tokens"][0]
        t.act("game.unit_remove", id="guard", scene=board, token=token["id"])
        snap = t.user.api(url)
        self.assertIsNone(snap["game"]["current"])
        self.assertIsNone(snap["game"]["proxy"])
        self.assertEqual([c["id"] for c in snap["game"]["cards"]], ["foe-card"])
        self.assertEqual(snap["scenes"]["items"][0]["tokens"], [])
        t.act("scene.token", scene=board, name="替补", at="B2", size=2)
        t.act("game.next")
        turn = t.user.api(url)["game"]
        self.assertEqual((turn["round"], turn["current"]), (1, "next"))

    def test_draft_cannot_publish_unapproved_map(self):
        site = self.site
        bot = site.act("seat.add", name="绘图员", role="kp")
        site.act("seat.update", seat=bot["seat"], draft=True)
        lease = site.connect(bot)
        for approve in (False, True):
            site.send("布置地图", mentions=[bot["seat"]])
            job, = site.jobs(lease)
            staged = site.bridge(lease, "scene.tactical", job["id"], **example("keep"))
            self.assertTrue(staged["staged"])
            site.reply(lease, job["id"])
            url = f"/api/rooms/{site.rid}"
            self.assertEqual(site.user.api(url)["scenes"]["items"], [])
            site.act("ai.draft", id=job["id"], approve=approve)
            items = site.user.api(url)["scenes"]["items"]
            self.assertEqual(len(items), int(approve))
        self.assertEqual(items[0]["tactical"]["theme"], "keep")

    def test_real_lease_idempotency_and_role(self):
        site = self.site
        pl = site.seat("舟子")
        passenger = site.connect(pl)
        site.send("请看地形", mentions=[pl["seat"]])
        job, = site.jobs(passenger)
        with self.assertRaises(HTTPError) as denied:
            site.bridge(passenger, "scene.tactical", job["id"], **example("marsh"))
        self.assertEqual(denied.exception.code, 403)
        site.reply(passenger, job["id"])
        bot = site.act("seat.add", name="引路人", role="kp")
        lease = site.connect(bot)
        site.send("绘制渡口地图", mentions=[bot["seat"]])
        job, = site.jobs(lease)
        site.bridge(lease, "game.unit_batch", job["id"], units=[
            {"id": "trail", "name": "领航员", "score": 15},
        ])
        data = example("marsh")
        data["tokens"][0]["initiative"] = "trail"
        body = {"id": uid(), "op": "scene.tactical", "job": job["id"], "data": data}
        first = site.user.api("/api/bridge/action", body, token=lease)
        again = site.user.api("/api/bridge/action", body, token=lease)
        self.assertEqual(first["id"], again["id"])
        snapshot = site.user.api(f"/api/rooms/{site.rid}")
        scene, = snapshot["scenes"]["items"]
        self.assertEqual(snapshot["scenes"]["active"], first["id"])
        self.assertEqual(scene["tokens"][0]["initiative"], "trail")
        move = site.bridge(lease, "scene.move", job["id"], scene=first["id"],
                           id=scene["tokens"][0]["id"], to="C3")
        self.assertEqual(move["cost"], 1)
        cue = {"scene": first["id"], "actor": scene["tokens"][0]["id"], "to": "J4",
               "target": scene["tokens"][-1]["id"], "mode": "ranged"}
        roll = site.bridge(lease, "game.roll", job["id"], expression="1d100", tactical=cue)
        public = site.user.api(f"/api/rooms/{site.rid}")
        self.assertEqual(public["scenes"]["items"][0]["effects"][-1]["roll"], roll["id"])
        seen = wake_transports._project_scene(public["scenes"], public["me"], visible_rolls=[roll])
        self.assertEqual(seen["effects"][0]["actor"], cue["actor"])
        protected = wake_transports._project_scene(public["scenes"], public["me"], visible_rolls=[])
        self.assertNotIn("effects", protected)
        site.reply(lease, job["id"])
        after = site.user.api(f"/api/rooms/{site.rid}")
        self.assertEqual(after["scenes"]["items"][0]["tokens"][0]["at"], "C3")

    def test_effect_privacy_stale_target_and_wrong_actor(self):
        from test_room import Player

        site = self.site
        url = f"/api/rooms/{site.rid}"
        other = Player(site.user.base)
        other.api("/api/register", {"name": "船工", "password": "synthetic-guest-password"})
        other.api("/api/join", {"invite": site.user.api(url)["invite"]})
        spec = example("keep")
        spec["tokens"][0]["seat"] = other.api(url)["me"]["id"]
        sid = site.act("scene.tactical", **spec)["id"]

        def projected(client):
            return client.api(url)["scenes"]["items"][0]

        one, two, three = projected(other)["tokens"]
        cue = {"scene": sid, "actor": one["id"], "target": three["id"], "mode": "ranged", "to": three["at"]}
        for invalid in [{"actor": two["id"]}, {"to": "B2"}, {"mode": "other"}, {"radius": 3}]:
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError):
                other.action(site.rid, "game.roll", {"expression": "1d20", "tactical": {**cue, **invalid}})
        self.assertEqual(other.api(url)["game"]["rolls"], [])
        site.act("game.roll", expression="1d20", tactical=cue, visibility="kp_only")
        self.assertEqual(len(projected(site.user)["effects"]), 1)
        self.assertEqual(projected(other)["effects"], [])
        other.action(site.rid, "game.roll", {"expression": "1d20", "tactical": cue})
        self.assertEqual(len(projected(other)["effects"]), 1)
        site.act("scene.token", scene=sid, id=three["id"], visibility=[])
        self.assertEqual(projected(other)["effects"], [])
        self.assertEqual(len(projected(site.user)["effects"]), 2)
        site.act("scene.move", scene=sid, id=three["id"], to="D3")
        self.assertEqual(projected(site.user)["effects"], [])
