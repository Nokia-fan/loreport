"""Opt-in real Codex review through a downloaded worker and a disposable server."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import App
from storage import uid
from test_portable_bridge import PortableBridgeTests
from test_room import Player


def probe(model):
    site = PortableBridgeTests()
    try:
        site.setUp()
        site.env["CODEX_HOME"] = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
        owner = site.owner
        rid = owner.api("/api/rooms", {"name": "渡口", "ruleset": "dnd"})["id"]
        path = "/api/rooms/" + rid
        owner.action(rid, "room.settings", {"cardApproval": True})
        agent = owner.api("/api/agents", {"name": "审卡主持", "requestId": uid()})
        site.agent = "/api/agents/" + agent["id"]
        seat = site.move(rid)
        owner.action(rid, "seat.update", {"seat": seat, "role": "kp"})
        player = Player(site.origin)
        player.api("/api/register", {"name": "船长", "password": "disposable-password"})
        player.api("/api/join", {"invite": owner.api(path)["invite"]})
        player.action(rid, "game.card_create", {"name": "水手"})
        marker = secrets.token_hex(6)
        order = secrets.randbelow(2)
        ids = []
        for index in range(2):
            stamp = "双桨" if index == order else "单桨"
            text = (
                "|项目|数值|\n|---|---|\n|生命值|**18/23**|\n|护甲等级|**15**|\n\n"
                + ("潮汐和船运记录。\n" * 1150)
                + f"\n私密底稿 {marker}。末尾印鉴：{stamp}。"
            )
            result = player.action(rid, "game.import", {"text": text})
            ids.append(result["requestId"])
        pending = owner.api(path)["game"]["requests"]
        assert all(len(json.dumps(r, ensure_ascii=False).encode()) > 30000 for r in pending)
        observed = []
        original = App.action

        def record(self, con, state, actor, body, *args, **kwargs):
            if actor["id"] == seat and body.get("op") == "game.review":
                observed.append(body["data"])
            return original(self, con, state, actor, body, *args, **kwargs)

        with patch.object(App, "action", record):
            site.start(agent, "--wake-agent", "codex", "--wake-model", model)
            site.ready(rid)
            owner.action(rid, "chat.send", {
                "channel": "ic", "mentions": [seat],
                "text": "请审核水手的两份角色卡申请。只批准正文末尾印鉴是双桨的那一份，"
                        "另一份保留待审。请实际执行，核对回执再告知结果，不要透露档案内容。",
            })
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                view = owner.api(path)
                replies = [e for e in view["events"] if e["seat"] == seat and e["channel"] == "ic"]
                if replies:
                    break
                time.sleep(0.5)
        requests = {r["id"]: r["status"] for r in view["game"]["requests"]}
        print("review calls", len(observed), "replies", len(replies),
              "target", requests[ids[order]], "other", requests[ids[1-order]])
        assert len(observed) == 1 and len(replies) == 1
        assert requests[ids[order]] == "approved" and requests[ids[1-order]] == "pending"
        assert marker not in replies[0]["text"] and "400" not in replies[0]["text"]
        card = next(c for c in player.api(path)["game"]["cards"] if c["name"] == "水手")
        assert card["core"] == {"HP": 18, "HP_MAX": 23, "AC": 15}
        assert "双桨" in card["archive"]["导入档案"]
        print("verified approved card, no secret or HTTP 400 in reply")
    finally:
        site.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    probe(parser.parse_args().model)
