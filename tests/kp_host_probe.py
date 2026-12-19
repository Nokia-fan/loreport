"""Opt-in live Codex test. Use only a disposable local campaign and synthetic messages."""

import argparse
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import wake
from server import App
from storage import uid
from test_portable_bridge import PortableBridgeTests
from test_room import Player


def probe(model):
    import psutil

    site = PortableBridgeTests()
    try:
        site.setUp()
        site.env["CODEX_HOME"] = os.environ.get("CODEX_HOME") or str(
            Path.home() / ".codex"
        )
        owner = site.owner
        rid = site.a
        path = "/api/rooms/" + rid

        def view():
            return owner.api(path)

        def guest(name):
            p = Player(site.origin)
            p.api("/api/register", {"name": name, "password": "temporary-only-pass"})
            p.api("/api/join", {"invite": view()["invite"]})
            return p

        people = [guest(n) for n in ("守灯人", "领航员", "水手")]
        agent = owner.api("/api/agents", {"name": "港口主持", "requestId": uid()})
        site.agent = "/api/agents/" + agent["id"]
        seat = owner.api(site.agent + "/room", {"room": rid, "role": "kp"})[
            "activeSeat"
        ]
        tokens = [secrets.token_hex(4) for _ in range(6)]
        ignored = secrets.token_hex(6)
        original = App.jobs
        seen = {}

        def record(self, con, state, actor, *args, **kw):
            jobs = original(self, con, state, actor, *args, **kw)
            if state["id"] == rid and actor["id"] == seat:
                for job in jobs:
                    seen.setdefault(job["id"], set()).add(
                        tuple(
                            [x["id"] for x in job.get("hostBatch", [])]
                            + [job["event"]["id"]]
                        )
                    )
            return jobs

        def replies():
            return [
                e
                for e in view()["events"]
                if e["seat"] == seat and e["channel"] == "ic"
            ]

        def status():
            return wake.status(site.exchange).get("status")

        def wait_for(fn, seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                if fn():
                    return
                if status() == "failed":
                    raise AssertionError("Codex dispatch failed")
                time.sleep(0.17)
            raise TimeoutError((status(), len(replies()), list(seen.values())))

        observed = set()

        def active_codex():
            if status() != "dispatching":
                return False
            for proc in psutil.Process(site.worker.pid).children(recursive=True):
                try:
                    args = proc.cmdline()
                    if (
                        "codex" in proc.name().lower()
                        and "exec" in args
                        and "--output-schema" in args
                        and model in args
                    ):
                        assert "--last" not in args and "--ephemeral" not in args
                        observed.add("resume" if "resume" in args else "start")
                        return True
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            return False

        def say(i):
            msg = f"我在港口登记本轮船票，票号为 {tokens[i]}。请主持按顺序在一条回帖中逐个复述本轮各人的票号各一次，仅限这一轮，不重复旧票号。"
            data = dict(channel="ic", text=msg)
            p = people[i % 3]
            key = uid()
            e = p.action(rid, "chat.send", data, key=key)["id"]
            if i in (1, 4):
                assert e == p.action(rid, "chat.send", data, key=key)["id"]
            return e

        with patch.object(App, "jobs", record):
            site.start(agent, "--wake-agent", "codex", "--wake-model", model)
            site.ready(rid)
            assert next(x for x in view()["seats"] if x["id"] == seat)["wake"] == "host"
            print("downloaded worker ready", model, flush=True)
            start = time.monotonic()
            batch1 = tuple(say(i) for i in range(3))
            wait_for(active_codex, 60)
            time.sleep(0.8)
            assert active_codex() and not replies()
            print(
                "real Codex exec active before second batch",
                round(time.monotonic() - start, 1),
                flush=True,
            )
            batch2 = tuple(say(i) for i in range(3, 6))
            people[0].action(
                rid, "chat.send", dict(channel="ooc", text="场外旁白 " + ignored)
            )
            assert not replies()
            print("input", batch1, batch2, "sent before first reply", flush=True)
            wait_for(lambda: len(replies()) >= 1, 180)
            print("first published", round(time.monotonic() - start, 1), flush=True)
            wait_for(lambda: (active_codex() and "resume" in observed) or len(replies()) >= 2, 180)
            assert observed == {"start", "resume"}, observed
            print("downloaded listener resumed the campaign thread", flush=True)
            wait_for(lambda: len(replies()) >= 2, 180)
            print("second published", round(time.monotonic() - start, 1), flush=True)
            time.sleep(5)
            posts = replies()
            print(
                "jobs",
                list(seen.values()),
                "replies",
                len(posts),
                "model state",
                status(),
                flush=True,
            )
            assert list(seen.values()) == [{batch1}, {batch2}]
            assert len(posts) == 2
            for n, e in enumerate(posts):
                text = e["text"].lower()
                counts = [text.count(k) for k in tokens]
                print(
                    "reply",
                    n + 1,
                    "matches",
                    counts,
                    "ooc marker",
                    ignored in text,
                    flush=True,
                )
                assert (
                    counts == [int(i // 3 == n) for i in range(6)]
                    and ignored not in text
                )
                assert [text.index(t) for t in tokens[n * 3 : n * 3 + 3]] == sorted(
                    text.index(t) for t in tokens[n * 3 : n * 3 + 3]
                )
            assert not active_codex()
            print("PASS", flush=True)
    finally:
        site.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    probe(parser.parse_args().model)
