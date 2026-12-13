"""Optional Windows acceptance with a local Responses fixture and a real Codex CLI.

Run: py -3.11 -B tests/codex_session_probe.py --entry PATH_TO_CODEX_EXE
Uses two disposable CLI threads, a temporary site and a temporary DPAPI profile.
No account, paid inference, production server or existing Codex directory is needed.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_portable_bridge import PortableBridgeTests  # noqa: E402
from bridge import device, wake_transports  # noqa: E402
from room import LOUNGE  # noqa: E402
from storage import uid  # noqa: E402

FIRST, SECOND = "session-x", "newer-y"
NOTE = "private-paste-note"


def response_events(model, number):
    text = json.dumps({"text": f"fixture-output-{number}"})
    item = dict(id="msg_123", type="message", role="assistant", status="completed",
                content=[{"type": "output_text", "text": text, "annotations": []}])
    result = dict(id="resp_123", object="response", created_at=int(time.time()),
                  status="completed", model=model, output=[item],
                  usage=dict(input_tokens=32, output_tokens=10, total_tokens=42))
    yield dict(type="response.created", response=dict(result, status="in_progress", output=[]))
    yield dict(type="response.output_item.added", output_index=0,
               item=dict(item, status="in_progress", content=[]))
    yield dict(type="response.output_text.delta", item_id=item["id"],
               output_index=0, content_index=0, delta=text)
    yield dict(type="response.output_item.done", output_index=0, item=item)
    yield dict(type="response.completed", response=result)


def native_thread(entry, root, env, model):
    command = [
        str(entry), "--no-daemon", "--ask-for-approval", "never", "exec",
        "--skip-git-repo-check", "--ignore-rules", "--sandbox", "read-only",
        "--json", "--color", "never", "--model", model,
        "--config", 'model_provider="pasted"', "--config", "mcp_servers={}",
        "--config", 'web_search="disabled"', "--config", "project_doc_max_bytes=0",
        "--enable", "skip_host_skill_discovery", "--enable", "omit_skill_descriptions",
    ]
    for feature in wake_transports.DISABLED_FEATURES:
        command.extend(("--disable", feature))
    result = subprocess.run(
        [*command, "-"], cwd=root, env=env, capture_output=True, timeout=55,
        input=f"Reply with a single JSON object, no tools. {NOTE}", encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise RuntimeError("The local Codex CLI could not create a test conversation")
    events = (json.loads(line) for line in result.stdout.splitlines() if line.startswith("{"))
    return next(event["thread_id"] for event in events if event.get("type") == "thread.started")


def exercise(site, entry):
    root, home, player = site.root, site.home, site.owner
    codex, metadata, temp = home / "codex", root / "thread metadata", root / "tmp"
    for folder in (codex, metadata, temp):
        folder.mkdir()
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(
        HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
        CODEX_HOME=str(codex), PATH=str(entry.parent) + os.pathsep + env["PATH"],
        TEMP=str(temp), TMP=str(temp), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
        NO_PROXY="127.0.0.1,localhost",
    )
    requests, leaks, private = [], [], []
    blocked, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v1/responses":
                self.send_error(400)
                return
            if any(value.encode() in raw for value in private):
                leaks.append(True)
            model = json.loads(raw)["model"]
            requests.append(model)
            number = len(requests)
            if private and number == 3:
                blocked.set()
                release.wait(30)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in response_events(model, number):
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()

    provider = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    site.addCleanup(provider.server_close)
    site.addCleanup(thread.join, 5)
    site.addCleanup(provider.shutdown)

    def configure(model):
        (codex / "config.toml").write_text(
            f'model="{model}"\nmodel_provider="decoy"\nsqlite_home="{metadata.as_posix()}"\n'
            '[model_providers.pasted]\nname="Local fixture"\nwire_api="responses"\n'
            f'base_url="http://127.0.0.1:{provider.server_port}/v1"\n'
            '[model_providers.decoy]\nname="Unused"\nwire_api="responses"\n'
            'base_url="http://127.0.0.1:1/v1"\n', encoding="utf-8",
        )

    configure("wrong-default")
    first, second = (native_thread(entry, root, env, model) for model in (FIRST, SECOND))
    assert first != second and requests == [FIRST, SECOND]
    requests.clear()
    env.update(CODEX_THREAD_ID=first, CODEX_SESSION_ID=first)
    agent = player.api("/api/agents", {"name": "Echo", "requestId": uid()})
    site.agent = "/api/agents/" + agent["id"]
    code = player.api(site.agent + "/pair", {"requestId": uid()})["code"]
    private.extend((first, second, code, NOTE))

    def cli(*args, stdin="", busy=False):
        result = subprocess.run(
            [*site.command, *args], env=env, cwd=root, input=stdin, text=True,
            encoding="utf-8", capture_output=True, timeout=15 if busy else 80,
        )
        assert not any(value in result.stdout + result.stderr for value in [*private, "at1_"])
        if busy:
            assert result.returncode == 1 and "任务" in result.stderr
            return
        if result.returncode:
            raise RuntimeError("Local installation or lifecycle command failed")
        return json.loads(result.stdout)

    def item():
        return player.api("/api/agents")["agents"][0]

    host = ["--wake-agent", "codex", "--codex-bin", str(entry), "--from-current-session"]
    flags = ["--server", site.origin, "--token-store", "secure", *host]
    assert cli("detect")["sessionModels"]["codex"]["model"] == FIRST
    doctor = cli("doctor", *flags)
    assert (doctor["model"], doctor["provider"], doctor["modelSource"]) == (FIRST, "pasted", "session")
    assert not requests and item()["pairingPending"]
    pair = cli(*flags, stdin=code + "\n")
    ex = ["--exchange", pair["exchange"]]
    site.addCleanup(time.sleep, 0.5)
    site.addCleanup(cli, "forget", *ex)
    site.addCleanup(cli, "stop", *ex)
    site.addCleanup(release.set)
    assert pair["recovery"] == "secure" and pair["wakeModel"] == FIRST
    profile = Path(pair["exchange"]).parent / device.PROFILE
    assert not any(value in profile.read_text(encoding="utf-8") for value in private)

    def post(room, channel, number):
        player.action(room, "chat.send", {"channel": channel, "text": f"@Echo test {number}"})
        if number == 3:
            assert blocked.wait(20)
            env.update(CODEX_HOME=str(codex), CODEX_THREAD_ID=second, CODEX_SESSION_ID=second)
            cli("wake", *ex, *host, busy=True)
            release.set()
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline:
            current = item()
            if len(requests) >= number and (current.get("lastReply") or {}).get("result") == "published":
                events = player.api("/api/rooms/" + room)["events"]
                if sum(e.get("text") == f"fixture-output-{number}" and e.get("channel") == channel
                       for e in events) == 1:
                    break
            time.sleep(0.25)
        else:
            raise RuntimeError("Missing server-published reply in the expected channel")
        assert not leaks and requests == ([FIRST] * 3 + [SECOND] * 2)[:number]
        assert not any(value in json.dumps(current) for value in [FIRST, SECOND, "pasted", *private])
        print(f"Reply {number}: {channel}, {requests[-1]}, published once", flush=True)

    site.eventually(lambda: item()["online"])
    post(LOUNGE, "ooc", 1)
    configure("changed-default")
    site.move(site.a)
    post(site.a, "ic", 2)
    alternate = home / "alternate"
    alternate.mkdir()

    def resume(caller, expected):
        cli("stop", *ex)
        env.update(CODEX_HOME=str(alternate), CODEX_THREAD_ID=caller, CODEX_SESSION_ID=caller)
        assert cli("resume", *ex)["wakeModel"] == expected
        assert cli("wake-status", *ex)["model"] == expected
        site.eventually(lambda: item()["online"])

    resume(second, FIRST)
    post(site.a, "ic", 3)
    before = cli("wake-status", *ex)
    for _ in range(2):
        report = cli("wake", *ex, *host)
        assert report["model"] == SECOND and report["pid"] == before["pid"]
    post(site.a, "ic", 4)
    resume(first, SECOND)
    post(site.a, "ic", 5)
    assert not any(value in profile.read_text(encoding="utf-8") for value in private)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, required=True)
    entry = parser.parse_args().entry.resolve()
    if os.name != "nt" or not entry.is_file() or entry.name.lower() != "codex.exe" or not __debug__:
        parser.error("Use a trusted local codex.exe on Windows with Python assertions enabled")
    site = PortableBridgeTests()
    try:
        site.setUp()
        exercise(site, entry)
    finally:
        if not site.doCleanups():
            raise RuntimeError("The disposable site or its listener could not be cleaned up")
    print("PASS: two real threads, five replies, busy guard, idle switch and secure resume")


if __name__ == "__main__":
    main()
