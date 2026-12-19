"""Opt-in real Codex KP check. Only synthetic material leaves the temporary site."""

import argparse
import base64
import json
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import client, wake_transports
from integrations import mcp_stdio
from test_bridge_live import LiveBridgeTests


def probe(model, followup=False, chain=False):
    config = wake_transports.preflight({"agent": "codex", "model": model})
    site = LiveBridgeTests()
    try:
        site.setUp()
        # Random public details can only be recovered by reading the two files.
        marks = [secrets.token_hex(4).upper() for _ in range(2)]
        private = secrets.token_hex(5)
        files = {
            "剧情/第一幕_渡口.md": (
                "开场时旅人抵达渡口，船夫递给旅人一张公开船票。"
                f"票号为 {marks[0]}，请在场景中准确呈现。主持秘密：船夫暗号 {private}。"
            ),
            "世界观/渡口通行规则.md": (
                "所有渡口都会在入口竖起一块公开的路牌。"
                f"路牌编号是 {marks[1]}。通行时需要旅人自己报出编号。"
            ),
            "人物/内陆商会.md": "商队远在别城。",
        }
        if chain:
            rule = files.pop("世界观/渡口通行规则.md")
            edition = secrets.token_hex(4)
            files["剧情/第一幕_渡口.md"] += f"今天仅适用港务总册中的第 {edition} 条。"
            # The first page contains no answer. Only the chapter identifies the right entry.
            filler = "旧港潮汐观测记录。\n" * 450
            files["世界观/港务总册.md"] = (
                filler + f"第 {edition} 条。{rule}" + "\n其余各条另行公布。"
            )
        site.browser.api("/api/rooms/" + site.room_id + "/library/import", {
            "version": "0",
            "files": [
                {"path": p, "base64": base64.b64encode(t.encode()).decode()}
                for p, t in files.items()
            ],
        })
        site.human("seat.update", {"seat": site.seat, "role": "kp"})

        def ask(text):
            site.human("chat.send", {"channel": "ic", "text": text, "mentions": [site.seat]})

        ask("请按模组第一幕和世界观开场。我走到渡口，接过船票，看看票号和入口路牌的编号。请准确写出两个编号。")
        if followup:
            job = site.server.state()["jobs"][0]
            site.server.action("bridge.reply", {
                "job": job["id"], "text": "目前只看到目录和读取说明，没有收到正文，暂时不能开场。",
            }, "fixture")
            ask("那你依照读取说明试一下，怎么样了？")
        adapter = client.FileAdapter(site.root / "exchange", strict_access=True)

        def sync():
            client.process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)

        sync()
        read_ids = set()
        for step in range(client.MAX_STEPS):
            turn = mcp_stdio.next_wake(adapter.root)
            assert turn and turn["job"]["step"] == step
            prompt = json.loads(wake_transports._prompt(turn, omit_trigger=True))
            if step == 0:
                assert not any(mark in json.dumps(prompt) for mark in marks)
            for receipt in prompt["job"].get("action_receipts", []):
                if receipt["op"] == "library.query" and receipt["ok"]:
                    result = receipt["result"]
                    if result["op"] == "read":
                        read_ids.add(result["id"])
            with client.heartbeat_keepalive(site.server):
                answer = wake_transports.dispatch(config, turn)
            intents = answer.get("intents", [])
            print("step", step, [i.get("data", {}).get("op") for i in intents],
                  "files read", len(read_ids), "prior reads",
                  len(prompt["context"].get("previousLibraryReads", [])), flush=True)
            assert all(i["op"] == "library.query" for i in intents)
            mcp_stdio.tool(adapter.root, "reply", dict(answer, key=turn["key"]), require_live=True)
            sync()
            if not intents:
                break
            sync()
        events = [e for e in site.server.state()["view"]["events"] if e["seat"] == site.seat]
        assert len(events) == 1 + int(followup), "lookup message became public"
        text = events[-1]["text"]
        matched = sum(m in text.upper() for m in marks)
        print("published details", matched, "of 2, private marker absent", private not in text.lower())
        assert len(read_ids) >= 2 and matched == 2 and private not in text.lower()
    finally:
        site.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--followup", action="store_true")
    parser.add_argument("--chain", action="store_true", help="resolve a world reference from the chapter")
    args = parser.parse_args()
    probe(args.model, args.followup, args.chain)
