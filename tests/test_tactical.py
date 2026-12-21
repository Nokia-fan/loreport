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
        self.assertEqual(fields["art"]["enum"], list(tactical.ART))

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
