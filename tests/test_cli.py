"""Integration tests for the human-session CLI (``loreport_cli``).

Every test starts its own loopback server backed by a temporary SQLite file and
its own private temporary credential directory.  Nothing here touches the
running site, ``data/byoh.sqlite3`` or a real user profile.

The CLI is invoked in-process through ``loreport_cli.cli.main(argv)`` -- the
documented entry point -- so exit codes, stdout/stderr and the on-disk
credential state are all observed exactly as a user would see them.
"""
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import server  # noqa: E402
from storage import uid  # noqa: E402
from test_room import Player  # noqa: E402

PASSWORD = "local-test-pass"
EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_AUTH, EXIT_CONFIRM = 0, 1, 2, 3, 4


class Run:
    """One completed CLI invocation."""

    def __init__(self, code, out, err, argv):
        self.code = code
        self.out = out
        self.err = err
        self.argv = argv

    @property
    def json(self):
        """The single unwrapped JSON value printed on stdout."""
        lines = [line for line in self.out.splitlines() if line.strip()]
        if len(lines) != 1:
            raise AssertionError(
                f"expected exactly one stdout JSON value for {self.argv!r}, "
                f"got {self.out!r} (stderr={self.err!r})"
            )
        return json.loads(lines[0])

    @property
    def lines(self):
        """NDJSON records (``watch`` prints one projection per line)."""
        return [json.loads(line) for line in self.out.splitlines() if line.strip()]

    @property
    def error(self):
        """Diagnostics are JSON objects on stderr whenever ``--json`` is on."""
        lines = [line for line in self.err.splitlines() if line.strip()]
        if len(lines) != 1:
            raise AssertionError(
                f"expected exactly one stderr JSON value for {self.argv!r}, "
                f"got {self.err!r} (stdout={self.out!r})"
            )
        return json.loads(lines[0])

    def __repr__(self):
        return f"Run(argv={self.argv!r}, code={self.code}, out={self.out!r}, err={self.err!r})"


class _Stdin(io.StringIO):
    """Deterministic non-interactive stdin; ``isatty`` stays False."""

    def isatty(self):
        return False


def context_token(config_dir, origin, profile="default"):
    path = Path(config_dir) / "profiles.json"
    if not path.exists():
        return None
    state = json.loads(path.read_text("utf-8"))
    return (
        state.get("profiles", {})
        .get(profile, {})
        .get("origins", {})
        .get(origin, {})
        .get("token")
    )


class CLITestCase(unittest.TestCase):
    """Temporary server + isolated credential directory per test."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "cli.sqlite3"
        self.config_dir = self.root / "credentials"
        service = server.make_server("127.0.0.1", 0, self.database)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.server = service
        self.base = f"http://127.0.0.1:{service.server_port}"

    # -- CLI ---------------------------------------------------------------
    @staticmethod
    def entry():
        from loreport_cli import cli

        return cli

    def cli(self, *argv, stdin="", config=None, env=None):
        cli = self.entry()
        environment = {
            "LOREPORT_SERVER": self.base,
            "LOREPORT_CONFIG_DIR": str(self.config_dir if config is None else config),
        }
        environment.update(env or {})
        arguments = [str(item) for item in argv]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environment):
            with mock.patch.object(sys, "stdin", _Stdin(stdin)):
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli.main(arguments)
        return Run(code, out.getvalue(), err.getvalue(), arguments)

    def ok(self, *argv, **kwargs):
        run = self.cli(*argv, **kwargs)
        self.assertEqual(EXIT_OK, run.code, run)
        return run

    def fails(self, code, *argv, **kwargs):
        run = self.cli(*argv, **kwargs)
        self.assertEqual(code, run.code, run)
        self.assertEqual("", run.out, run)
        return run

    # -- server fixtures ---------------------------------------------------
    def player(self):
        return Player(self.base)

    def register_http(self, player, name, password=PASSWORD):
        return player.api("/api/register", {"name": name, "password": password})

    def register_via_cli(self, user, password=PASSWORD, profile=None):
        extra = ("--profile", profile) if profile else ()
        return self.ok(
            "auth", "register", "--user", user, "--password-stdin", "--json", *extra,
            stdin=password + "\n",
        )

    def login_via_cli(self, user, password=PASSWORD, profile=None):
        extra = ("--profile", profile) if profile else ()
        return self.ok(
            "auth", "login", "--user", user, "--password-stdin", "--json", *extra,
            stdin=password + "\n",
        )

    def new_room(self, name="观星台", ruleset=None):
        extra = ("--ruleset", ruleset) if ruleset else ()
        created = self.ok("room", "create", name, *extra, "--json")
        rid = created.json["id"]
        self.ok("use", rid, "--json")
        return rid

    def view(self):
        return self.ok("room", "show", "--json").json

    def events(self):
        return self.view()["events"]

    def seat_id(self, name):
        for seat in self.view()["seats"]:
            if seat["name"] == name:
                return seat["id"]
        raise AssertionError(f"seat {name!r} not found")

    def bridge(self, seat):
        """Open a bridge lease for an AI seat and return (fixture, lease)."""
        client = Player(self.base)
        identity = client.api("/api/bridge/identify", {"credential": seat["credential"]})
        lease = client.api(
            "/api/bridge/connect", {"credential": seat["credential"], "manifest": identity}
        )["lease"]
        return client, lease

    @staticmethod
    def bridge_jobs(client, lease):
        return client.api("/api/bridge/state", token=lease)["jobs"]

    @staticmethod
    def bridge_reply(client, lease, job, text):
        return client.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.reply",
                "job": job,
                "data": {"job": job, "text": text},
            },
            token=lease,
        )

    @staticmethod
    def bridge_answer(client, lease, request, text):
        return client.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.control_result",
                "data": {"request": request, "text": text},
            },
            token=lease,
        )


# ---------------------------------------------------------------------------
# Auth, credential isolation and origin policy
# ---------------------------------------------------------------------------
class AuthTests(CLITestCase):
    def test_register_returns_server_user_and_stores_session_privately(self):
        run = self.register_via_cli("观星人")
        self.assertEqual({"user"}, set(run.json))
        user = run.json["user"]
        self.assertEqual("观星人", user["name"])
        self.assertFalse(user["isAdmin"])
        self.assertEqual("member", user["siteRole"])
        token = context_token(self.config_dir, self.base)
        self.assertRegex(token, r"^[A-Za-z0-9_-]+$")
        self.assertNotIn(token, run.out + run.err)

    def test_status_returns_api_me_and_logout_revokes_session(self):
        self.register_via_cli("回声")
        me = self.ok("auth", "status", "--json").json
        self.assertEqual({"user", "rooms", "settings"}, set(me))
        self.assertEqual("回声", me["user"]["name"])
        self.assertEqual([], me["rooms"])
        self.assertIn("registrationsOpen", me["settings"])

        self.assertEqual({}, self.ok("auth", "logout", "--json").json)
        after = self.fails(EXIT_AUTH, "auth", "status", "--json")
        self.assertEqual(EXIT_AUTH, after.error["code"])
        self.assertFalse(context_token(self.config_dir, self.base))

    def test_login_returns_user_and_reuses_existing_account(self):
        created = self.register_http(self.player(), "旧账号")
        run = self.login_via_cli("旧账号")
        self.assertEqual({"user"}, set(run.json))
        self.assertEqual(created["user"]["id"], run.json["user"]["id"])

    def test_bad_password_exits_3_and_leaves_no_session(self):
        self.register_http(self.player(), "守夜人")
        with warnings.catch_warnings():
            warnings.simplefilter("always", DeprecationWarning)
            run = self.fails(
                EXIT_AUTH, "auth", "login", "--user", "守夜人", "--password-stdin", "--json",
                stdin="wrong-password\n",
            )
        self.assertEqual(EXIT_AUTH, run.error["code"])
        self.fails(EXIT_AUTH, "auth", "status", "--json")
        self.assertFalse(context_token(self.config_dir, self.base))

    def test_duplicate_registration_is_reported_without_session(self):
        self.register_http(self.player(), "先到者")
        run = self.fails(
            EXIT_FAIL, "auth", "register", "--user", "先到者", "--password-stdin", "--json",
            stdin=PASSWORD + "\n",
        )
        self.assertEqual(EXIT_FAIL, run.error["code"])
        self.assertFalse(context_token(self.config_dir, self.base))

    def test_credential_directories_and_profiles_are_isolated(self):
        self.register_via_cli("甲", profile="one")
        self.assertTrue(context_token(self.config_dir, self.base, "one"))
        self.fails(EXIT_AUTH, "auth", "status", "--json", "--profile", "two")

        elsewhere = self.root / "elsewhere"
        self.fails(EXIT_AUTH, "auth", "status", "--json", config=elsewhere)
        self.assertFalse((elsewhere / "profiles.json").exists())

    def test_unsafe_credential_directories_are_refused_locally(self):
        unsafe = self.root / "unsafe"
        unsafe.mkdir()
        (unsafe / ".git").mkdir()
        run = self.fails(EXIT_USAGE, "auth", "status", "--json", config=unsafe)
        self.assertEqual(EXIT_USAGE, run.error["code"])
        self.fails(EXIT_USAGE, "auth", "status", "--json", config=ROOT)

    def test_remote_http_origins_are_refused_before_any_request(self):
        for origin in (
            "http://example.com",
            "http://192.168.1.20:18765",
            "https://user:pw@example.com",
            "http://127.0.0.1:18765/room",
            "ftp://127.0.0.1",
        ):
            directory = self.root / ("never-" + str(abs(hash(origin))))
            run = self.fails(EXIT_USAGE, "auth", "status", "--json",
                             "--server", origin, config=directory)
            self.assertEqual(EXIT_USAGE, run.error["code"])
            self.assertFalse(directory.exists(), origin)

    def test_https_origin_is_accepted_and_sends_no_cookie(self):
        seen = []

        def request(connection, method, target, body=None, headers=None, **kwargs):
            host = connection.host
            seen.append((host, method, target, dict(headers or {})))
            raise ConnectionRefusedError(10061, "refused")

        with mock.patch.object(http.client.HTTPSConnection, "request", request):
            run = self.fails(
                EXIT_FAIL, "auth", "status", "--json",
                "--server", "https://loreport.example.com",
                config=self.root / "https",
            )
        self.assertNotIn("HTTP 服务器仅允许", run.error["error"])
        self.assertEqual(1, len(seen), "the HTTPS origin was never dialled")
        host, method, target, headers = seen[0]
        self.assertEqual("loreport.example.com", host)
        self.assertEqual("GET", method)
        self.assertEqual("/api/me", target)
        self.assertNotIn("Cookie", headers)

    def test_usage_errors_exit_2(self):
        for argv, stdin in (
            (("auth", "register", "--json", "--password-stdin"), PASSWORD + "\n"),
            (("auth", "login", "--user", "x", "--json"), ""),
            (("auth", "nosuch", "--json"), ""),
            (("room", "settings", "--json", "--listen", "loud"), ""),
            (("--timeout", "-1", "auth", "status", "--json"), ""),
            (("--profile", "bad name", "auth", "status", "--json"), ""),
        ):
            self.fails(EXIT_USAGE, *argv, stdin=stdin)

    def test_unreachable_server_exits_1(self):
        import socket

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        run = self.fails(
            EXIT_FAIL, "auth", "status", "--json", "--server", f"http://127.0.0.1:{port}",
            config=self.root / "unreachable",
        )
        self.assertEqual(EXIT_FAIL, run.error["code"])

    def test_passwords_never_leak_through_argv_diagnostics(self):
        run = self.cli("auth", "register", "--user", "秘密账号", "--password-stdin",
                       "sup3r-secret", "--json")
        self.assertEqual(EXIT_USAGE, run.code, run)
        self.assertNotIn("sup3r-secret", run.out + run.err)

    def test_global_flags_are_accepted_anywhere_on_the_command_line(self):
        self.register_via_cli("全局位")
        self.assertEqual("全局位", self.ok("--json", "auth", "status").json["user"]["name"])
        rid = self.ok("room", "--json", "create", "中场位").json["id"]
        self.assertEqual({"room": rid}, self.ok("use", rid, "--json").json)
        self.assertEqual(rid, self.ok("room", "show", "--json").json["id"])


# ---------------------------------------------------------------------------
# Rooms, chat, timeline
# ---------------------------------------------------------------------------
class RoomTests(CLITestCase):
    def setUp(self):
        super().setUp()
        self.user = self.register_via_cli("房主").json["user"]

    def test_room_create_use_show_and_settings(self):
        created = self.ok("room", "create", "观星台", "--ruleset", "coc", "--json")
        self.assertEqual({"id", "ruleset"}, set(created.json))
        self.assertEqual("coc", created.json["ruleset"])
        rid = created.json["id"]

        self.assertEqual({"room": rid}, self.ok("use", rid, "--json").json)
        shown = self.view()
        self.assertEqual(rid, shown["id"])
        self.assertEqual("coc", shown["ruleset"])
        self.assertEqual("CoC", shown["settings"]["rule"])
        self.assertEqual(
            {"draftSeats", "pendingDrafts", "activeScene", "combat"}, set(shown["summary"])
        )

        self.assertEqual({}, self.ok("room", "settings", "--ruleset", "dnd", "--json").json)
        changed = self.view()
        self.assertEqual("dnd", changed["ruleset"])
        self.assertEqual("D&D", changed["settings"]["rule"])

    def test_room_create_rejects_invalid_ruleset_as_usage_error(self):
        self.fails(EXIT_USAGE, "room", "create", "坏规则", "--ruleset", "shadowrun", "--json")

    def test_room_settings_without_changes_reports_settings(self):
        self.new_room("静默房")
        run = self.ok("room", "settings", "--json")
        self.assertEqual("custom", run.json["ruleset"])
        self.assertEqual("通用", run.json["rule"])
        self.assertEqual(False, run.json["frozen"])

    def test_room_settings_freezes_and_unfreezes(self):
        self.new_room("冰封塔")
        self.assertEqual({}, self.ok("room", "settings", "--freeze", "--json").json)
        self.assertTrue(self.view()["settings"]["frozen"])
        self.ok("room", "settings", "--unfreeze", "--json")
        self.assertFalse(self.view()["settings"]["frozen"])

    def test_watch_once_emits_exactly_one_projection_line(self):
        rid = self.new_room("观潮")
        self.ok("say", "第一次发言。", "--json")
        run = self.ok("room", "watch", "--once", "--json")
        self.assertEqual(1, len(run.lines), run.out)
        projection = run.lines[0]
        self.assertEqual("snapshot", projection["type"])
        self.assertEqual(rid, projection["state"]["id"])
        self.assertFalse(projection["eventsDelta"])
        self.assertIn("第一次发言。", [e["text"] for e in projection["events"]])

    def test_watch_once_since_current_revision_reports_unchanged(self):
        self.new_room("追版本")
        revision = self.view()["revision"]
        projection = self.ok(
            "room", "watch", "--once", "--since", revision, "--json"
        ).lines[0]
        self.assertEqual("unchanged", projection["type"])
        self.assertEqual(revision, projection["revision"])
        self.assertEqual([], projection["events"])

    def test_say_and_ooc_land_in_the_shared_timeline(self):
        rid = self.new_room("长街")
        self.assertIsInstance(self.ok("say", "我推开门。", "--json").json["id"], int)
        self.assertIsInstance(self.ok("ooc", "我去倒杯水。", "--json").json["id"], int)

        observer = self.player()
        self.register_http(observer, "同席")
        observer.api("/api/join", {"invite": self.view()["invite"]})
        snapshot = observer.api(f"/api/rooms/{rid}")
        texts = {e["channel"]: e["text"] for e in snapshot["events"]}
        self.assertEqual("我推开门。", texts["ic"])
        self.assertEqual("我去倒杯水。", texts["ooc"])

    def test_say_rejects_empty_text_and_mixed_sources(self):
        self.new_room("空房")
        self.fails(EXIT_USAGE, "say", "--json")
        self.fails(EXIT_USAGE, "say", "你好", "--stdin", "--json", stdin="再来一句\n")

    def test_timeline_edit_hide_restore_and_revise(self):
        self.new_room("修订房")
        event = self.ok("say", "天亮了（骰运真好）", "--json").json["id"]
        start = next(e for e in self.events() if e["id"] == event)

        self.fails(EXIT_CONFIRM, "timeline", "edit", event, "--hide", "--json")
        self.assertEqual(
            {}, self.ok("timeline", "edit", event, "--hide", "--yes", "--json").json
        )
        hidden = next(e for e in self.events() if e["id"] == event)
        self.assertTrue(hidden["hidden"])
        self.assertEqual("", hidden["text"])

        self.ok("timeline", "edit", event, "--restore", "--yes", "--json")
        restored = next(e for e in self.events() if e["id"] == event)
        self.assertFalse(restored["hidden"])
        self.assertEqual("天亮了（骰运真好）", restored["text"])

        self.ok("timeline", "edit", event, "--text", "傍晚了", "--yes", "--json")
        revised = next(e for e in self.events() if e["id"] == event)
        self.assertEqual("傍晚了", revised["text"])
        self.assertEqual(start["version"] + 3, revised["version"])

    def test_action_id_replay_is_idempotent_and_tampering_is_rejected(self):
        self.new_room("回执房")
        first = self.ok("say", "只发生一次。", "--action-id", "fixed-action-1", "--json")
        replay = self.ok("say", "只发生一次。", "--action-id", "fixed-action-1", "--json")
        self.assertEqual(first.json["id"], replay.json["id"])
        self.assertEqual(1, len([e for e in self.events() if e["text"] == "只发生一次。"]))
        tampered = self.fails(
            EXIT_FAIL, "say", "同样 ID 不同内容。", "--action-id", "fixed-action-1", "--json"
        )
        self.assertIn("参数", tampered.error["error"])

    def test_duplicate_seat_names_are_reported_as_ambiguous(self):
        self.new_room("重名房")
        first = self.ok("seat", "add", "记录者", "--json").json
        second = self.ok("seat", "add", "记录者", "--json").json
        self.assertNotEqual(first["seat"], second["seat"])
        run = self.fails(EXIT_USAGE, "ai", "wake", "记录者", "--json")
        self.assertIn("重名", run.error["error"])
        woken = self.ok("ai", "wake", first["seat"], "--json").json
        self.assertIs(woken["woken"], False)
        self.assertIn("离线", woken["reason"])

    def test_archive_requires_confirmation_and_blocks_ic(self):
        self.new_room("终章")
        self.fails(EXIT_CONFIRM, "room", "archive", "--json")
        self.assertEqual({}, self.ok("room", "archive", "--yes", "--json").json)
        self.assertTrue(self.view()["archived"])
        self.fails(EXIT_FAIL, "say", "场内已停。", "--json")
        self.ok("ooc", "场外继续。", "--json")
        self.ok("room", "archive", "--restore", "--yes", "--json")
        self.assertFalse(self.view()["archived"])
        self.ok("say", "重新开场。", "--json")


# ---------------------------------------------------------------------------
# Seats, AI wake, drafts and lobby agents
# ---------------------------------------------------------------------------
class SeatTests(CLITestCase):
    def setUp(self):
        super().setUp()
        self.register_via_cli("主持")
        self.rid = self.new_room("星图")

    def test_seat_list_and_update(self):
        created = self.ok("seat", "add", "星", "--role", "pl", "--json").json
        self.assertEqual({"seat", "credential"}, set(created))
        self.assertEqual(
            {}, self.ok("seat", "update", created["seat"], "--name", "新月", "--json").json
        )
        self.assertIn("新月", [s["name"] for s in self.ok("seat", "list", "--json").json])

    def test_seat_credential_rotation_requires_confirmation(self):
        created = self.ok("seat", "add", "换钥", "--json").json
        self.fails(EXIT_CONFIRM, "seat", "key", created["seat"], "--json")
        rotated = self.ok("seat", "key", created["seat"], "--yes", "--json").json
        self.assertEqual(created["seat"], rotated["seat"])
        self.assertNotEqual(created["credential"], rotated["credential"])

    def test_ai_wake_creates_a_manual_job_for_the_seat(self):
        seat = self.ok("seat", "add", "回声", "--json").json
        client, lease = self.bridge(seat)
        woken = self.ok("ai", "wake", seat["seat"], "--json").json
        self.assertIs(woken["woken"], True)
        jobs = self.bridge_jobs(client, lease)
        self.assertEqual(1, len(jobs))
        self.assertEqual(woken["job"], jobs[0]["id"])
        self.assertEqual("manual", jobs[0]["wakeReason"])
        self.assertEqual(seat["seat"], jobs[0]["seat"])

    def test_mention_in_ic_wakes_only_the_named_ai(self):
        quiet = self.ok("seat", "add", "旁观", "--json").json
        named = self.ok("seat", "add", "回声", "--json").json
        quiet_client, quiet_lease = self.bridge(quiet)
        named_client, named_lease = self.bridge(named)
        self.ok("say", "@回声 请回答。", "--json")
        self.assertEqual([], self.bridge_jobs(quiet_client, quiet_lease))
        jobs = self.bridge_jobs(named_client, named_lease)
        self.assertEqual("mention", jobs[0]["wakeReason"])

    def test_ai_freeze_and_unfreeze_are_room_settings(self):
        self.ok("ai", "freeze", "--json")
        self.assertTrue(self.view()["settings"]["frozen"])
        self.ok("ai", "unfreeze", "--json")
        self.assertFalse(self.view()["settings"]["frozen"])

    def test_draft_approve_and_reject_flow(self):
        seat = self.ok("seat", "add", "起草者", "--json").json
        self.ok("seat", "update", seat["seat"], "--draft", "--json")
        client, lease = self.bridge(seat)

        self.ok("say", "@起草者 请拟一句。", "--json")
        (job,) = self.bridge_jobs(client, lease)
        self.bridge_reply(client, lease, job["id"], "这是草稿正文。")
        drafts = self.ok("draft", "list", "--json").json
        self.assertEqual(1, len(drafts))
        self.assertEqual("这是草稿正文。", drafts[0]["text"])
        self.assertNotIn("这是草稿正文。", [e["text"] for e in self.events()])

        self.assertEqual({}, self.ok("draft", "reject", drafts[0]["id"], "--json").json)
        self.assertEqual([], self.ok("draft", "list", "--json").json)

        self.ok("say", "@起草者 再拟一句。", "--json")
        (job,) = self.bridge_jobs(client, lease)
        self.bridge_reply(client, lease, job["id"], "会被通过的正文。")
        draft = self.ok("draft", "list", "--json").json[0]
        self.assertEqual(
            {}, self.ok("draft", "approve", draft["id"], "--text", "改过的正文。", "--json").json
        )
        self.assertEqual([], self.ok("draft", "list", "--json").json)
        self.assertIn("改过的正文。", [e["text"] for e in self.events()])

    def test_agent_create_assign_and_return_to_lounge(self):
        agent = self.ok("agent", "create", "大厅回声", "--json").json
        self.assertEqual("大厅回声", agent["name"])
        assigned = self.ok("agent", "assign", agent["id"], "--json").json
        self.assertEqual(self.rid, assigned["activeRoom"])
        back = self.ok("agent", "unassign", agent["id"], "--json").json
        self.assertEqual("0" * 24, back["activeRoom"])
        listed = self.ok("agent", "list", "--json").json
        self.assertEqual([agent["id"]], [a["id"] for a in listed["agents"]])


# ---------------------------------------------------------------------------
# History, exports and private boundaries
# ---------------------------------------------------------------------------
class ExportTests(CLITestCase):
    def setUp(self):
        super().setUp()
        self.register_via_cli("房主")
        self.rid = self.new_room("战报房")

    def joined(self, name):
        player = self.player()
        self.register_http(player, name)
        player.api("/api/join", {"invite": self.view()["invite"]})
        return player, player.api(f"/api/rooms/{self.rid}")["me"]["id"]

    def send(self, player, seat, text, channel="ic"):
        return player.api(
            f"/api/rooms/{self.rid}/action",
            {"id": uid(), "op": "chat.send", "data": {"channel": channel, "text": text}},
        )

    def test_history_returns_event_array_with_filters(self):
        first = self.ok("say", "第一条。", "--json").json["id"]
        second = self.ok("ooc", "第二条。", "--json").json["id"]
        self.ok("roll", "1d6", "--json")
        everything = self.ok("chat", "history", "--all", "--json").json
        self.assertIsInstance(everything, list)
        self.assertEqual([first, second], [e["id"] for e in everything][:2])
        self.assertIn("system", {e["channel"] for e in everything})

        self.assertEqual(
            [first], [e["id"] for e in self.ok(
                "chat", "history", "--all", "--channel", "ic", "--json").json]
        )
        self.assertEqual(
            [second], [e["id"] for e in self.ok(
                "chat", "history", "--all", "--channel", "ooc", "--json").json]
        )
        windowed = self.ok(
            "chat", "history", "--all", "--from-id", first, "--to-id", second, "--json"
        ).json
        self.assertEqual([first, second], [e["id"] for e in windowed])
        self.assertNotIn(
            "system",
            {e["channel"] for e in self.ok("chat", "history", "--all", "--no-system", "--json").json},
        )
        self.assertEqual(1, len(self.ok("chat", "history", "--limit", "1", "--json").json))
        self.fails(EXIT_USAGE, "chat", "history", "--all", "--from-id", second,
                   "--to-id", first, "--json")

    def test_history_time_window(self):
        first = self.ok("say", "早。", "--json").json["id"]
        second = self.ok("say", "晚。", "--json").json["id"]
        events = {e["id"]: e for e in self.events()}
        cut = events[second]["at"]

        def ids(*extra):
            return [e["id"] for e in self.ok(
                "chat", "history", "--all", *extra, "--json").json]

        # Bounds are inclusive: --before cut still contains the second event.
        self.assertEqual([first, second], ids("--before", cut))
        self.assertEqual([first], ids("--before", cut - 1))
        self.assertEqual([second], ids("--after", cut))
        self.assertIn(first, ids("--after", events[first]["at"] - 1))
        self.assertIn(second, ids("--before", cut + 100000))
        self.fails(EXIT_USAGE, "chat", "history", "--all", "--after", cut,
                   "--before", cut - 1, "--json")

    def test_log_export_formats(self):
        self.ok("say", "公开场内。")
        self.ok("say", "括号里的（小声）。")
        self.ok("roll", "1d6", "--json")

        story = self.ok("log", "export", "--format", "md", "--mode", "story", "--json").json
        self.assertIn("# 战报房", story)
        self.assertIn("公开场内。", story)
        self.assertNotIn("小声", story)
        self.assertNotIn("掷出", story)

        text = self.ok("log", "export", "--format", "txt", "--mode", "full", "--json").json
        self.assertIn("小声", text)
        self.assertIn("system", text)

        events = self.ok("log", "export", "--format", "json", "--mode", "full", "--json").json
        self.assertIsInstance(events, list)
        self.assertTrue(all("channel" in e for e in events))
        self.assertIn("system", {e["channel"] for e in events})

        jsonl = self.ok("log", "export", "--format", "jsonl", "--mode", "story",
                        "--json").json
        self.assertTrue(jsonl)
        self.assertTrue(all(e["channel"] == "ic" for e in jsonl))
        self.assertNotIn("小声", json.dumps(jsonl, ensure_ascii=False))

        self.assertEqual(
            [e for e in events if e["channel"] == "ic"],
            self.ok("log", "export", "--format", "json", "--channel", "ic", "--json").json,
        )
        self.assertEqual(
            [e for e in events if e["channel"] != "system"],
            self.ok("log", "export", "--format", "json", "--no-system", "--json").json,
        )
        self.fails(EXIT_USAGE, "log", "export", "--json", "--from-id", 9, "--to-id", 3)

    def test_html_export_is_byte_identical_to_the_authoritative_export(self):
        self.ok("say", "公开场内。")
        self.ok("say", "括号里的（小声）。")
        witness = self.player()
        self.register_http(witness, "见证")
        witness.api("/api/join", {"invite": self.view()["invite"]})

        for mode in ("full", "story"):
            path = self.root / f"{mode}.html"
            result = self.ok(
                "log", "export", "--format", "html", "--mode", mode, "--out", str(path), "--json"
            ).json
            self.assertEqual({"path"}, set(result))
            authoritative = witness.api(f"/api/rooms/{self.rid}/export?mode={mode}")
            self.assertEqual(authoritative, path.read_bytes())

        constrained = self.root / "ic-only.html"
        self.ok("log", "export", "--format", "html", "--out", str(constrained),
                "--channel", "ic", "--json")
        self.assertNotEqual(
            witness.api(f"/api/rooms/{self.rid}/export?mode=full"), constrained.read_bytes()
        )

    def test_stats_and_out_file(self):
        self.ok("say", "统计我。")
        out = self.root / "stats.md"
        result = self.ok(
            "log", "export", "--format", "md", "--stats", "--out", str(out), "--json"
        ).json
        self.assertEqual({"path", "stats"}, set(result))
        self.assertGreaterEqual(result["stats"]["count"], 1)
        self.assertIn("byIdentity", result["stats"])
        self.assertIn("bySeat", result["stats"])
        self.assertIn("统计我。", out.read_text("utf-8"))

    def test_private_threads_are_only_exported_when_authorized(self):
        alice, alice_seat = self.joined("爱丽丝")
        bob, bob_seat = self.joined("鲍勃")
        channel = alice.api(
            f"/api/rooms/{self.rid}/action",
            {"id": uid(), "op": "thread.create",
             "data": {"members": [bob_seat], "text": "这句只给密友。"}},
        )["channel"]
        self.assertTrue(channel.startswith("dm/"))
        self.ok("say", "这句能进战报。", "--json")

        # KO with listen=read may read the private thread in its own projection.
        visible = self.view()
        self.assertIn("这句只给密友。", json.dumps(visible, ensure_ascii=False))
        full = self.ok("log", "export", "--format", "json", "--mode", "full", "--json").json
        self.assertIn("这句只给密友。", [e["text"] for e in full])

        # Public HTML and story never carry private threads.
        for mode in ("full", "story"):
            path = self.root / f"private-{mode}.html"
            self.ok("log", "export", "--format", "html", "--mode", mode,
                    "--out", str(path), "--json")
            self.assertNotIn("这句只给密友。", path.read_text("utf-8"))
        story = self.ok("log", "export", "--format", "txt", "--mode", "story", "--json").json
        self.assertNotIn("这句只给密友。", story)

        # listen=off removes the private thread from the KO projection and export.
        self.ok("room", "settings", "--listen", "off", "--json")
        self.assertNotIn(
            "这句只给密友。", json.dumps(self.view(), ensure_ascii=False)
        )
        self.assertNotIn(
            "这句只给密友。",
            self.ok("log", "export", "--format", "json", "--mode", "full", "--json").json,
        )

    def test_seat_filtered_history_only_shows_that_seat(self):
        self.ok("say", "主持发言。")
        player, seat = self.joined("玩家")
        self.send(player, seat, "玩家发言。")
        player_only = self.ok(
            "chat", "history", "--all", "--seat", seat, "--json"
        ).json
        self.assertEqual(["玩家发言。"], [e["text"] for e in player_only])
        host_only = self.ok(
            "chat", "history", "--all", "--seat", self.view()["me"]["id"], "--json"
        ).json
        self.assertIn("主持发言。", [e["text"] for e in host_only])
        self.assertNotIn("玩家发言。", [e["text"] for e in host_only])


class VolumeTests(CLITestCase):
    """>500 authorized events and >512 KiB, all served by one human GET."""

    COUNT = 520
    BODY = "雾从海上来。" * 100  # 600 characters, so the payload also exceeds 512 KiB

    def setUp(self):
        super().setUp()
        self.register_via_cli("房主")
        self.rid = self.new_room("长卷")
        writer = self.player()
        self.register_http(writer, "记录员")
        writer.api("/api/join", {"invite": self.view()["invite"]})
        for index in range(self.COUNT):
            writer.api(
                f"/api/rooms/{self.rid}/action",
                {
                    "id": uid(),
                    "op": "chat.send",
                    "data": {"channel": "ic", "text": f"{index:03d} {self.BODY}"},
                },
            )
        self.peer = self.player()
        self.register_http(self.peer, "密友")
        self.peer.api("/api/join", {"invite": self.view()["invite"]})

    def test_history_returns_every_authorized_event_without_bridge_paging(self):
        events = self.ok("chat", "history", "--all", "--json").json
        self.assertEqual(self.COUNT, len(events))
        self.assertEqual(list(range(1, self.COUNT + 1)), [e["id"] for e in events])
        self.assertGreater(len(json.dumps(events, ensure_ascii=False).encode()), 512 * 1024)
        self.assertEqual(self.COUNT, len(
            self.ok("chat", "history", "--all", "--channel", "ic", "--json").json
        ))
        window = self.ok(
            "chat", "history", "--all", "--from-id", 10, "--to-id", 20, "--json"
        ).json
        self.assertEqual(list(range(10, 21)), [e["id"] for e in window])
        self.assertEqual(5, len(self.ok("chat", "history", "--limit", "5", "--json").json))
        self.fails(EXIT_USAGE, "chat", "history", "--all", "--limit", "5", "--json")

    def test_watch_once_projects_the_complete_room_after_the_revision(self):
        revision = self.view()["revision"]
        projection = self.ok(
            "room", "watch", "--once", "--since", revision, "--json"
        ).lines[0]
        self.assertEqual("unchanged", projection["type"])

        projection = self.ok("room", "watch", "--once", "--since", 0, "--json").lines[0]
        self.assertEqual(self.COUNT, len(projection["events"]))
        self.assertEqual(revision, projection["revision"])
        self.assertGreaterEqual(projection["revision"], self.COUNT)

    def test_html_export_stays_byte_identical_and_story_filters(self):
        path = self.root / "volume.html"
        self.ok("log", "export", "--format", "html", "--out", str(path), "--json")
        authoritative = self.peer.api(f"/api/rooms/{self.rid}/export?mode=full")
        self.assertEqual(authoritative, path.read_bytes())

        story = self.root / "volume-story.html"
        self.ok("log", "export", "--format", "html", "--mode", "story",
                "--out", str(story), "--json")
        self.assertEqual(
            self.peer.api(f"/api/rooms/{self.rid}/export?mode=story"), story.read_bytes()
        )

        jsonl = self.ok("log", "export", "--format", "jsonl", "--mode", "story",
                        "--json").json
        self.assertEqual(self.COUNT, len(jsonl))


# ---------------------------------------------------------------------------
# Play: dice, combat, sheets, scenes, modules, audio
# ---------------------------------------------------------------------------
class PlayTests(CLITestCase):
    def setUp(self):
        super().setUp()
        self.register_via_cli("主持")
        self.new_room("工具台")

    def test_roll_reports_the_server_result(self):
        rolled = self.ok("roll", "2d6+3", "--label", "开锁", "--json").json
        self.assertEqual({"id", "total", "result", "expression"}, set(rolled))
        self.assertEqual("2d6+3", rolled["expression"])
        self.assertGreaterEqual(rolled["total"], 5)
        self.assertLessEqual(rolled["total"], 15)
        self.ok("roll", "1d6", "--label", "突袭", "--json")
        self.assertEqual("突袭", self.view()["game"]["rolls"][-1]["label"])
        self.fails(EXIT_USAGE, "roll", "--bonus", "1", "--json")

    def test_combat_round_flow(self):
        self.assertEqual({}, self.ok("combat", "start", "--json").json)
        self.assertEqual({}, self.ok("combat", "add", "守卫", "--score", "12", "--json").json)
        self.ok("combat", "add", "地精", "--score", "8", "--json")
        status = self.ok("combat", "status", "--json").json
        self.assertEqual("combat", status["mode"])
        self.assertEqual(1, status["round"])
        self.assertEqual(["守卫", "地精"], [u["name"] for u in status["initiative"]])

        self.ok("combat", "initiative-auto", "--json")
        self.ok("combat", "next", "--json")
        self.assertEqual({}, self.ok("combat", "focus", "守卫", "--json").json)
        focused = self.ok("combat", "status", "--json").json
        current = next(u for u in focused["initiative"] if u["id"] == focused["current"])
        self.assertEqual("守卫", current["name"])
        self.assertEqual({}, self.ok("combat", "end-turn", "--json").json)
        self.ok("combat", "end", "--json")
        self.assertEqual("free", self.ok("combat", "status", "--json").json["mode"])

    def test_sheet_create_st_show_and_change(self):
        self.ok("sheet", "create", "旅人", "--json")
        self.ok("sheet", "st", "力量60敏捷50", "--json")
        shown = self.ok("sheet", "show", "旅人", "--json").json
        self.assertEqual({"力量": 60, "敏捷": 50}, shown["core"])
        self.ok("sheet", "change", "旅人", "--kind", "core", "--key", "HP",
                "--action", "set", "--value", "12", "--json")
        self.assertEqual(12, self.ok("sheet", "show", "旅人", "--json").json["core"]["HP"])
        self.assertIn("旅人", [c["name"] for c in self.ok("sheet", "list", "--json").json])
        self.fails(EXIT_USAGE, "sheet", "show", "不存在", "--json")

    def test_scene_create_settings_and_map_download(self):
        scene = self.ok("scene", "create", "码头", "--kind", "map", "--json").json["id"]
        self.assertEqual({"ok": True}, self.ok("scene", "activate", scene, "--json").json)
        self.assertEqual(
            {"ok": True},
            self.ok("scene", "settings", scene, "--grid", "hex", "--fog", "--json").json,
        )
        shown = self.ok("scene", "show", "码头", "--json").json
        self.assertEqual("hex", shown["grid"])
        self.assertTrue(shown["fog"])

        out = self.root / "map.png"
        result = self.ok("scene", "map-download", scene, "--out", str(out), "--json").json
        self.assertEqual({"scene", "path", "bytes"}, set(result))
        self.assertTrue(out.read_bytes().startswith(b"\x89PNG"))
        board = self.ok("scene", "create", "线索板", "--kind", "board", "--json").json["id"]
        self.assertIn(board, [s["id"] for s in self.ok("scene", "list", "--json").json["items"]])

    def test_module_save_from_file_and_show(self):
        manual = self.root / "module.md"
        manual.write_text("# 第一章\n\n雾从海上来。\n", "utf-8")
        saved = self.ok("module", "save", "雾港", "--file", str(manual), "--json").json
        # The server trims trailing whitespace from module bodies.
        self.assertEqual(
            "# 第一章\n\n雾从海上来。",
            self.ok("module", "show", "雾港", "--json").json["text"],
        )
        self.ok("module", "save", "雾港", "--id", saved["id"], "--text", "改写。", "--json")
        self.assertEqual("改写。", self.ok("module", "show", "雾港", "--json").json["text"])
        self.fails(EXIT_USAGE, "module", "save", "--json")
        self.fails(EXIT_CONFIRM, "module", "delete", "雾港", "--json")
        self.ok("module", "delete", "雾港", "--yes", "--json")
        self.assertEqual([], self.ok("module", "list", "--json").json)

    def test_audio_upload_effect_and_download(self):
        track = self.root / "theme.wav"
        track.write_bytes(b"RIFF\x00\x00\x00\x00WAVEdata\x00" * 2)
        self.assertEqual(
            {}, self.ok("audio", "set", "--file", str(track), "--playing", "--json").json
        )
        audio = self.view()["audio"]
        self.assertTrue(audio["playing"])
        key = audio["track"].rsplit("/", 1)[-1]
        out = self.root / "out.wav"
        self.assertEqual(
            {"path", "bytes"},
            set(self.ok("audio", "download", key, "--out", str(out), "--json").json),
        )
        self.assertEqual(track.read_bytes(), out.read_bytes())
        self.assertEqual({}, self.ok("audio", "effect", "--file", str(track), "--json").json)
        self.assertTrue(self.view()["audio"].get("effect"))
        self.fails(EXIT_USAGE, "audio", "download", "not-a-hash", "--out", str(out), "--json")


# ---------------------------------------------------------------------------
# Private control receipts and --wait matching
# ---------------------------------------------------------------------------
class ControlTests(CLITestCase):
    def setUp(self):
        super().setUp()
        self.register_via_cli("管理员")
        self.new_room("终端房")
        seat = self.ok("seat", "add", "终端", "--json").json
        self.seat = seat["seat"]
        self.bridge_client, self.lease = self.bridge(seat)

    def control_state(self):
        return self.bridge_client.api("/api/bridge/state", token=self.lease)["control"]

    def test_control_request_is_private_and_reaches_the_bridge(self):
        result = self.ok(
            "control", "host", "read", self.seat, "--path", "notes.txt", "--json"
        ).json
        self.assertEqual({"id"}, set(result))
        pending = self.control_state()
        self.assertEqual(1, len(pending))
        self.assertEqual("host.read", pending[0]["operation"])
        self.assertEqual("pending", pending[0]["status"])
        self.assertNotIn("notes.txt", json.dumps(self.events(), ensure_ascii=False))

    def test_replays_reuse_the_request_id_and_wait_matches_only_that_request(self):
        first = self.ok(
            "control", "host", "read", self.seat, "--path", "first.txt",
            "--action-id", "control-A", "--json",
        ).json["id"]
        second = self.ok(
            "control", "host", "read", self.seat, "--path", "second.txt",
            "--action-id", "control-B", "--json",
        ).json["id"]
        self.assertNotEqual(first, second)
        replay = self.ok(
            "control", "host", "read", self.seat, "--path", "first.txt",
            "--action-id", "control-A", "--json",
        ).json
        self.assertEqual(first, replay["id"])

        self.bridge_answer(self.bridge_client, self.lease, second, "错误的回执")
        self.bridge_answer(self.bridge_client, self.lease, first, "正确的回执")

        waited = self.ok(
            "control", "host", "read", self.seat, "--path", "first.txt",
            "--action-id", "control-A", "--wait", "--json", "--timeout", "15",
        ).json
        self.assertEqual(first, waited["id"])
        self.assertEqual(self.seat, waited["seat"])
        self.assertEqual("host.read", waited["operation"])
        self.assertEqual("done", waited["status"])
        self.assertEqual("正确的回执", waited["result"])
        self.assertNotIn("错误的回执", json.dumps(waited, ensure_ascii=False))

    def test_control_writes_require_confirmation_and_relative_paths(self):
        self.fails(
            EXIT_CONFIRM, "control", "memory", "write", self.seat,
            "--path", "notes.md", "--content", "秘密", "--json",
        )
        self.assertEqual([], self.control_state())
        for path in ("/etc/passwd", "C:\\Windows\\win.ini", "../escape.txt"):
            self.fails(
                EXIT_USAGE, "control", "host", "read", self.seat, "--path", path, "--json"
            )


class SurfaceTests(CLITestCase):
    def test_card_import_confirm_and_cancel(self):
        kp, player = self.player(), self.player()
        self.register_http(kp, "审批主持")
        self.register_http(player, "卡库玩家")
        self.login_via_cli("卡库玩家")
        rid = kp.api("/api/rooms", {"name": "卡库团", "ruleset": "coc"})["id"]
        path = "/api/rooms/" + rid
        player.api("/api/join", {"invite": kp.api(path)["invite"]})
        player.action(rid, "game.card_create", {"name": "原卡"})
        cid = player.api("/api/characters", {"name": "替换卡", "ruleset": "coc"})["card"]["id"]
        preview = player.api(path + "/card-import/preview", {"characterId": cid})
        data = {
            "characterId": cid, "replace": True,
            "expectedExistingDigest": preview["existingCard"]["digest"],
            "expectedSourceVersion": preview["source"]["version"],
            "expectedRoomRuleset": preview["room"]["ruleset"],
            "expectedRequiresApproval": preview["requiresApproval"],
        }
        args = ("action", rid, "game.card_import", "--data", json.dumps(data), "--json")
        self.fails(EXIT_CONFIRM, *args)
        self.assertFalse(player.api(path)["game"]["requests"])
        req = self.ok(*args, "--yes").json["requestId"]
        cancelled = self.ok(
            "action", rid, "game.request_cancel", "--data", json.dumps({"id": req}), "--json"
        ).json
        self.assertEqual(cancelled["cancelled"], req)
        self.assertEqual(player.api(path)["game"]["cards"][0]["name"], "原卡")

    def test_ops_lists_commands_and_actions(self):
        self.register_via_cli("操作")
        result = self.ok("ops", "--json").json
        self.assertIn("room list", result["commands"])
        self.assertIn("chat send", result["commands"])
        self.assertNotIn("room", result["commands"])
        self.assertIn("chat.send", result["ops"])
        self.assertIn("control.request", result["ops"])
        self.assertIn("timeline.edit", result["requiresConfirmation"])
        self.assertIn("host.write", result["controlWrites"])

    def test_action_passthrough_uses_the_raw_route(self):
        self.register_via_cli("直通")
        self.new_room("直通房")
        result = self.ok(
            "action", "chat.send", "--data", '{"channel":"ic","text":"直通发言。"}', "--json"
        ).json
        self.assertIsInstance(result["id"], int)
        self.assertIn("直通发言。", [e["text"] for e in self.events()])
        self.fails(EXIT_USAGE, "action", "not.an.operation", "--json")



class CommandBoundaryTests(CLITestCase):
    def test_seat_pair_and_lobby_pair_use_separate_http_contracts(self):
        self.register_via_cli("管理员")
        self.new_room("场地")
        seat = self.ok("seat", "add", "本桌 AI", "--json").json["seat"]
        code = self.ok("seat", "pair", seat, "--yes", "--json").json
        self.assertEqual(code["seat"], seat)
        self.assertTrue(code["code"])
        agent = self.ok("agent", "create", "大厅 AI", "--json").json["id"]
        paired = self.ok("agent", "pair", agent, "--yes", "--json").json
        self.assertTrue(paired["code"].startswith("a1_"))
        self.assertNotEqual(code["code"], paired["code"])

    def test_json_change_targets_the_named_card_and_single_roll_settles_my_card(self):
        self.register_via_cli("记录人")
        self.new_room("规则桌")
        self.ok("sheet", "create", "本人卡", "--json")
        self.ok("sheet", "st", ".st HP12", "--json")
        self.ok("sheet", "create", "向导", "--npc", "--no-seat", "--json")
        self.ok("sheet", "change", "向导", "--stdin", "--json",
                stdin='{"kind":"core","key":"HP","value":7}')
        self.assertEqual(self.ok("sheet", "show", "向导", "--json").json["core"]["HP"], 7)
        self.assertEqual(self.ok("sheet", "show", "本人卡", "--json").json["core"]["HP"], 12)
        roll = self.ok("roll", "1d4", "--json").json
        self.ok("sheet", "settle", roll["id"], "--json")
        self.assertEqual(self.ok("sheet", "show", "本人卡", "--json").json["core"]["HP"], 12 - roll["total"])

    def test_generic_confirmation_applies_before_any_write(self):
        self.register_via_cli("主持")
        self.new_room("确认")
        before = self.view()["revision"]
        for op, body in [
            ("room.archive", {"archived": True}),
            ("module.delete", {"id": "absent"}),
            ("timeline.edit", {"event": 1, "hide": True}),
            *(("control.request", {"operation": operation, "seat": "absent"})
              for operation in ("memory.write", "persona.rollback", "host.write", "host.delete")),
        ]:
            with self.subTest(op=op, operation=body.get("operation")):
                self.fails(EXIT_CONFIRM, "action", op, "--data-stdin", "--json", stdin=json.dumps(body))
        self.assertEqual(self.view()["revision"], before)
        self.fails(EXIT_USAGE, "action", "bridge.control_result", "--yes", "--json")
        self.fails(EXIT_USAGE, "action", "/api/admin/settings", "--yes", "--json")

    def test_real_module_without_site_packages_and_session_revocation(self):
        import subprocess
        import urllib.request
        from http.cookies import SimpleCookie

        self.register_via_cli("终端用户")
        env = {**os.environ, "LOREPORT_CONFIG_DIR": str(self.config_dir), "LOREPORT_SERVER": self.base,
               "LOREPORT_PROFILE": "default", "PYTHONIOENCODING": "ascii"}
        argv = [sys.executable, "-B", "-S", "-m", "loreport_cli", "auth", "status", "--json"]
        first = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, timeout=15)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout.decode("utf-8"))["user"]["name"], "终端用户")
        if os.name == "posix":
            import stat
            self.assertEqual(stat.S_IMODE(self.config_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.config_dir / "profiles.json").stat().st_mode), 0o600)
        token = context_token(self.config_dir, self.base)
        jar = SimpleCookie()
        jar["byoh"] = token
        request = urllib.request.Request(self.base + "/api/logout", b"{}",
                  {"Cookie": jar.output(header="").strip(), "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5):
            pass
        after = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, timeout=15)
        self.assertEqual((after.returncode, after.stdout), (3, b""))
        self.assertEqual(json.loads(after.stderr)["code"], 3)
        self.assertFalse(context_token(self.config_dir, self.base))

    def test_one_to_one_retry_and_ambiguous_room_name(self):
        self.register_via_cli("队长")
        rid = self.new_room("同名桌")
        self.register_via_cli("旅人", profile="peer")
        self.ok("room", "join", self.view()["invite"], "--profile", "peer", "--json")
        args = ("dm", "旅人", "桌边消息", "--action-id", "one-dm-send", "--json")
        first = self.ok(*args).json
        self.assertEqual(self.ok(*args).json, first)
        view = self.view()
        self.assertEqual(len(view["threads"]), 1)
        events = [e for e in view["events"] if e["text"] == "桌边消息"]
        self.assertEqual([e["id"] for e in events], [first["id"]])
        self.assertEqual(events[0]["channel"], "dm/" + view["threads"][0]["id"])
        second = self.ok("room", "create", "同名桌", "--json").json["id"]
        error = self.fails(EXIT_USAGE, "use", "同名桌", "--json").error["error"]
        self.assertIn(rid, error)
        self.assertIn(second, error)
        self.assertEqual(self.ok("use", rid, "--json").json["room"], rid)
        env = {"LOREPORT_ROOM": second}
        self.assertEqual(self.ok("room", "show", rid, "--json", env=env).json["id"], rid)
        self.assertEqual(self.ok("use", "--json", env=env).json["room"], rid)

    def test_filtered_files_and_atomic_failure(self):
        self.register_via_cli("归档员")
        self.new_room("本地导出")
        first = self.ok("say", "开场（骰外）", "--json").json["id"]
        second = self.ok("ooc", "暂停片刻", "--json").json["id"]
        for fmt in ("md", "txt", "json", "jsonl", "html"):
            path = self.root / ("episode." + fmt)
            result = self.ok("log", "export", "--format", fmt, "--channel", "ic", "ooc",
                             "--from-id", first, "--to-id", second, "--out", path, "--json", "--stats").json
            self.assertEqual(result["stats"]["speechCount"], 2)
            before = path.read_bytes()
            text = before.decode("utf-8")
            self.assertIn("骰外", text)
            self.assertIn("暂停片刻", text)
            if fmt == "jsonl":
                self.assertEqual([json.loads(line)["id"] for line in text.splitlines()], [first, second])
            if fmt == "json":
                self.assertEqual(json.loads(text)[0]["aside"], ["骰外"])
            self.fails(EXIT_USAGE, "log", "export", "--format", fmt, "--seat", "不存在",
                       "--out", path, "--json")
            self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.root.glob(".loreport-*")))

    def test_redirect_stops_without_a_second_request(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        seen = []
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(302 if self.path == "/api/me" else 404)
                self.send_header("Location", "/redirect-target")
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as redirect:
            thread = threading.Thread(target=redirect.serve_forever, daemon=True)
            thread.start()
            try:
                origin = "http://127.0.0.1:" + str(redirect.server_port)
                self.fails(EXIT_FAIL, "auth", "status", "--server", origin, "--json")
            finally:
                redirect.shutdown()
                thread.join(5)
        self.assertEqual(seen, ["/api/me"])

    def test_ops_matches_server_human_action_dispatch(self):
        import ast

        def literals(node, variable):
            result = set()
            for expr in ast.walk(node):
                if not isinstance(expr, ast.Compare) or not isinstance(expr.left, ast.Name):
                    continue
                if expr.left.id != variable or not isinstance(expr.ops[0], (ast.Eq, ast.In)):
                    continue
                for target in expr.comparators:
                    choices = target.elts if isinstance(target, (ast.Tuple, ast.List, ast.Set)) else [target]
                    result.update(item.value for item in choices
                                  if isinstance(item, ast.Constant) and isinstance(item.value, str))
            return result

        def function(tree, name):
            return next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)

        room = ast.parse((ROOT / "room.py").read_text("utf-8"))
        game = ast.parse((ROOT / "game.py").read_text("utf-8"))
        scenes = ast.parse((ROOT / "scenes.py").read_text("utf-8"))
        room_ops = literals(function(room, "run"), "op") | literals(function(room, "membership"), "op")
        # room.py also compares combat op names for post-action notifications.
        # Only game.apply and the scene handlers actually accept game/scene ops.
        expected = {name for name in room_ops if not name.startswith(("scene.", "game."))}
        expected.update(literals(function(game, "apply"), "op"))
        expected.update("scene." + suffix for suffix in literals(scenes, "action"))
        registry = self.ok("ops", "--json").json
        self.assertEqual(expected, set(registry["ops"]))
        self.assertEqual(expected, {item for group in registry["categories"].values() for item in group})


class TestCLIAuditFixes(CLITestCase):
    """Regression coverage for post-audit CLI fixes."""

    def test_coc_room_roll_handles_generic_and_percent_dice(self):
        self.register_via_cli("阿卡姆主持")
        self.new_room("阿卡姆", ruleset="coc")
        d6 = self.ok("roll", "1d6", "--json").json
        self.assertEqual(d6["expression"], "1d6")
        self.assertTrue(1 <= d6["total"] <= 6)
        default = self.ok("roll", "--json").json
        self.assertEqual(default["expression"], "CoC 百分骰")
        self.assertTrue(1 <= default["total"] <= 100)
        bonus = self.ok("roll", "1d100", "--bonus", "1", "--json").json
        self.assertEqual(bonus["expression"], "CoC 百分骰")
        self.assertTrue(1 <= bonus["total"] <= 100)
        rolls = {item["id"]: item for item in self.view()["game"]["rolls"]}
        self.assertEqual(rolls[d6["id"]]["system"], "generic")
        self.assertEqual(rolls[default["id"]]["system"], "coc")
        self.assertEqual(rolls[bonus["id"]]["system"], "coc")
        self.assertEqual(rolls[bonus["id"]]["detail"][0]["bonus"], 1)
        self.assertEqual(len(rolls[bonus["id"]]["detail"][0]["tens"]), 2)
        self.fails(EXIT_USAGE, "roll", "--system", "coc", "1d6", "--json")
        self.fails(EXIT_USAGE, "roll", "1d6", "--bonus", "1", "--json")

    def test_room_watch_channel_comma_list_returns_ic_and_ooc(self):
        self.register_via_cli("观察员")
        self.new_room("频道过滤")
        self.ok("seat", "add", "密探", "--role", "pl", "--json")
        ic_id = self.ok("say", "场内线索", "--json").json["id"]
        ooc_id = self.ok("ooc", "场外沟通", "--json").json["id"]
        dm_id = self.ok("dm", self.seat_id("密探"), "私下低语", "--json").json["id"]
        lines = self.ok("room", "watch", "--channel", "ic,ooc", "--once", "--json").lines
        self.assertEqual(len(lines), 1)
        ids = {event["id"] for event in lines[0]["events"]}
        self.assertIn(ic_id, ids)
        self.assertIn(ooc_id, ids)
        self.assertNotIn(dm_id, ids)

    def test_room_join_handles_invites_that_look_like_flags(self):
        import secrets

        self.register_via_cli("房主")
        self.register_via_cli("玩家", profile="pl")
        token = secrets.token_urlsafe
        for prefix in ("-", "--", "-h"):
            invite = prefix.ljust(16, "X")
            with self.subTest(prefix=prefix):
                with mock.patch("room.secrets.token_urlsafe", side_effect=lambda n: invite if n == 12 else token(n)):
                    rid = self.new_room("测试邀请" + prefix)
                self.assertEqual(self.view()["invite"], invite)
                joined = self.ok("room", "join", invite, "--profile", "pl", "--json")
                self.assertEqual(joined.json["id"], rid)
        self.assertIn("help", self.ok("room", "join", "--help", "--json").json)
        self.fails(EXIT_USAGE, "room", "join", "--unknown", "--json")

    def test_tactical_map_from_stdin_and_move_by_name(self):
        self.register_via_cli("制图师")
        self.new_room("码头")
        layout = (ROOT / "web/v3/media/tactical/harbor.json").read_text("utf-8")
        sid = self.ok("scene", "tactical", "--data-stdin", "--json", stdin=layout).json["id"]
        result = self.ok("scene", "move", sid, "逐风者", "B5", "--json").json
        self.assertEqual((result["cost"], result["pending"]), (1, False))
        shown = self.ok("scene", "show", sid, "--json").json
        self.assertEqual(shown["tokens"][0]["at"], "B5")

    def test_scene_settings_without_changes_is_read_only(self):
        self.register_via_cli("制图师")
        rid = self.new_room("只读场景")
        invite = self.view()["invite"]
        sid = self.ok("scene", "create", "书房", "--kind", "map", "--json").json["id"]
        before = self.view()["revision"]
        scene = self.ok("scene", "settings", sid, "--json").json
        self.assertEqual(scene["id"], sid)
        self.assertEqual(scene["name"], "书房")
        self.assertEqual(self.view()["revision"], before)
        self.register_via_cli("玩家甲", profile="pl")
        self.ok("room", "join", invite, "--profile", "pl", "--json")
        before_pl = self.view()["revision"]
        seen = self.ok("scene", "settings", sid, rid, "--profile", "pl", "--json").json
        self.assertEqual(seen["id"], sid)
        self.assertEqual(self.view()["revision"], before_pl)

    def test_sheet_st_accepts_room_flag_and_text_stdin(self):
        self.register_via_cli("录卡员")
        rid = self.ok("room", "create", "录卡房", "--ruleset", "coc", "--json").json["id"]
        self.ok("sheet", "create", "研究员", "--room", rid, "--json")
        self.ok("sheet", "st", "--room", rid, "--text-stdin", "--json", stdin="HP12 SAN65\n")
        shown = self.ok("sheet", "show", "研究员", rid, "--json").json
        self.assertEqual(shown["core"]["HP"], 12)
        self.assertEqual(shown["core"]["SAN"], 65)

    def test_module_delete_accepts_data_payload_with_yes(self):
        self.register_via_cli("模组作者")
        self.new_room("模组房")
        mid = self.ok("module", "save", "旧模组", "--text", "背景材料", "--json").json["id"]
        payload = json.dumps({"id": mid})
        self.fails(EXIT_CONFIRM, "module", "delete", "--data", payload, "--json")
        self.ok("module", "delete", "--data", payload, "--yes", "--json")
        remaining = [item["id"] for item in self.ok("module", "list", "--json").json]
        self.assertNotIn(mid, remaining)

    def test_ai_wake_with_named_dm_channel_resolves_thread_id(self):
        self.register_via_cli("私聊主持")
        self.new_room("私聊唤醒")
        ai = self.ok("seat", "add", "线索AI", "--role", "pl", "--json").json
        client, lease = self.bridge(ai)
        thread = self.ok(
            "action", "thread.create",
            "--data", json.dumps({"name": "秘密会议", "members": [self.seat_id("线索AI")]}),
            "--json",
        ).json
        sent = self.ok("ai", "wake", "线索AI", "--channel", "dm/秘密会议", "--json").json
        event = next(e for e in self.events() if e["id"] == sent["id"])
        self.assertEqual(event["channel"], thread["channel"])
        jobs = self.bridge_jobs(client, lease)
        self.assertTrue(any(job["channel"] == thread["channel"] for job in jobs))

    def test_room_document_size_cap_enforced(self):
        from urllib.parse import urlsplit
        from loreport_cli import transport
        from loreport_cli.errors import CLIError

        self.register_via_cli("限流检查")
        self.new_room("限流房")
        with mock.patch.object(transport, "DOCUMENT_LIMIT", 64):
            err = self.fails(EXIT_FAIL, "room", "show", "--json").error
        self.assertIn("大小限制", err["error"])

        class _ChunkedResponse:
            status = 200
            headers = {}
            length = None
            chunked = True

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                return b"x" * (65 if size < 0 else min(size, 65))

        class _FakeConn:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return _ChunkedResponse()

            def close(self):
                pass

        with mock.patch.object(transport, "DOCUMENT_LIMIT", 64), mock.patch.object(
            http.client, "HTTPConnection", _FakeConn
        ):
            with self.assertRaises(CLIError) as ctx:
                transport._network(urlsplit(self.base), "GET", "/api/rooms/deadbeef", None, {}, 5.0)
        self.assertIn("大小限制", str(ctx.exception))

    def test_say_json_double_dash_sends_literal_help(self):
        self.register_via_cli("转义测试")
        self.new_room("参数分隔")
        sent = self.ok("say", "--json", "--", "--help").json
        self.assertNotIn("help", sent)
        event = next(e for e in self.events() if e["id"] == sent["id"])
        self.assertEqual(event["text"], "--help")
        self.assertEqual(event["channel"], "ic")
        help_out = self.ok("say", "--json", "--help").json
        self.assertIn("help", help_out)

    def test_lounge_room_show_prints_clean_rule_label(self):
        self.register_via_cli("大厅访客")
        lounge = self.ok("room", "lounge", "--json").json
        shown = self.ok("room", "show", lounge["id"])
        self.assertNotIn("None (custom)", shown.out)
        self.assertNotIn("None", shown.out)
        self.assertIn("custom (custom)", shown.out)

    def test_origin_validation_rejects_localhost_and_accepts_ipv6_loopback(self):
        from loreport_cli import transport
        from loreport_cli.errors import CLIError

        self.fails(EXIT_USAGE, "auth", "status", "--server", "http://localhost:18765", "--json")
        with self.assertRaises(CLIError) as ctx:
            transport._origin("http://localhost:18765")
        self.assertEqual(ctx.exception.code, EXIT_USAGE)
        self.assertEqual(transport._origin("http://[::1]:18765"), "http://[::1]:18765")
        self.assertEqual(transport._origin("http://[::1]"), "http://[::1]")

        body = json.dumps({"user": {"id": "u1", "name": "ipv6"}, "rooms": []}).encode("utf-8")
        with mock.patch.object(transport, "_network", return_value=(200, {}, body)) as net:
            status = self.ok("auth", "status", "--server", "http://[::1]:18765", "--json").json
        self.assertEqual(status["user"]["name"], "ipv6")
        self.assertEqual(net.call_args.args[0].netloc, "[::1]:18765")

    def test_control_wait_timeout_returns_error_without_spinning(self):
        from loreport_cli.transport import Client

        self.register_via_cli("控制超时")
        self.new_room("超时房")
        ai = self.ok("seat", "add", "待机AI", "--role", "pl", "--json").json
        self.bridge(ai)
        self.fails(EXIT_USAGE, "control", "memory", "read", "待机AI", "--path", "../secret", "--json")

        calls = 0
        original_get = Client.get

        def counted_get(client_self, path, query=None, timeout=None):
            nonlocal calls
            calls += 1
            return original_get(client_self, path, query=query, timeout=timeout)

        with mock.patch.object(Client, "get", counted_get):
            run = self.fails(
                EXIT_FAIL, "control", "memory", "list", "待机AI", "--wait", "--timeout", "0.25", "--json"
            )
        self.assertIn("超时", run.error["error"])
        self.assertLessEqual(calls, 8)

    def test_chat_images_send_dm_history_and_attachment_download(self):
        import struct
        import zlib

        def make_png(rgb):
            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

            ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
            raw = (b"\x00" + bytes(rgb) * 4) * 4
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

        png1 = make_png((200, 20, 20))
        png2 = make_png((20, 40, 220))
        p1 = self.root / "clue_one.png"
        p2 = self.root / "clue_two.png"
        bad = self.root / "fake.png"
        p1.write_bytes(png1)
        p2.write_bytes(png2)
        bad.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")

        self.register_via_cli("发图主机")
        room = self.new_room("看图团")
        # Reject invalid magic bytes and >6 images before hitting server.
        self.fails(EXIT_USAGE, "say", "坏图", "--image", str(bad), "--json")
        self.fails(EXIT_USAGE, "say", "--image", str(p1), "--image", str(bad), "--json")
        with self.server.app.db.transaction() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM room_attachments").fetchone()[0], 0)
        self.fails(
            EXIT_USAGE, "say", "太多",
            "--image", str(p1), "--image", str(p1), "--image", str(p1),
            "--image", str(p1), "--image", str(p1), "--image", str(p1), "--image", str(p1),
            "--json",
        )

        # Multi-image IC message preserves exact order.
        sent = self.ok("say", "看这两张图", "--image", str(p1), "--image", str(p2), "--json").json
        # Pure-image OOC message (no text argument).
        pure = self.ok("ooc", "--image", str(p1), "--json").json
        hist = self.ok("chat", "history", "--json").json
        ev_sent = next(e for e in hist if e["id"] == sent["id"])
        ev_pure = next(e for e in hist if e["id"] == pure["id"])
        self.assertEqual(len(ev_sent["attachments"]), 2)
        self.assertEqual([a["ord"] for a in ev_sent["attachments"]], [0, 1])
        self.assertEqual([a["name"] for a in ev_sent["attachments"]], ["clue_one.png", "clue_two.png"])
        self.assertEqual(ev_pure["text"], "")
        self.assertEqual(len(ev_pure["attachments"]), 1)

        # Plain terminal view displays attachment summary for both text+image and pure-image events.
        plain = self.ok("chat", "history").out
        self.assertIn("图片×2", plain)
        self.assertIn("clue_one.png", plain)

        # Authorized attachment download retrieves verified PNG bytes matching server sha256.
        import hashlib

        att_meta = ev_sent["attachments"][0]
        att_id = att_meta["id"]
        out_path = self.root / "downloaded.png"
        dl = self.ok("attachment", "download", att_id, "--out", str(out_path), "--json").json
        self.assertEqual(dl["attachmentId"], att_id)
        downloaded = out_path.read_bytes()
        self.assertTrue(downloaded.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(hashlib.sha256(downloaded).hexdigest(), att_meta["sha256"])

        # DM image respects thread visibility: outsider cannot download DM attachment.
        peer = Player(self.base)
        peer.api("/api/register", {"name": "私聊同伴", "password": PASSWORD})
        outsider = Player(self.base)
        outsider.api("/api/register", {"name": "旁观者", "password": PASSWORD})
        invite = self.ok("room", "show", "--json").json["invite"]
        peer.api("/api/join", {"invite": invite})
        outsider.api("/api/join", {"invite": invite})
        self.fails(EXIT_USAGE, "dm", "私聊同伴", "--image", str(bad), "--json")
        self.assertEqual(self.view()["threads"], [])
        dm_sent = self.ok("dm", "私聊同伴", "--image", str(p2), "--json").json
        dm_hist = self.ok("chat", "history", "--json").json
        dm_ev = next(e for e in dm_hist if e["id"] == dm_sent["id"])
        self.assertEqual(len(dm_ev["attachments"]), 1)
        dm_att_id = dm_ev["attachments"][0]["id"]

        # Switch to outsider CLI profile and verify download fails (403/404).
        self.register_via_cli("局外人CLI", profile="outsider")
        self.ok("room", "join", invite, "--profile", "outsider", "--json")
        self.fails(
            EXIT_FAIL,
            "attachment", "download", dm_att_id,
            "--out", str(self.root / "stolen.png"),
            "--room", room, "--profile", "outsider", "--json",
        )
        self.assertFalse((self.root / "stolen.png").exists())

    def test_multi_image_upload_retryable_failure_prints_action_id_hint(self):
        import struct
        import zlib
        from loreport_cli.errors import CLIError
        from loreport_cli.transport import Client

        def make_png(rgb):
            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

            ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
            raw = (b"\x00" + bytes(rgb) * 4) * 4
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

        p1 = self.root / "img_retry_1.png"
        p2 = self.root / "img_retry_2.png"
        p1.write_bytes(make_png((10, 20, 30)))
        p2.write_bytes(make_png((40, 50, 60)))

        self.register_via_cli("多图重试")
        self.new_room("重试房")
        orig_post_bytes = Client.post_bytes
        calls = 0

        def flaky_post_bytes(client_self, path, body, **kw):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise CLIError("连接超时", 1, retryable=True)
            return orig_post_bytes(client_self, path, body, **kw)

        with mock.patch.object(Client, "post_bytes", flaky_post_bytes):
            res = self.fails(EXIT_FAIL, "say", "双图", "--image", str(p1), "--image", str(p2), "--json")
        self.assertIn("--action-id", res.error["error"])


if __name__ == "__main__":
    unittest.main()
