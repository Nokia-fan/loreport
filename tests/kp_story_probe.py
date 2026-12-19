"""Opt-in Codex CLI acceptance with two disposable servers and synthetic dialogue."""

import argparse
import json
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import client, wake_transports as transport
from integrations import mcp_stdio
from test_bridge_live import LiveBridgeTests


class Campaign:
    def __init__(self, site, config):
        self.site = site
        self.config = config
        self.files = client.FileAdapter(site.root / "exchange", strict_access=True)

    def say(self, text, *, wake=False):
        return self.site.human("chat.send", dict(
            channel="ic", text=text, mentions=[self.site.seat] if wake else [],
        ))["id"]

    def sync(self):
        t = self.site
        client.process_once(t.server, t.memory, self.files, t.owner["id"], t.policy)

    def ask(self, text, answer, forbidden=(), *, require_search=False):
        self.say(text, wake=True)
        self.sync()
        used = []
        threads = []
        for _ in range(3):
            turn = mcp_stdio.next_wake(self.files.root)
            assert turn
            projected = transport._prompt(turn, omit_trigger=True).decode()
            assert all(token not in projected for token in forbidden)
            if not used and require_search:
                assert answer not in projected
                assert len(json.loads(projected)["context"]["snapshot"]["events"]) == 100
            with client.heartbeat_keepalive(self.site.server, None, interval=10):
                reply = transport.dispatch(self.config, turn)
            threads.append(self.config["_continuity"].pending["thread"])
            print("step", turn["job"]["step"], "lookup", [i["op"] for i in reply.get("intents", [])],
                  "same native thread within job", len(set(threads)) == 1, flush=True)
            mcp_stdio.tool(self.files.root, "reply", dict(reply, key=turn["key"]))
            self.config["_continuity"].queued(turn)
            self.sync()
            self.sync()
            if not reply.get("continue"):
                break
            used.extend(i["op"] for i in reply["intents"])
        assert len(set(threads)) == 1
        if require_search:
            assert "story.query" in used
        events = self.site.memory._load_snapshot()["events"]
        last = [e for e in events if e["seat"] == self.site.seat and e["channel"] == "ic"][-1]
        assert answer in last["text"] and all(token not in last["text"] for token in forbidden)
        return threads[-1], last["id"]


def probe(model):
    config = {"agent": "codex", "model": model, "_continuity": transport.CodexContinuity()}
    a, b = LiveBridgeTests(), LiveBridgeTests()
    try:
        a.setUp()
        b.setUp()
        first, second = Campaign(a, config), Campaign(b, config)
        old, new, other = [secrets.token_hex(5) for _ in range(3)]
        event = first.say("神父答应把灯塔交给你。请核对神父的账簿海鸥印章编号。" + "潮汐。" * 130 +
                          "海鸥印章编号 " + old + "。" + "潮汐。" * 120)
        for i in range(110):
            first.say("岸边走了几步。" + str(i))
        second.say("神父确认海鸥印章编号为 " + other)
        for t in (a, b):
            t.human("seat.update", dict(seat=t.seat, role="kp"))
        prompt = "我核对神父的账簿，请仅报海鸥印章编号，若摘录不全请用 story.query 搜索海鸥印章。"
        initial, reply_id = first.ask(prompt, old, (other,), require_search=True)
        same, again_id = first.ask("我收好印章。请在收据上再抄一遍刚才的编号。", old, (other,))
        assert same == initial
        print("PASS archive lookup and next job reused native UUID", flush=True)
        for eid in (reply_id, again_id):
            a.human("timeline.edit", dict(event=eid, hide=True))
        a.human("timeline.edit", dict(event=event, text="神父更正了账簿。海鸥印章编号为 " + new))
        fresh, _ = first.ask(prompt, new, (old, other))
        assert fresh != initial
        print("PASS revised and withdrawn material absent, new native UUID", flush=True)
        separate, _ = second.ask(prompt, other, (old, new))
        assert separate not in (initial, fresh)
        print("PASS second campaign isolated", model, flush=True)
    finally:
        a.doCleanups()
        b.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    probe(parser.parse_args().model)
