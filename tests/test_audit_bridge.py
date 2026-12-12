"""Comprehensive regression tests for all bridge/AI gameplay UX audit fixes."""

import argparse
import contextlib
import io
import json
import os
import queue
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import (
    agent_setup,
    client,
    deepseek_qq,
    device,
    dsh,
    persona,
    persona_files,
    portable,
    qq_install,
    turn_context,
    vault,
    wake,
    wake_transports,
)
from integrations import mcp_stdio


def _ordinary_temp_parent():
    if os.name != "nt":
        return None
    repo = Path(__file__).resolve().parents[1]
    if not any(part.startswith(".") or part.lower() == "appdata" for part in repo.parts):
        return repo
    home = Path.home()
    if not any(part.startswith(".") or part.lower() == "appdata" for part in home.parts):
        return home
    return repo


def _rich_turn(*, role="pl", permissions=(), seat="seat-1", channel="ic"):
    return {
        "key": "a" * 64,
        "target": {"room": "room-1", "seat": seat, "generation": 2},
        "job": {
            "id": "job-1",
            "seat": seat,
            "channel": channel,
            "text": "行动吧",
            "event": {"id": 10, "channel": channel, "text": "行动吧", "seat": "kp"},
            "wakeReason": "mention",
            "wakeBy": "human",
            "expires": time.time() + 120,
            "action_receipts": [
                {
                    "index": 0,
                    "op": "game.roll",
                    "ok": True,
                    "result": {"id": "roll-pub", "total": 42, "expression": "1d100"},
                },
                {
                    "index": 1,
                    "op": "game.roll",
                    "ok": True,
                    "result": {"id": "roll-secret", "total": 13, "expression": "1d100"},
                },
                {
                    "index": 2,
                    "op": "game.change",
                    "ok": False,
                    "error": "需要主持审批",
                },
            ],
        },
        "context": {
            "persona": {"notes": "A" * 1500},
            "campaign": {
                "notes": "B" * 1500,
                "facts": [
                    {
                        "text": f"fact-{i}",
                        "source": {"room": "room-1", "event": i, "channel": "ic"},
                    }
                    for i in range(1, 9)
                ],
            },
            "snapshot": {
                "id": "room-1",
                "name": "阿卡姆旧宅",
                "accessRevision": 3,
                "me": {
                    "id": seat,
                    "name": "艾琳" if role == "pl" else "守秘人",
                    "role": role,
                    "permissions": list(permissions),
                },
                "events": [
                    {"id": i, "channel": "ic", "text": f"公开线索 {i}"}
                    for i in range(1, 9)
                ]
                + [
                    {
                        "id": 9,
                        "channel": "system",
                        "text": "艾琳 生命值 12 -> 9",
                        "knowers": None,
                    },
                    {
                        "id": 90,
                        "channel": "system",
                        "text": "仅某人可见的系统暗骰",
                        "knowers": ["other-seat"],
                    },
                    {"id": 10, "channel": channel, "text": "行动吧", "seat": "kp"},
                ],
                "game": {
                    "mode": "combat",
                    "round": 2,
                    "current": "u-hidden",
                    "proxy": {"id": "npc-1", "name": "管家"},
                    "initiative": [
                        {"id": "u-1", "name": "艾琳", "seat": "seat-1", "hidden": False},
                        {"id": "u-hidden", "name": "潜行深潜者", "hidden": True},
                    ],
                    "cards": [
                        {
                            "id": "card-self",
                            "seat": seat,
                            "name": "艾琳",
                            "npc": False,
                            "hp": 9,
                            "hpMax": 12,
                            "condition": "轻伤",
                            "appearance": "黑色风衣",
                            "core": {"STR": 50, "SAN": 60},
                            "resources": {"MP": {"value": 10, "max": 12}},
                            "resourceKeys": ["MP"],
                            "statuses": [{"name": "潮湿", "public": True}],
                            "archive": {"背景": "密斯卡托尼克大学毕业生"},
                        },
                        {
                            "id": "card-ally",
                            "seat": "seat-2",
                            "name": "卡尔",
                            "npc": False,
                            "hp": 11,
                            "hpMax": 11,
                            "condition": "正常",
                            "appearance": "手持油灯",
                            "core": {"STR": 80, "SECRET_ALLY": 99},
                            "statuses": [
                                {"name": "警戒", "public": True},
                                {"name": "秘密疯狂", "public": False},
                            ],
                            "archive": {"私密背景": "ALLY_PRIVATE_ARCHIVE"},
                        },
                        {
                            "id": "card-npc-hidden",
                            "name": "幕后黑手",
                            "npc": True,
                            "hidden": True,
                            "appearance": "HIDDEN_NPC_APPEARANCE",
                        },
                    ],
                    "rolls": [
                        {"id": "roll-pub", "audience": None, "total": 42, "expression": "1d100"},
                        {"id": "roll-secret", "audience": [seat], "total": 13, "expression": "1d100"},
                        {"id": "roll-other", "audience": ["someone-else"], "total": 99},
                    ],
                    "requests": [
                        {"id": "req-mine", "seat": seat, "card": "card-self", "status": "pending"},
                        {"id": "req-other", "seat": "seat-2", "card": "card-ally", "status": "pending"},
                    ],
                },
                "scenes": {
                    "active": "sc-kp",
                    "items": [
                        {
                            "id": "sc-kp",
                            "name": "地下密室",
                            "kind": "map",
                            "visibility": "gm",
                            "tokens": [
                                {"id": "t1", "name": "艾琳", "seat": "seat-1", "x": 10, "y": 20, "hp": 9, "max_hp": 12, "secret": "TOK_SECRET"},
                            ],
                            "marks": [{"id": "m1", "label": "血迹", "x": 12, "y": 25}],
                            "nodes": [
                                {"id": "n1", "title": "旧日记", "text": "写着仪式日期"},
                                {"id": "n2", "title": "码头仓库", "text": "夜里停靠货船"},
                            ],
                            "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "指向"}],
                        }
                    ],
                },
                "modules": [
                    {"id": "mod-1", "name": "黑水溪", "kind": "scenario", "text": "KP 模组秘密大纲"}
                ],
                "npcAliases": ["老管家", "码头看守"],
            },
        },
    }


class Pillar1BlindPlayTests(unittest.TestCase):
    def test_public_game_own_card_teammates_rolls_requests_proxy_and_system_events(self):
        turn = _rich_turn(role="pl", seat="seat-1")
        turn["context"]["snapshot"]["scenes"]["items"][0]["visibility"] = "all"
        prompt = json.loads(wake_transports._prompt(turn, omit_trigger=True))
        snap = prompt["context"]["snapshot"]
        game = snap["game"]

        # Own card receives rich stats, resources, statuses, appearance, and archive.
        own = next(c for c in game["cards"] if c["id"] == "card-self")
        self.assertEqual(own["hp"], 9)
        self.assertEqual(own["hpMax"], 12)
        self.assertEqual(own["core"], {"STR": 50, "SAN": 60})
        self.assertEqual(own["resources"]["MP"]["value"], 10)
        self.assertEqual(own["resourceKeys"], ["MP"])
        self.assertIn("背景", own["archive"])

        # Teammate card exposes public info only; hidden NPC and private secrets never leak.
        ally = next(c for c in game["cards"] if c["id"] == "card-ally")
        self.assertEqual(ally["name"], "卡尔")
        self.assertEqual(ally["hp"], 11)
        self.assertEqual(ally["appearance"], "手持油灯")
        self.assertNotIn("core", ally)
        self.assertNotIn("archive", ally)
        self.assertEqual([s["name"] for s in ally["statuses"]], ["警戒"])
        dumped = json.dumps(prompt, ensure_ascii=False)
        for forbidden in ("SECRET_ALLY", "ALLY_PRIVATE_ARCHIVE", "HIDDEN_NPC_APPEARANCE", "秘密疯狂", "仅某人可见的系统暗骰"):
            self.assertNotIn(forbidden, dumped)

        # Visible system event, visible roll, relevant pending request, and proxy are included.
        self.assertTrue(any(e["channel"] == "system" and "生命值 12 -> 9" in e["text"] for e in snap["events"]))
        self.assertEqual([r["id"] for r in game["rolls"]], ["roll-pub"])
        self.assertEqual([r["id"] for r in game["requests"]], ["req-mine"])
        # Non-combat-GM PL hides hidden initiative unit and drops hidden current.
        self.assertEqual([u["id"] for u in game["initiative"]], ["u-1"])
        self.assertNotIn("current", game)

        # Active public scene projects tokens, marks, nodes, and edges cleanly without extra secret fields.
        scene = snap["scene"]
        self.assertEqual(scene["tokens"][0]["x"], 10)
        self.assertNotIn("secret", scene["tokens"][0])
        self.assertEqual(scene["marks"][0]["label"], "血迹")
        self.assertEqual(scene["nodes"][0]["title"], "旧日记")
        self.assertEqual(scene["edges"][0]["label"], "指向")

        # PL cannot see KP modules or npcAliases.
        self.assertNotIn("modules", snap)
        self.assertNotIn("npcAliases", snap)

    def test_kp_and_assistant_visibility_and_qq_public_only_isolation(self):
        kp_turn = _rich_turn(role="kp", seat="kp-1")
        # Both wake_transports._prompt and turn_context.project grant authorized KP state.
        kp_prompt = json.loads(wake_transports._prompt(kp_turn, omit_trigger=True))
        kp_tc = turn_context.project(kp_turn, {})["context"]

        for label, snap, receipts in (
            ("wake_transports", kp_prompt["context"]["snapshot"], kp_prompt["job"]["action_receipts"]),
            ("turn_context", kp_tc["snapshot"], turn_context.project(kp_turn, {})["job"]["action_receipts"]),
        ):
            with self.subTest(projection=label):
                self.assertEqual(snap["scene"]["id"], "sc-kp")
                self.assertEqual(snap["scene"]["tokens"][0]["name"], "艾琳")
                self.assertEqual(snap["modules"][0]["name"], "黑水溪")
                self.assertEqual(snap["npcAliases"], ["老管家", "码头看守"])
                self.assertEqual([u["id"] for u in snap["game"]["initiative"]], ["u-1", "u-hidden"])
                self.assertEqual(snap["game"]["current"], "u-hidden")
                self.assertEqual(snap["game"]["proxy"]["id"], "npc-1")
                # GM sees own secret roll in rolls and receipts, plus failed intent error.
                self.assertIn("roll-secret", [r["id"] for r in snap["game"]["rolls"]])
                secret_rcpt = next(r for r in receipts if r.get("index") == 1)
                self.assertEqual(secret_rcpt["result"]["total"], 13)
                err_rcpt = next(r for r in receipts if r.get("index") == 2)
                self.assertEqual(err_rcpt["error"], "需要主持审批")
                # GM sees all pending requests.
                self.assertEqual(len(snap["game"]["requests"]), 2)

        # Assistant with map + modules + combat permissions gets the same scoped views.
        assist_turn = _rich_turn(role="assistant", permissions=("map", "modules", "npc", "combat"), seat="assist-1")
        assist_prompt = json.loads(wake_transports._prompt(assist_turn, omit_trigger=True))
        self.assertEqual(assist_prompt["context"]["snapshot"]["scene"]["id"], "sc-kp")
        self.assertEqual(assist_prompt["context"]["snapshot"]["modules"][0]["id"], "mod-1")
        self.assertEqual(assist_prompt["context"]["snapshot"]["npcAliases"], ["老管家", "码头看守"])

        # QQ public_only=True MUST strip KP private scene, modules, hidden units, secret rolls,
        # NPC cards, private card stats/archives/statuses, and pending requests.
        qq_prompt = json.loads(wake_transports._prompt(kp_turn, public_only=True))
        qq_snap = qq_prompt["context"]["snapshot"]
        self.assertNotIn("scene", qq_snap)
        self.assertNotIn("modules", qq_snap)
        self.assertNotIn("npcAliases", qq_snap)
        self.assertNotIn("roll-secret", [r["id"] for r in qq_snap["game"].get("rolls", [])])
        self.assertNotIn("u-hidden", [u["id"] for u in qq_snap["game"]["initiative"]])
        self.assertNotIn("requests", qq_snap["game"])
        self.assertNotIn("proxy", qq_snap["game"])
        self.assertNotIn("card-npc-hidden", [c["id"] for c in qq_snap["game"]["cards"]])
        for card in qq_snap["game"]["cards"]:
            self.assertTrue({"core", "archive", "resources", "resourceKeys", "hp", "hpMax"}.isdisjoint(card))

    def test_public_only_strips_kp_npc_cards_fogged_map_tokens_marks_and_board_gm_nodes(self):
        kp_turn = _rich_turn(role="kp", seat="kp-1")
        # KP-owned hidden NPC with NO "hidden" key (exact shape from game.project for KP).
        kp_turn["context"]["snapshot"]["game"]["cards"].append(
            {
                "id": "npc-kp-owned",
                "seat": "kp-1",
                "name": "KP隐藏反派",
                "npc": True,
                "appearance": "KP_NPC_APPEARANCE",
                "core": {"HP": 30, "BOSS_SECRET": 100},
                "archive": {"计划": "KP_NPC_ARCHIVE"},
                "statuses": [{"name": "隐身"}],
            }
        )
        # Public map with fogged/hidden-unit tokens & marks (no "hidden" key in KP projection).
        kp_turn["context"]["snapshot"]["scenes"] = {
            "active": "map-pub",
            "items": [
                {
                    "id": "map-pub",
                    "name": "公开战场",
                    "kind": "map",
                    "visibility": "all",
                    "grid": "square",
                    "grid_size": 50,
                    "scale": 1,
                    "unit": "m",
                    "tokens": [
                        {"id": "t-fog", "name": "FOG_TOKEN_NAME", "x": 80, "y": 80, "visibility": "all"},
                    ],
                    "marks": [
                        {"id": "m-fog", "x": 82, "y": 82, "text": "FOG_MARK_TEXT", "kind": "note", "visibility": "all"},
                    ],
                }
            ],
        }
        qq_map = json.loads(wake_transports._prompt(kp_turn, public_only=True))
        dumped_map = json.dumps(qq_map, ensure_ascii=False)
        for forbidden in (
            "KP隐藏反派",
            "KP_NPC_APPEARANCE",
            "BOSS_SECRET",
            "KP_NPC_ARCHIVE",
            "FOG_TOKEN_NAME",
            "FOG_MARK_TEXT",
            "req-mine",
            "req-other",
            "秘密疯狂",
        ):
            self.assertNotIn(forbidden, dumped_map)
        self.assertEqual(qq_map["context"]["snapshot"]["scene"]["id"], "map-pub")
        self.assertNotIn("tokens", qq_map["context"]["snapshot"]["scene"])
        self.assertNotIn("marks", qq_map["context"]["snapshot"]["scene"])

        # Non-map board in public_only=True exposes ONLY visibility=="all" nodes and edges.
        kp_turn["context"]["snapshot"]["scenes"] = {
            "active": "board-pub",
            "items": [
                {
                    "id": "board-pub",
                    "name": "线索白板",
                    "kind": "board",
                    "visibility": "all",
                    "nodes": [
                        {"id": "n-all", "title": "公开线索", "text": "船票", "visibility": "all"},
                        {"id": "n-gm", "title": "守秘人秘密", "text": "GM_NODE_SECRET", "visibility": ["kp-1"]},
                        {"id": "n-unmarked", "title": "未标记节点", "text": "UNMARKED_NODE_SECRET"},
                    ],
                    "edges": [
                        {"id": "e-all", "from": "n-all", "to": "n-all", "text": "公开关联", "visibility": "all"},
                        {"id": "e-gm", "from": "n-all", "to": "n-gm", "text": "GM_EDGE_SECRET", "visibility": ["kp-1"]},
                    ],
                }
            ],
        }
        qq_board = json.loads(wake_transports._prompt(kp_turn, public_only=True))
        board = qq_board["context"]["snapshot"]["scene"]
        self.assertEqual([n["id"] for n in board["nodes"]], ["n-all"])
        self.assertEqual([e["id"] for e in board["edges"]], ["e-all"])
        dumped_board = json.dumps(qq_board, ensure_ascii=False)
        self.assertNotIn("GM_NODE_SECRET", dumped_board)
        self.assertNotIn("UNMARKED_NODE_SECRET", dumped_board)
        self.assertNotIn("GM_EDGE_SECRET", dumped_board)

    def test_richer_prompt_budget_and_codex_followup_preserves_chat_events(self):
        turn = _rich_turn(role="pl", seat="seat-1")
        prompt = json.loads(wake_transports._prompt(turn, omit_trigger=True))
        # Richer default budget preserves > 600 char notes and > 4 campaign facts.
        self.assertEqual(len(prompt["context"]["persona"]["notes"]), 1500)
        self.assertEqual(len(prompt["context"]["campaign"]["facts"]), 8)

        # Codex doc follow-up caps oversized docs instead of wiping all chat events.
        captured = []
        huge_doc = {"path": "lore.md", "text": "密文设定" * 16000}

        def fake_run(command, cwd, cancel, *, prompt, timeout):
            captured.append(json.loads(prompt))
            out = Path(command[command.index("--output-last-message") + 1])
            out.write_text(json.dumps({"text": json.dumps({"text": "我记下了。"})}), encoding="utf-8")
            return 0, b'{"type":"turn.completed"}\n', b""

        def fake_rounds(_turn, _exchange, invoke, **_kw):
            return invoke("", [huge_doc])

        with (
            patch.object(wake_transports, "_find_codex", return_value="fake-codex"),
            patch.object(wake_transports, "_codex_custom_provider", return_value=None),
            patch.object(wake_transports, "_run_process", side_effect=fake_run),
            patch.object(persona, "local_rounds", side_effect=fake_rounds),
        ):
            reply = wake_transports.dispatch({"agent": "codex"}, turn)
        self.assertEqual(reply, {"text": "我记下了。"})
        self.assertGreaterEqual(len(captured[0]["context"]["snapshot"]["events"]), wake_transports.MIN_FOLLOWUP_EVENTS)
        self.assertTrue(captured[0]["local_documents"][0].get("truncated"))


class Pillar2WakeDeadlockAndFailReportingTests(unittest.TestCase):
    def _make_turn(self, **job_overrides):
        job = {
            "id": "job-1",
            "seat": "s",
            "channel": "ic",
            "text": "hi",
            "expires": time.time() + 60,
            "wakeReason": "mention",
            "wakeBy": "human",
        }
        job.update(job_overrides)
        return {
            "key": "b" * 64,
            "job": job,
            "context": {"snapshot": {"id": "r", "game": {"mode": "story"}}},
        }

    def test_eligible_wake_combat_direct_free_and_ai_mentions(self):
        # AI KP/PL combat turn via explicit decision="combat"
        self.assertTrue(mcp_stdio.eligible_wake(self._make_turn(wakeReason="turn", wakeBy="ai", decision="combat")))
        # Older server combat turn via snapshot game.mode == "combat"
        combat_snap_turn = self._make_turn(wakeReason="turn", wakeBy="human")
        combat_snap_turn["context"]["snapshot"]["game"]["mode"] = "combat"
        self.assertTrue(mcp_stdio.eligible_wake(combat_snap_turn))
        # Direct DM wake
        self.assertTrue(mcp_stdio.eligible_wake(self._make_turn(wakeReason="direct", wakeBy="human", channel="dm/t1")))
        self.assertTrue(mcp_stdio.eligible_wake(self._make_turn(wakeReason="direct", wakeBy="ai", channel="dm/t1")))
        self.assertFalse(mcp_stdio.eligible_wake(self._make_turn(wakeReason="direct", wakeBy="human", channel="ic")))
        # Free wake and AI-to-AI mention
        self.assertTrue(mcp_stdio.eligible_wake(self._make_turn(wakeReason="free", wakeBy="human")))
        self.assertTrue(mcp_stdio.eligible_wake(self._make_turn(wakeReason="mention", wakeBy="ai")))
        # Safety guards still reject terminal, expired, missing reason, and non-combat turn
        self.assertFalse(mcp_stdio.eligible_wake(self._make_turn(channel="terminal/1")))
        self.assertFalse(mcp_stdio.eligible_wake(self._make_turn(expires=time.time() - 5)))
        self.assertFalse(mcp_stdio.eligible_wake(self._make_turn(wakeReason=None)))
        self.assertFalse(mcp_stdio.eligible_wake(self._make_turn(wakeReason="turn")))

    def test_mcp_stdio_render_speech_limit_ipc_main_and_poisoned_response_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            turn = self._make_turn()
            client.atomic_json(root / "active.json", {"expires": time.time() + 60, "active": [turn["key"]]})
            client.atomic_json(root / (turn["key"] + ".request.json"), turn)
            # Combined text + aside > 16000 rejected in mcp_stdio.
            with self.assertRaisesRegex(ValueError, "too long"):
                mcp_stdio.tool(root, "reply", {"key": turn["key"], "text": "a" * 15500, "aside": "b" * 600})

            # mcp_stdio __main__ detects portable.json and exposes status via IPC.
            import runpy

            class _Stream(io.StringIO):
                def reconfigure(self, **_kw):
                    pass

            (root / "portable.json").write_text("{}", encoding="utf-8")
            init_line = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}) + "\n"
            req_line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
            call_line = json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "status", "arguments": {}},
            }) + "\n"
            fake_out = _Stream()
            with (
                patch.object(portable, "exchange_tool", return_value={"status": "ready"}) as ipc,
                patch("sys.argv", ["mcp_stdio.py", "--exchange", str(root)]),
                patch("sys.stdin", _Stream(init_line + req_line + call_line)),
                patch("sys.stdout", fake_out),
            ):
                runpy.run_path(mcp_stdio.__file__, run_name="__main__")
            lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
            tool_names = [t["name"] for t in lines[1]["result"]["tools"]]
            self.assertIn("status", tool_names)
            ipc.assert_called_once_with(root.resolve(), "status", {})

            # client.process_once deletes poisoned .response.json on combined >16000 and calls fail_job defensively.
            memory = client.Memory(root / "mem")
            memory.root.mkdir()
            memory.initialize({"room": "r", "seat": "s", "owner": "o", "persona": "p"})
            adapter = client.FileAdapter(root / "ex2")
            adapter.bind(memory.manifest())
            job = dict(turn["job"], event={"id": 1, "channel": "ic", "text": "hi"})
            adapter.sync_active([job])
            adapter.respond(job, turn["context"])
            key = adapter.exchange_key(job)
            resp_path = adapter.root / (key + ".response.json")
            client.atomic_json(resp_path, {"text": "x" * 15500, "aside": "y" * 600})
            server_real_fail = client.Server.fail_job
            srv = client.Server("http://127.0.0.1:1")
            with patch.object(srv, "action", side_effect=client.HTTPFailure(400)):
                self.assertFalse(server_real_fail(srv, "job-1", "bad reply", stage="policy"))
            server = Mock()
            state = {
                "cursor": 1,
                "view": {
                    "id": "r",
                    "me": {"id": "s", "role": "pl", "admin": "o"},
                    "events": [{"id": 1, "channel": "ic", "text": "hi"}],
                    "settings": {},
                },
                "jobs": [job],
                "control": [],
            }
            client.process_once(server, memory, adapter, "o", client.HostPolicy({}), state=state)
            self.assertFalse(resp_path.exists())
            self.assertEqual(adapter.receipts[key]["result"], "rejected")
            server.fail_job.assert_called_once()

    def test_wake_fail_bridge_reporting_and_device_sanitized_reason(self):
        # sanitize_failure_reason strips filesystem paths and tokens, bounded to 160 chars.
        raw = r"Error at C:\Users\alice\secret\file.py with at1_" + ("A" * 43) + " " + ("x" * 200)
        clean = client.sanitize_failure_reason(raw, limit=160)
        self.assertLessEqual(len(clean), 160)
        self.assertNotIn("alice", clean)
        self.assertNotIn("at1_", clean)

        # device._wake_summary includes reason on failed/retrying, omits on queued.
        with tempfile.TemporaryDirectory() as tmp:
            ex_dir = Path(tmp)
            queued_host = Mock()
            queued_host.status.return_value = {"enabled": True, "agent": "codex", "status": "queued", "reason": "ignored"}
            self.assertNotIn("reason", device._wake_summary({"agent": "codex"}, "other", False, queued_host, ex_dir))
            failed_host = Mock()
            failed_host.status.return_value = {"enabled": True, "agent": "codex", "status": "failed", "reason": raw}
            failed_summary = device._wake_summary({"agent": "codex"}, "other", False, failed_host, ex_dir)
            self.assertIn("reason", failed_summary)
            self.assertNotIn("alice", failed_summary["reason"])

            # device.report falls back cleanly when older server rejects wake.reason with HTTP 400.
            sent = []
            srv = Mock()

            def fake_report(_token, payload, **_kw):
                sent.append(payload)
                if len(sent) == 1 and "reason" in payload.get("wake", {}):
                    raise client.HTTPFailure(400)
                return {"ok": True}

            srv.agent_report.side_effect = fake_report
            rep_worker = portable.Worker(srv, "ident", "at1_" + "a" * 43, ex_dir, ex_dir, None, None)
            rep_worker.generation = 1
            rep_worker.wake_config = {"agent": "codex"}
            rep_worker.wake_host = failed_host
            device.report(rep_worker)
            self.assertEqual(len(sent), 2)
            self.assertIn("reason", sent[0]["wake"])
            self.assertNotIn("reason", sent[1]["wake"])

            # wake.Listener terminal failure calls exchange.fail(...) -> Worker wake_fail -> server.fail_job.
            worker = portable.Worker(Mock(), "ident", "at1_" + "a" * 43, ex_dir, ex_dir, None, None)
            worker.ready = True
            worker.target = {"room": "r1", "seat": "s1", "generation": 1, "accessRevision": 1}
            worker.server.lease = "lease-1"
            worker.route = (Mock(), Mock(receipts={}))
            worker.nudge = Mock()
            worker.schedule_report = Mock()
            local_ex = portable.LocalExchange(worker)
            turn = {
                "key": "c" * 64,
                "target": {"room": "r1", "seat": "s1", "generation": 1},
                "job": {"id": "job-fail", "seat": "s1", "channel": "ic", "expires": time.time() + 60},
            }
            local_ex.fail(turn, "模型额度已用尽", stage="generate")
            worker.server.fail_job.assert_called_once()
            self.assertEqual(worker.server.fail_job.call_args.args[0], "job-fail")
            self.assertEqual(worker.route[1].receipts[turn["key"]], {"result": "failed"})


class Pillar3BlipsAndFrameOverflowTests(unittest.TestCase):
    def test_worker_wake_poll_uses_cached_state_during_inflight_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adapter = client.FileAdapter(root / "ex")
            turn = {
                "key": "d" * 64,
                "job": {
                    "id": "job-1",
                    "seat": "s1",
                    "channel": "ic",
                    "text": "hi",
                    "expires": time.time() + 120,
                    "wakeReason": "mention",
                    "wakeBy": "human",
                },
                "context": {"snapshot": {"id": "r1", "accessRevision": 5}},
            }
            client.atomic_json(adapter.root / "active.json", {"expires": time.time() + 120, "active": [turn["key"]]})
            client.atomic_json(adapter.root / (turn["key"] + ".request.json"), turn)
            worker = portable.Worker(Mock(), "ident", "at1_" + "a" * 43, root, root, None, None)
            worker.ready = True
            worker.access_revision = 5
            worker.target = {"room": "r1", "seat": "s1", "generation": 1, "accessRevision": 5}
            worker.route = (Mock(), adapter)
            worker.verify_exchange = Mock(return_value=True)

            # Periodic keyed heartbeat skips remote verify_exchange!
            res = worker.wake_tool("wake_poll", {"key": turn["key"]})
            self.assertEqual(res["turn"]["key"], turn["key"])
            worker.verify_exchange.assert_not_called()

            # Initial claim (key=None) and explicit verify=True DO call verify_exchange.
            worker.wake_tool("wake_poll", {})
            self.assertEqual(worker.verify_exchange.call_count, 1)
            worker.wake_tool("wake_poll", {"key": turn["key"], "verify": True})
            self.assertEqual(worker.verify_exchange.call_count, 2)

            # Final wake_reply ALWAYS calls verify_exchange.
            worker.nudge = Mock()
            worker.wake_tool("wake_reply", {"key": turn["key"], "text": "收到"})
            self.assertEqual(worker.verify_exchange.call_count, 3)

    def test_wake_listener_and_dsh_tolerate_transient_bridge_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = Mock()
            ex.session = "s"
            turn = {
                "key": "e" * 64,
                "target": {"room": "r1", "seat": "s1", "generation": 1},
                "job": {"id": "j1", "seat": "s1", "channel": "ic", "expires": time.time() + 120},
                "context": {"snapshot": {"id": "r1", "accessRevision": 1}},
            }
            listener = wake.Listener(ex, {"agent": "codex"}, Path(tmp))
            alive_gate = threading.Event()
            with patch.object(
                wake_transports,
                "dispatch",
                side_effect=lambda _cfg, _turn, cancel: (alive_gate.wait(5), {"text": "ok"})[1],
            ):
                listener.mark(turn, "running", 1)
                started = wake.Dispatch({"agent": "codex"}, turn)
                listener.inflight = started
                try:
                    ex.poll.side_effect = wake.BridgeUnverified("transient blip")
                    # 1st and 2nd blips tolerated without cancelling active thread.
                    self.assertFalse(listener.finish())
                    self.assertFalse(started.cancel.is_set())
                    self.assertFalse(listener.finish())
                    self.assertFalse(started.cancel.is_set())
                    # 3rd consecutive blip cancels.
                    self.assertFalse(listener.finish())
                    self.assertTrue(started.cancel.is_set())
                finally:
                    alive_gate.set()
                    started.thread.join(timeout=2)

    def test_dsh_acp_4096_frame_queue_and_max_steps_hint(self):
        # Verify ACP queue holds 4096 frames without overflowing on rapid streaming bursts.
        acp = dsh.ACP.__new__(dsh.ACP)
        acp.frames = queue.Queue(4096)
        acp.closed = threading.Event()
        acp.process = Mock()
        acp.process.stdout = io.BytesIO(
            b"".join(
                json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"n": i}}).encode() + b"\n"
                for i in range(400)
            )
        )
        acp._read()
        self.assertEqual(acp.frames.qsize(), 400)
        self.assertTrue(acp.closed.is_set())
        self.assertIn("max 3 steps", dsh.PUBLIC_ACTIONS)
        self.assertIn("Final step (3/3)", dsh.FINAL_STEP_NOTE)


class Pillar4SanitizationAndMemoryQualityTests(unittest.TestCase):
    def test_codex_read_reply_and_scope_reply_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            result_path = Path(tmp) / "out.json"
            inner = {
                "text": "好主意。",
                "aside": None,
                "intents": [{"op": "game.roll", "data": {"expression": "1d100"}}] * 25,
                "continue": None,
                "memory": {
                    "campaign": [
                        {"text": "合法事实", "event": 1, "extra": "drop-me"},
                        {"text": "", "event": 1},
                        "bad-item",
                    ],
                    "persona": None,
                },
            }
            wrapped = "<think>let me reason</think>\n```json\n" + json.dumps(inner, ensure_ascii=False) + "\n```"
            result_path.write_text(json.dumps({"text": wrapped}), encoding="utf-8")
            parsed = wake_transports._read_reply(b'{"type":"turn.completed"}\n', result_path)
            self.assertEqual(parsed["text"], "好主意。")
            self.assertNotIn("aside", parsed)
            self.assertNotIn("continue", parsed)

            prompt = {
                "job": {"channel": "ic", "event": {"id": 1}},
                "context": {"snapshot": {"events": [{"id": 1, "channel": "ic", "text": "hello"}]}},
            }
            scoped = wake_transports._scope_reply(parsed, prompt)
            self.assertEqual(len(scoped["intents"]), 20)
            self.assertEqual(scoped["memory"], {"campaign": [{"text": "合法事实", "event": 1}]})

    def test_dsh_nonce_plain_prose_memory_sanitize_and_acp_errors(self):
        self.assertEqual(dsh._clean_nonce("<think>ok</think>\n```txt\n`abc123`\n```"), "abc123")

        # Plain RP prose fallback works; broken JSON or error strings are still rejected.
        material = json.dumps({
            "job": {"id": "j", "channel": "ic", "text": "hi", "event": {"id": 1}},
            "context": {"snapshot": {"id": "r", "me": {"role": "pl"}, "events": [{"id": 1, "channel": "ic", "text": "hi"}]}},
        })
        peer = Mock(document_reads=0)
        peer.prompt.return_value = "<think>thinking</think>他推开沉重的木门，向屋内望去。"
        self.assertEqual(dsh._answer(peer, material), {"text": "他推开沉重的木门，向屋内望去。"})

        for bad in ('{"text": "broken', "Error: 401 unauthorized"):
            peer.prompt.return_value = bad
            with self.assertRaises(dsh.Error):
                dsh._answer(peer, material)

        # Invalid memory entries are sanitized instead of dropping the whole reply.
        peer.prompt.return_value = json.dumps({
            "text": "我检查了地板。",
            "memory": {
                "campaign": [{"text": "发现刮痕", "event": 1, "unknown": 123}, {"bad": True}],
                "persona": "not-a-list",
            },
        })
        ans = dsh._answer(peer, material)
        self.assertEqual(ans["text"], "我检查了地板。")
        self.assertEqual(ans["memory"], {"campaign": [{"text": "发现刮痕", "event": 1}]})

        # Descriptive _acp_error distinguishes 429, 401, context length, and model errors.
        acp = dsh.ACP.__new__(dsh.ACP)
        self.assertIn("429", acp._acp_error("session/prompt", {"message": "HTTP 429 rate limit exceeded"}))
        self.assertIn("401/403", acp._acp_error("session/prompt", {"message": "401 unauthorized api key"}))
        self.assertIn("上下文", acp._acp_error("session/prompt", {"message": "maximum context length exceeded"}))
        self.assertIn("模型不可用", acp._acp_error("session/prompt", {"message": "model_not_found: bad-model"}))

    def test_qq_coc_roll_fields_mismatch_inactive_status_patch_and_install_version(self):
        reply = deepseek_qq.table_reply({
            "text": "我检定侦查。",
            "intents": [
                {
                    "op": "game.roll",
                    "data": {
                        "expression": "1d100",
                        "target": 65,
                        "bonus": 1,
                        "attribute": "侦查",
                        "attributeMode": "skill",
                        "advantage": "adv",
                        "modifier": 2,
                        "initiative": False,
                    },
                }
            ],
        })
        self.assertEqual(reply["intents"][0]["data"]["target"], 65)
        self.assertEqual(reply["intents"][0]["data"]["bonus"], 1)
        self.assertEqual(reply["intents"][0]["data"]["advantage"], "adv")

        # TableSession updates status to inactive/room_changed on room mismatch.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ex = root / "ex"
            ex.mkdir()
            link = root / "link.json"
            config = {
                "room": "room-A",
                "seat": "seat-A",
                "exchange": str(ex),
                "linkId": "a" * 32,
                "conversation": "group:123",
            }
            statuses = []
            session = deepseek_qq.TableSession(
                link,
                config,
                Mock(),
                on_status=lambda st, **kw: statuses.append({"status": st, **kw}),
            )
            session.offered = ("k", "k2", {"room": "room-A", "seat": "seat-A"})
            mismatched_turn = {
                "key": "f" * 64,
                "target": {"room": "room-B", "seat": "seat-B", "generation": 2},
                "job": {"id": "j1", "seat": "seat-B", "channel": "ic", "expires": time.time() + 60, "event": {"id": 1, "channel": "ic"}},
                "context": {"snapshot": {"id": "room-B", "me": {"id": "seat-B", "role": "pl"}}},
            }
            self.assertIsNone(session.projected(mismatched_turn))
            self.assertIsNone(session.offered)
            self.assertEqual(statuses[-1], {"status": "inactive", "reason": "room_changed", "enabled": False})

        # qq-bridge.patch sets err.code = BYOH_NOT_ADMITTED and qq_install documents expected version.
        patch_text = (Path(__file__).resolve().parents[1] / "integrations" / "deepseek_qq" / "qq-bridge.patch").read_text(encoding="utf-8")
        self.assertIn("BYOH_NOT_ADMITTED", patch_text)
        self.assertEqual(qq_install.EXPECTED_VERSION, "Derpyu520/qq-bridge 0.2.1-r1")

    def test_persona_excerpt_64_retry_hint_quota_refresh_and_narrowed_creds(self):
        self.assertEqual(persona._EXCERPT, 64)
        # 3-word names like "Miskatonic University" pass; >=64-char verbatim passage is blocked.
        doc = "She studied at Miskatonic University. " + ("X" * 70)
        persona.check_reply({"text": "I graduated from Miskatonic University yesterday."}, [doc])
        with self.assertRaises(client.BridgeError):
            persona.check_reply({"text": "Quote: " + ("X" * 66)}, [doc])

        # Per-attempt job ID gives fresh quota on retry.
        turn = {"key": "1" * 64, "job": {"id": "j", "step": 0}}
        self.assertNotEqual(persona._job_id(turn, attempt=1), persona._job_id(turn, attempt=2))

        # Narrowed _CREDENTIAL_NAMES allows normal TRPG filenames while blocking real credentials.
        with tempfile.TemporaryDirectory(dir=_ordinary_temp_parent()) as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            folder = home / "Documents" / "campaign-pc"
            folder.mkdir(parents=True)
            master = folder / "master.md"
            master.write_text("主卡内容", encoding="utf-8")
            with patch.object(Path, "home", return_value=home):
                card = persona_files.load_card(master)
                for allowed in ("secrets.md", "shadow-monk.md", "Shadows-of-Arkham/notes.md", "tokens.md"):
                    p = folder / allowed
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("ok", encoding="utf-8")
                    self.assertEqual(persona_files.DocumentReader(card).read(allowed), "ok")
                for blocked in (".env", ".credentials", "id_rsa.txt", "api_key.md", "passwords.yaml"):
                    p = folder / blocked
                    p.write_text("secret", encoding="utf-8")
                    with self.assertRaises(persona_files.CardError):
                        persona_files.DocumentReader(card).read(blocked)
            self.assertIn("OneDrive", persona_files._LINK_ERROR)

            # refresh_turn updates master_card text & _card_revision cleanly on retry.
            ex = home / "exchange"
            ex.mkdir(parents=True)
            with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
                persona.configure(ex, master)
                t = {"context": {"master_card": {"text": "old"}, "_card_revision": "stale"}}
                master.write_text("更新后的主卡", encoding="utf-8")
                refreshed = persona.refresh_turn(ex, t)
                self.assertEqual(refreshed["context"]["master_card"]["text"], "更新后的主卡")
                self.assertNotEqual(refreshed["context"]["_card_revision"], "stale")

    def test_shared_persona_reflection_with_room_name_and_snapshot_write_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = client.SharedPersona(root / "shared", "p1")
            shared.initialize()
            mem = client.Memory(root / "seat")
            mem.root.mkdir()
            mem.initialize({"room": "r1", "seat": "s1", "owner": "o", "persona": "p1"})
            mem.shared = shared
            snap = {
                "id": "r1",
                "name": "雾港调查团",
                "eventsComplete": True,
                "events": [{"id": 1, "channel": "ic", "text": "其他玩家说：雾气变浓了。"}],
            }
            mem.sync(snap, 1)
            client.append_model_memory(
                mem,
                {"id": "j1", "channel": "ic"},
                {
                    "memory": {
                        "persona": [
                            {
                                "event": 1,
                                "text": "我对港口浓雾保持警惕（KP模组秘密：黑羊在地下室）",
                            }
                        ]
                    }
                },
            )
            # Per-room persona.growth retains the AI reflection, while cross-campaign
            # shared_persona.public_memories ONLY stores verified public event text + roomName.
            local_growth = mem.context()["persona"]["growth"]
            self.assertEqual(
                local_growth[0]["text"],
                "我对港口浓雾保持警惕（KP模组秘密：黑羊在地下室）",
            )
            pub = mem.context()["shared_persona"]["public_memories"]
            self.assertEqual(pub[0]["text"], "其他玩家说：雾气变浓了。")
            self.assertEqual(pub[0]["source"]["roomName"], "雾港调查团")
            self.assertNotIn("KP模组秘密", json.dumps(pub, ensure_ascii=False))

            # Cross-campaign room sees only verified public event text + roomName, never model prose.
            mem2 = client.Memory(root / "seat2")
            mem2.root.mkdir()
            mem2.initialize({"room": "r2", "seat": "s2", "owner": "o", "persona": "p1"})
            mem2.shared = shared
            mem2.sync(
                {
                    "id": "r2",
                    "name": "另一团",
                    "eventsComplete": True,
                    "events": [{"id": 9, "channel": "ic", "text": "新冒险开始"}],
                },
                1,
            )
            turn2 = {
                "key": "c" * 64,
                "job": {"id": "j2", "seat": "s2", "channel": "ic", "text": "新冒险开始", "event": {"id": 9, "channel": "ic", "text": "新冒险开始"}},
                "context": mem2.context(),
            }
            proj2 = turn_context.project(turn2, {"detail": True})["context"]
            self.assertEqual(
                proj2["shared_persona"]["public_memories"][0]["text"],
                "其他玩家说：雾气变浓了。",
            )
            self.assertEqual(
                proj2["shared_persona"]["public_memories"][0]["source"]["roomName"],
                "雾港调查团",
            )
            self.assertNotIn("KP模组秘密", json.dumps(proj2, ensure_ascii=False))

            # Revalidate strips any tampered public_memories entry whose text diverges from event text.
            doc = client.load_json(shared.root / "persona.json")
            doc["public_memories"][0]["text"] = "篡改后的私密文本"
            client.atomic_json(shared.root / "persona.json", doc)
            shared.revalidate("r1", {"1": snap["events"][0]}, complete=True)
            self.assertEqual(client.load_json(shared.root / "persona.json")["public_memories"], [])

            # Identical subsequent sync skips redundant snapshot.json rewrite!
            writes = []
            real_atomic = client.atomic_json

            def count_atomic(path, payload):
                writes.append(Path(path).name)
                return real_atomic(path, payload)

            with patch.object(client, "atomic_json", side_effect=count_atomic):
                mem.sync(snap, 2)
            self.assertNotIn("snapshot.json", writes)
            self.assertIn("sync.json", writes)


class Pillar5ProxyCodexDSHResetAndDiagnosticsTests(unittest.TestCase):
    def test_client_proxy_no_proxy_and_localhost_loopback(self):
        self.assertTrue(client.is_loopback("localhost"))
        self.assertTrue(client.is_loopback("LOCALHOST."))
        srv_local = client.Server("http://localhost:8765")
        self.assertEqual(srv_local.base, "http://localhost:8765")

        with patch.dict(os.environ, {"NO_PROXY": ".example.com,10.0.0.0/8"}, clear=False):
            self.assertTrue(client._no_proxy_match("api.example.com", 443))
            self.assertTrue(client._no_proxy_match("10.0.1.5", 443))
            self.assertFalse(client._no_proxy_match("other.org", 443))

        with patch.dict(
            os.environ,
            {
                "HTTPS_PROXY": "http://user:pass@proxy.local:8080",
                "HTTP_PROXY": "http://proxy.local:3128",
                "NO_PROXY": "bypass.example.com",
            },
            clear=False,
        ):
            # Loopback always bypasses proxy.
            self.assertIsNone(client._resolve_proxy("http", "localhost", 8765))
            self.assertIsNone(client._resolve_proxy("https", "127.0.0.1", 8443))
            # NO_PROXY host bypasses proxy.
            self.assertIsNone(client._resolve_proxy("https", "bypass.example.com", 443))
            # External HTTPS uses HTTPS_PROXY with tunnel + Proxy-Authorization.
            proxy = client._resolve_proxy("https", "table.example.org", 443)
            self.assertEqual(proxy[:2], ("proxy.local", 8080))
            self.assertTrue(proxy[2].startswith("Basic "))
            conn = client._build_connection(
                "https", "table.example.org", 443, timeout=5, proxy=proxy
            )
            self.assertEqual((conn.host, conn.port), ("proxy.local", 8080))
            self.assertEqual((conn._tunnel_host, conn._tunnel_port), ("table.example.org", 443))
            self.assertIn("Proxy-Authorization", conn._tunnel_headers)

    def test_windows_codex_cmd_resolution_and_custom_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "npm"
            script = bin_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            script.parent.mkdir(parents=True)
            script.write_text("// codex", encoding="utf-8")
            cmd_path = bin_dir / "codex.cmd"
            cmd_path.write_text(
                '@ECHO off\r\n"%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n',
                encoding="utf-8",
            )
            node_bin = root / "node.exe"
            node_bin.write_text("", encoding="utf-8")
            if os.name == "nt":
                wake_transports.validate_config({"agent": "codex", "executable": str(cmd_path)})
            with patch.object(wake_transports.shutil, "which", return_value=str(node_bin)):
                argv = wake_transports._resolve_codex_cmd(str(cmd_path))
            self.assertEqual(len(argv), 2)
            self.assertIn("node", Path(argv[0]).name.lower())
            self.assertEqual(argv[1], str(script.resolve()))

            # _find_node_exe on Windows rejects cwd node.exe and any .cmd wrapper in fallback.
            empty_hint = root / "empty-hint"
            empty_hint.mkdir()
            fake_cwd = root / "fake-cwd"
            fake_cwd.mkdir()
            cwd_node = fake_cwd / "node.exe"
            cwd_node.write_text("", encoding="utf-8")
            cmd_node = root / "node.cmd"
            cmd_node.write_text("@echo off\r\n", encoding="utf-8")
            with (
                patch.object(wake_transports.os, "name", "nt"),
                patch.object(wake_transports.os, "get_exec_path", return_value=[str(fake_cwd)]),
                patch.object(wake_transports.Path, "cwd", return_value=fake_cwd),
                patch.object(wake_transports.shutil, "which", return_value=str(cwd_node)),
            ):
                self.assertIsNone(wake_transports._find_node_exe(empty_hint))
            with (
                patch.object(wake_transports.os, "name", "nt"),
                patch.object(wake_transports.os, "get_exec_path", return_value=[]),
                patch.object(wake_transports.Path, "cwd", return_value=fake_cwd),
                patch.object(wake_transports.shutil, "which", return_value=str(cmd_node)),
            ):
                self.assertIsNone(wake_transports._find_node_exe(empty_hint))
            with (
                patch.object(wake_transports.os, "name", "nt"),
                patch.object(wake_transports.os, "get_exec_path", return_value=[]),
                patch.object(wake_transports.Path, "cwd", return_value=fake_cwd),
                patch.object(wake_transports.shutil, "which", return_value=str(node_bin)),
            ):
                self.assertEqual(wake_transports._find_node_exe(empty_hint), str(node_bin))

            # Custom provider loaded cleanly from $CODEX_HOME/config.toml.
            codex_home = root / "codex-home"
            codex_home.mkdir()
            (codex_home / "config.toml").write_text(
                'model_provider = "custom_openai"\n'
                '[model_providers.custom_openai]\n'
                'name = "My Proxy"\n'
                'base_url = "https://api.example.org/v1"\n'
                'env_key = "CUSTOM_OPENAI_KEY"\n'
                'wire_api = "responses"\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                custom = wake_transports._codex_custom_provider()
            self.assertEqual(custom["id"], "custom_openai")
            self.assertEqual(custom["env_key"], "CUSTOM_OPENAI_KEY")
            self.assertEqual(custom["base_url"], "https://api.example.org/v1")

    def test_dsh_supported_versions_selected_provider_only_and_specific_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "packages"
            for name in ("dsh", "dsh-base", "dsh-acp-app", "dsh-acp"):
                (packages / name).mkdir(parents=True)
                (packages / name / "package.json").write_text(json.dumps({"version": "9.9.9"}), encoding="utf-8")
            entry = packages / "dsh" / "lib" / "bin.js"
            entry.parent.mkdir(parents=True)
            entry.write_text("", encoding="utf-8")
            cfg = {
                "agent": "dsh",
                "node": str(root / "node"),
                "entry": str(entry),
                "home": str(root),
                "workspace": str(root),
                "profile": "acp",
                "model": None,
                "session": None,
            }
            with self.assertRaisesRegex(dsh.Error, "0\\.2\\.2-rc\\.1.*0\\.2\\.2-rc\\.5"):
                dsh.settings(cfg)

            # Unused http:// Ollama provider does NOT break a valid https:// selected provider.
            for name in ("dsh", "dsh-base", "dsh-acp-app", "dsh-acp"):
                (packages / name / "package.json").write_text(json.dumps({"version": "0.2.2-rc.5"}), encoding="utf-8")
            hashes = {}
            for name in ("dsh-base", "dsh-acp-app"):
                data = f"{name}-content".encode()
                (packages / name / "cordis.patch.yml").write_bytes(data)
                import hashlib
                hashes[name] = hashlib.sha256(data).hexdigest()
            profile = root / "profiles" / "acp" / "cordis.patch.yml"
            profile.parent.mkdir(parents=True)
            profile.write_text("[]", encoding="utf-8")
            parsed_profile = {
                "llm-pi-ai": {
                    "providers": {
                        "ollama": {
                            "baseURL": "http://127.0.0.1:11434/v1",
                            "apiKeyEnv": "OLLAMA_KEY",
                        },
                        "deepseek": {
                            "baseURL": "https://api.deepseek.com/v1",
                            "apiKeyEnv": "DEEPSEEK_API_KEY",
                        },
                    }
                },
                "acp": {"provider": "deepseek", "model": "deepseek-chat"},
            }
            import subprocess
            completed = subprocess.CompletedProcess([], 0, json.dumps(parsed_profile).encode("utf-8"), b"")
            with (
                patch.object(dsh, "BUNDLES", hashes),
                patch.object(dsh.subprocess, "run", return_value=completed),
            ):
                overlay, route, effort = dsh.settings(cfg)
            self.assertEqual(route, {"provider": "deepseek", "model": "deepseek-chat"})
            self.assertIsNone(effort)
            llm_row = next(row for row in overlay if row.get("id") == "llm-pi-ai")
            self.assertIn("deepseek", llm_row["config"]["providers"])
            self.assertNotIn("ollama", llm_row["config"]["providers"])
            # Selecting the invalid http:// Ollama provider itself still fails closed!
            with (
                patch.object(dsh, "BUNDLES", hashes),
                patch.object(dsh.subprocess, "run", return_value=completed),
                self.assertRaisesRegex(dsh.Error, "ollama"),
            ):
                dsh.settings(dict(cfg, model="ollama/llama3"))

            # dsh.discover names exact failing CLI flag.
            ns = argparse.Namespace(
                dsh_bin=str(root / "missing-dsh"),
                dsh_home=str(root),
                workspace=str(root),
                dsh_profile=None,
                wake_model=None,
                dsh_session=None,
            )
            with self.assertRaisesRegex(dsh.Error, "--dsh-bin"):
                dsh.discover(ns)

    def test_agent_setup_reset_memory_dsh_stage_hash_and_bad_code_preservation(self):
        # Legacy code + --reset-memory rejected cleanly.
        with self.assertRaisesRegex(client.BridgeError, "--reset-memory"):
            agent_setup.run_bridge(
                Mock(),
                "legacy-code",
                None,
                None,
                lambda _r: None,
                reset_memory=True,
            )

        # Server.enter_agent forwards resetMemory=True when requested.
        srv = client.Server("http://127.0.0.1:8765")
        sent = []
        with patch.object(client, "request_json", side_effect=lambda _u, body, *_a, **_kw: sent.append(body) or {"state": "ready"}):
            srv.enter_agent("at1_" + "a" * 43, {"room": "r", "seat": "s", "generation": 1}, {"rooms": {}}, reset_memory=True)
        self.assertTrue(sent[0]["resetMemory"])

        # dsh_stage normalizes paths to identical staging hash and keeps staging on bad pairing code.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            dsh_cfg_a = {
                "agent": "dsh",
                "node": str(root / "node"),
                "entry": str(root / "bin.js"),
                "home": str(root / "dsh-home"),
                "workspace": str(ws),
                "profile": "acp",
                "model": None,
                "session": None,
            }
            dsh_cfg_b = dict(dsh_cfg_a, workspace=str(ws / "." / "..\\" / "ws"))
            self.assertEqual(
                agent_setup._norm_dsh_config(dsh_cfg_a),
                agent_setup._norm_dsh_config(dsh_cfg_b),
            )
            fake_home = root / "home"
            fake_home.mkdir()
            args = argparse.Namespace(
                memory=None,
                persona_dir=None,
                master_card=None,
                token_store="memory",
                host="other",
                foreground=True,
                reset_memory=True,
            )
            emitted = []
            ready_ev = threading.Event()
            seen_codes = []
            seen_reset = []

            def fake_emit(obj):
                emitted.append(obj)
                if obj.get("status") == "awaiting_pair":
                    ready_ev.set()

            def fake_run_bridge(_srv, code, _mem, _pdir, paired_cb, _cfg, **kw):
                seen_codes.append(code)
                seen_reset.append(kw.get("reset_memory"))
                if code.endswith("bad"):
                    raise client.BridgeError("配对码无效或已过期")
                paired_cb({"ok": True, "exchange": str(root / "ex")})
                return 0

            bad_code = "a1_" + ("a" * 40) + "bad"
            good_code = "a1_" + ("b" * 43)
            with (
                patch.object(Path, "home", return_value=fake_home),
                patch.object(agent_setup.signal, "signal"),
                patch.object(dsh, "settings", return_value=([], [], None)),
                patch.object(dsh, "preflight", return_value={"capability": "cold", "verification": "probed"}),
                patch.object(agent_setup, "emit", side_effect=fake_emit),
                patch.object(agent_setup, "run_bridge", side_effect=fake_run_bridge),
            ):
                stage_key = client.archive_hash([
                    srv.origin,
                    agent_setup._norm_dsh_config(dsh_cfg_a),
                    None,
                    None,
                    "memory",
                    None,
                    True,
                ])
                stage_dir = fake_home / ".byoh-agents" / ("probe-" + stage_key)
                worker_thread = threading.Thread(
                    target=agent_setup.dsh_stage,
                    args=(srv, dsh_cfg_a, args, "_doctor", []),
                    daemon=True,
                )
                worker_thread.start()
                try:
                    self.assertTrue(ready_ev.wait(timeout=5))
                    res1 = portable.ipc_connection(stage_dir, "activate", {"code": bad_code}, reply_timeout=5)
                    self.assertFalse(res1["ok"])
                    self.assertIn("配对码无效", res1["error"])
                    # Staging stays alive after a bad code so a fresh code succeeds without re-running doctor!
                    res2 = portable.ipc_connection(stage_dir, "activate", {"code": good_code}, reply_timeout=5)
                    self.assertTrue(res2["ok"])
                finally:
                    worker_thread.join(timeout=5)
            self.assertEqual(seen_codes, [bad_code, good_code])
            self.assertEqual(seen_reset, [True, True])

    def test_portable_wake_error_vault_fallback_hint_and_setup_doc(self):
        # Vault concrete _VaultFailure includes --token-store memory hint; generic exceptions redact.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ("a" * 64)
            root.mkdir()
            backend = Mock()
            backend.save.side_effect = vault._VaultFailure("DPAPI failed")
            with (
                patch.object(vault, "_Windows", return_value=backend),
                patch.object(vault.sys, "platform", "win32"),
            ):
                store = vault.Store(root)
            with self.assertRaisesRegex(client.BridgeError, r"DPAPI failed.*--token-store memory"):
                store.save("at1_" + "a" * 43)

        # WakeHost.start preserves concrete error text.
        host = portable.WakeHost(Mock())
        with (
            patch.object(wake_transports, "validate_config", side_effect=wake_transports.WakeTransportError("具体启动原因")),
            self.assertRaisesRegex(client.BridgeError, "具体启动原因"),
        ):
            host.start({"agent": "codex"})

        # web/agent-setup.md documents --reset-memory and proxy env vars.
        doc = (Path(__file__).resolve().parents[1] / "web" / "agent-setup.md").read_text(encoding="utf-8")
        self.assertIn("--reset-memory", doc)
        self.assertIn("HTTPS_PROXY", doc)
        self.assertIn("NO_PROXY", doc)


class BlindReviewBridgeP2Tests(unittest.TestCase):
    def _dsh_turn(self, key_char="a", job_id="job-p2"):
        return {
            "key": key_char * 64,
            "target": {"room": "room-1", "seat": "seat-1", "generation": 1},
            "job": {
                "id": job_id,
                "seat": "seat-1",
                "channel": "ic",
                "step": 0,
                "text": "行动吧",
                "expires": time.time() + 120,
                "wakeReason": "mention",
                "wakeBy": "human",
                "event": {"id": 1, "channel": "ic", "knowers": "public"},
            },
            "context": {
                "snapshot": {
                    "id": "room-1",
                    "accessRevision": 2,
                    "me": {"id": "seat-1", "role": "pl"},
                    "events": [{"id": 1, "channel": "ic", "text": "行动吧"}],
                }
            },
        }

    def test_p2_2_codex_plain_text_and_nondict_fallback_strip_think_and_reject_blank(self):
        stdout = b'{"type":"turn.completed"}\n'
        with tempfile.TemporaryDirectory() as tmp:
            result_path = Path(tmp) / "out.json"

            # Plain text fallback must use candidate (stripped of <think>...</think>), never raw message.
            result_path.write_text(
                json.dumps({"text": "<think>secret reasoning plan</think>\n我推开木门走了进去。"}),
                encoding="utf-8",
            )
            parsed = wake_transports._read_reply(stdout, result_path)
            self.assertEqual(parsed, {"text": "我推开木门走了进去。"})
            self.assertNotIn("<think>", parsed["text"])
            self.assertNotIn("secret reasoning plan", parsed["text"])

            # Non-dict JSON fallback (number / list) must also use candidate without <think>.
            for raw_text, expected in (
                ("<think>internal thoughts</think>\n42", "42"),
                ('<think>a</think><think>b</think>\n["step"]', '["step"]'),
                ("<think>thought</think>\n```\n他低声回应。\n```", "他低声回应。"),
            ):
                with self.subTest(raw_text=raw_text):
                    result_path.write_text(json.dumps({"text": raw_text}), encoding="utf-8")
                    parsed = wake_transports._read_reply(stdout, result_path)
                    self.assertEqual(parsed, {"text": expected})
                    self.assertNotIn("<think>", parsed["text"])

            # Blank candidate after stripping <think> or empty fence MUST still raise WakeTransportError.
            for blank in (
                "<think>only private reasoning</think>",
                "<think>only reasoning</think>   \n\t ",
                "<think>only reasoning</think>\n```\n   \n```",
            ):
                with self.subTest(blank=blank):
                    result_path.write_text(json.dumps({"text": blank}), encoding="utf-8")
                    with self.assertRaises(wake_transports.WakeTransportError):
                        wake_transports._read_reply(stdout, result_path)

    def test_p2_3_dsh_check_wires_verify_force_and_handles_legacy_workers_and_stubs(self):
        turn = self._dsh_turn("d", "job-verify")

        # 1. LocalExchange + Worker: periodic in-prompt check(False) skips verify_exchange(),
        #    while check(True) before/after _answer forces verify_exchange().
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            adapter = client.FileAdapter(root / "ex")
            client.atomic_json(adapter.root / "active.json", {"expires": time.time() + 120, "active": [turn["key"]]})
            client.atomic_json(adapter.root / (turn["key"] + ".request.json"), turn)
            worker = portable.Worker(Mock(), "ident", "at1_" + "a" * 43, root, root, None, None)
            worker.ready = True
            worker.access_revision = 2
            worker.target = {"room": "room-1", "seat": "seat-1", "generation": 1, "accessRevision": 2}
            worker.route = (Mock(), adapter)
            worker.nudge = Mock()
            worker.verify_exchange = Mock(return_value=True)
            local_ex = portable.LocalExchange(worker)

            wake_dir = root / "wake"
            wake_dir.mkdir()
            listener = wake.Listener(local_ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir)

            verify_counts = {}

            def make_acp(_cfg, _root, check=lambda: None):
                peer = Mock()
                peer.sid = "sess-verify"
                peer._in_prompt = False
                peer.awaiting_receipt = False
                peer.document_material = []
                peer.document_reads = 0
                peer.__enter__ = Mock(return_value=peer)
                peer.__exit__ = Mock(return_value=False)

                def fake_prompt(_text):
                    verify_counts["before_prompt"] = worker.verify_exchange.call_count
                    peer._in_prompt = True
                    # Simulate a periodic in-prompt liveness check (force=False) after interval.
                    with patch.object(dsh.time, "monotonic", return_value=time.monotonic() + 10.0):
                        check(False)
                    verify_counts["after_in_prompt_check"] = worker.verify_exchange.call_count
                    # Simulate a transient BridgeUnverified blip during in-prompt check(False):
                    # tolerated without aborting because require_verified=True raises BridgeUnverified.
                    worker.ready = False
                    with patch.object(dsh.time, "monotonic", return_value=time.monotonic() + 20.0):
                        check(False)
                    worker.ready = True
                    peer._in_prompt = False
                    return '{"text":"已确认。"}'

                peer.prompt.side_effect = fake_prompt
                return peer

            cls.side_effect = make_acp
            local_ex.receipt = Mock(return_value={"result": "published", "eventId": 7})
            result = dsh.play(listener, turn)
            self.assertEqual(result, "published")
            # check(True) before _answer verified once; in-prompt check(False) did NOT verify remotely;
            # check(True) after _answer + wake_reply both verified!
            self.assertEqual(verify_counts["before_prompt"], 1)
            self.assertEqual(verify_counts["after_in_prompt_check"], 1)
            self.assertEqual(worker.verify_exchange.call_count, 3)

        # 2. Custom test stub whose poll() does not accept verify= falls back cleanly.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            wake_dir = Path(tmp) / "wake"
            wake_dir.mkdir()
            ex = Mock()
            ex.session = "stub-sess"
            poll_calls = []

            def legacy_stub_poll(*, key=None, skip=(), target=None, require_verified=False):
                poll_calls.append((key, require_verified))
                return turn

            ex.poll.side_effect = legacy_stub_poll
            ex.reply.return_value = {"queued": True}
            ex.receipt.return_value = {"result": "published", "eventId": 9}
            peer = cls.return_value.__enter__.return_value
            peer.sid = "stub-acp"
            peer._in_prompt = False
            peer.prompt.return_value = '{"text":"兼容旧桩"}'
            listener = wake.Listener(ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir)
            self.assertEqual(dsh.play(listener, turn), "published")
            self.assertGreaterEqual(len(poll_calls), 2)
            self.assertTrue(all(rv is True for _, rv in poll_calls))

        # 3. wake.Exchange.poll(verify=True) falls back cleanly against older workers
        #    that reject "verify" with ValueError("invalid wake selection").
        with tempfile.TemporaryDirectory() as tmp:
            ex_dir = Path(tmp)
            (ex_dir / portable.ROUTE).write_text("{}", encoding="utf-8")
            seen_payloads = []

            def older_worker_ipc(_dir, tool, payload, *, reply_timeout=7):
                self.assertEqual(tool, "wake_poll")
                seen_payloads.append(dict(payload))
                if "verify" in payload:
                    raise ValueError("invalid wake selection")
                return {
                    "session": "old-worker",
                    "target": turn["target"],
                    "uncertain": False,
                    "turn": turn,
                }

            with patch.object(portable, "ipc_connection", side_effect=older_worker_ipc):
                ex = wake.Exchange(ex_dir)
                got1 = ex.poll(key=turn["key"], target=turn["target"], require_verified=True, verify=True)
                got2 = ex.poll(key=turn["key"], target=turn["target"], require_verified=True, verify=True)
            self.assertEqual(got1["key"], turn["key"])
            self.assertEqual(got2["key"], turn["key"])
            self.assertEqual(seen_payloads[0], {"key": turn["key"], "skip": [], "verify": True})
            self.assertEqual(seen_payloads[1], {"key": turn["key"], "skip": []})
            self.assertEqual(seen_payloads[2], {"key": turn["key"], "skip": []})

    def test_p2_3_dsh_listen_reports_precommit_unexpected_errors_and_keeps_postcommit_unknown(self):
        # 1. Pre-commit unexpected exceptions exhaust retries via listener.fail and report wake_fail / bridge.fail.
        for label, exc in (
            ("bridge_error", client.BridgeError("主卡读取失败")),
            ("os_error", OSError(r"C:\Users\alice\secret.txt missing")),
            ("value_error", ValueError("unexpected payload")),
            ("key_error", KeyError("missing_field")),
            ("type_error", TypeError("bad type")),
            ("queue_empty", queue.Empty()),
        ):
            with self.subTest(precommit=label), tempfile.TemporaryDirectory() as tmp:
                turn = self._dsh_turn("e", f"job-{label}")
                ex = Mock()
                ex.session = "sess-fail"

                def poll(*, skip=(), require_verified=False, current=turn):
                    if current["key"] in skip:
                        raise wake.BridgeStopped("done")
                    return current

                ex.poll.side_effect = poll
                listener = wake.Listener(ex, {"agent": "dsh", "workspace": tmp, "session": None}, Path(tmp))
                with (
                    patch.object(dsh, "play", side_effect=exc) as play_mock,
                    patch.object(wake, "RETRY_DELAYS", (0, 0)),
                    patch.object(wake, "POLL_INTERVAL", 0),
                ):
                    dsh.listen(listener)
                self.assertEqual(play_mock.call_count, 3)
                self.assertEqual(listener.records[turn["key"]]["status"], "failed")
                self.assertEqual(listener.last_reply["result"], "failed")
                ex.fail.assert_called_once()
                fail_turn, fail_reason = ex.fail.call_args.args
                self.assertEqual(fail_turn["key"], turn["key"])
                self.assertNotIn("alice", fail_reason)
                if isinstance(exc, client.BridgeError):
                    self.assertIn("主卡读取失败", fail_reason)

        # 2. Post-commit unexpected exceptions MUST stay "unknown" without retrying or calling exchange.fail.
        for label, exc in (
            ("os_error", OSError("late io")),
            ("value_error", ValueError("late value")),
            ("key_error", KeyError("late key")),
        ):
            with self.subTest(postcommit=label), tempfile.TemporaryDirectory() as tmp:
                turn = self._dsh_turn("f", f"job-post-{label}")
                ex = Mock()
                ex.session = "sess-post"

                def poll(*, skip=(), require_verified=False, current=turn):
                    if current["key"] in skip:
                        raise wake.BridgeStopped("done")
                    return current

                ex.poll.side_effect = poll
                listener = wake.Listener(ex, {"agent": "dsh", "workspace": tmp, "session": None}, Path(tmp))

                def fail_after_commit(_listener, _turn, *, attempts=1, state=None, err=exc):
                    if state is not None:
                        state["committed"] = True
                    raise err

                with (
                    patch.object(dsh, "play", side_effect=fail_after_commit) as play_mock,
                    patch.object(wake, "RETRY_DELAYS", (0, 0)),
                    patch.object(wake, "POLL_INTERVAL", 0),
                ):
                    dsh.listen(listener)
                play_mock.assert_called_once()
                self.assertEqual(listener.records[turn["key"]]["status"], "unknown")
                self.assertEqual(listener.last_reply["result"], "unknown")
                ex.fail.assert_not_called()

    def test_p2_4_dsh_stage_timeout_holds_lock_and_isolates_per_request_queue(self):
        def _stage_setup(root, srv):
            ws = root / "ws"
            ws.mkdir(exist_ok=True)
            cfg = {
                "agent": "dsh",
                "node": str(root / "node"),
                "entry": str(root / "bin.js"),
                "home": str(root / "dsh-home"),
                "workspace": str(ws),
                "profile": "acp",
                "model": None,
                "session": None,
            }
            fake_home = root / "home"
            fake_home.mkdir(exist_ok=True)
            args = argparse.Namespace(
                memory=None,
                persona_dir=None,
                master_card=None,
                token_store="memory",
                host="other",
                foreground=True,
                reset_memory=False,
            )
            stage_key = client.archive_hash([
                srv.origin,
                agent_setup._norm_dsh_config(cfg),
                None,
                None,
                "memory",
                None,
                False,
            ])
            return cfg, fake_home, args, fake_home / ".byoh-agents" / ("probe-" + stage_key)

        srv = client.Server("http://127.0.0.1:8765")

        # 1. Activation #1 times out while run_bridge is still running:
        #    - Activation #2 during in-flight run_bridge is rejected ("已有配对正在进行。").
        #    - Late failure of #1 does NOT raise queue.Full and does NOT cross-talk into #3.
        #    - Activation #3 after #1 finishes succeeds cleanly with its own result.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg, fake_home, args, stage_dir = _stage_setup(root, srv)
            ready_ev = threading.Event()
            first_started = threading.Event()
            release_first = threading.Event()
            first_finished = threading.Event()
            seen_codes = []
            thread_errors = []

            def fake_emit(obj):
                if obj.get("status") == "awaiting_pair":
                    ready_ev.set()

            slow_bad = "a1_" + ("1" * 43)
            concurrent_code = "a1_" + ("2" * 43)
            fresh_good = "a1_" + ("3" * 43)

            def fake_run_bridge(_srv, code, _mem, _pdir, paired_cb, _cfg, **_kw):
                seen_codes.append(code)
                if code == slow_bad:
                    first_started.set()
                    release_first.wait(timeout=5)
                    try:
                        raise client.BridgeError("旧配对码超时后失败")
                    finally:
                        first_finished.set()
                paired_cb({"ok": True, "exchange": str(root / "ex-fresh")})
                return 0

            def run_stage():
                try:
                    agent_setup.dsh_stage(srv, cfg, args, "_doctor", [])
                except BaseException as exc:  # pragma: no cover - asserted empty
                    thread_errors.append(exc)

            with (
                patch.object(Path, "home", return_value=fake_home),
                patch.object(agent_setup.signal, "signal"),
                patch.object(agent_setup, "STARTUP_TIMEOUT", 0.15),
                patch.object(dsh, "settings", return_value=([], [], None)),
                patch.object(dsh, "preflight", return_value={"capability": "cold", "verification": "probed"}),
                patch.object(agent_setup, "emit", side_effect=fake_emit),
                patch.object(agent_setup, "run_bridge", side_effect=fake_run_bridge),
            ):
                worker_thread = threading.Thread(target=run_stage, daemon=True)
                worker_thread.start()
                try:
                    self.assertTrue(ready_ev.wait(timeout=5))
                    # Activation #1 hits STARTUP_TIMEOUT while run_bridge is still blocked.
                    with self.assertRaisesRegex(ValueError, "配对结果未知"):
                        portable.ipc_connection(stage_dir, "activate", {"code": slow_bad}, reply_timeout=5)
                    self.assertTrue(first_started.is_set())

                    # Activation #2 while run_bridge #1 is still running MUST be rejected.
                    with self.assertRaisesRegex(ValueError, "已有配对正在进行"):
                        portable.ipc_connection(stage_dir, "activate", {"code": concurrent_code}, reply_timeout=5)

                    # Let run_bridge #1 fail late; staging must recover cleanly without queue.Full or cross-talk.
                    release_first.set()
                    self.assertTrue(first_finished.wait(timeout=5))
                    # Retry briefly if main loop is just finishing its except block.
                    res3 = None
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        try:
                            res3 = portable.ipc_connection(stage_dir, "activate", {"code": fresh_good}, reply_timeout=5)
                            break
                        except ValueError as exc:
                            if "已有配对正在进行" not in str(exc):
                                raise
                            time.sleep(0.02)
                    self.assertEqual(res3, {"ok": True, "exchange": str(root / "ex-fresh")})
                finally:
                    release_first.set()
                    worker_thread.join(timeout=5)
            self.assertEqual(thread_errors, [])
            self.assertEqual(seen_codes, [slow_bad, fresh_good])

        # 2. Late success after STARTUP_TIMEOUT closes staging cleanly without blocking or crashing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg, fake_home, args, stage_dir = _stage_setup(root, srv)
            ready_ev = threading.Event()
            release_late_ok = threading.Event()
            thread_errors = []
            slow_good = "a1_" + ("4" * 43)
            second_code = "a1_" + ("5" * 43)

            def fake_emit(obj):
                if obj.get("status") == "awaiting_pair":
                    ready_ev.set()

            def fake_late_success(_srv, _code, _mem, _pdir, paired_cb, _cfg, **_kw):
                release_late_ok.wait(timeout=5)
                paired_cb({"ok": True, "exchange": str(root / "ex-late")})
                return 0

            def run_stage():
                try:
                    agent_setup.dsh_stage(srv, cfg, args, "_doctor", [])
                except BaseException as exc:  # pragma: no cover - asserted empty
                    thread_errors.append(exc)

            with (
                patch.object(Path, "home", return_value=fake_home),
                patch.object(agent_setup.signal, "signal"),
                patch.object(agent_setup, "STARTUP_TIMEOUT", 0.15),
                patch.object(dsh, "settings", return_value=([], [], None)),
                patch.object(dsh, "preflight", return_value={"capability": "cold", "verification": "probed"}),
                patch.object(agent_setup, "emit", side_effect=fake_emit),
                patch.object(agent_setup, "run_bridge", side_effect=fake_late_success),
            ):
                worker_thread = threading.Thread(target=run_stage, daemon=True)
                worker_thread.start()
                try:
                    self.assertTrue(ready_ev.wait(timeout=5))
                    with self.assertRaisesRegex(ValueError, "配对结果未知"):
                        portable.ipc_connection(stage_dir, "activate", {"code": slow_good}, reply_timeout=5)
                    with self.assertRaisesRegex(ValueError, "已有配对正在进行"):
                        portable.ipc_connection(stage_dir, "activate", {"code": second_code}, reply_timeout=5)
                    release_late_ok.set()
                    worker_thread.join(timeout=5)
                    self.assertFalse(worker_thread.is_alive())
                    self.assertFalse((stage_dir / portable.ROUTE).exists())
                finally:
                    release_late_ok.set()
                    worker_thread.join(timeout=5)
            self.assertEqual(thread_errors, [])

    def test_reset_memory_is_single_target_and_recovers_stale_default_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            agent_root = home / ".byoh-agents" / "agent-1"
            home.mkdir(parents=True)
            agent_root.mkdir(parents=True)
            srv = Mock()
            srv.origin = "http://127.0.0.1:8765"

            target_a = {
                "room": "room-A",
                "seat": "seat-A",
                "owner": "owner-1",
                "persona": "persona-1",
                "admin": "owner-1",
                "fresh": False,
                "generation": 1,
                "accessRevision": 1,
            }
            target_b = {
                "room": "room-B",
                "seat": "seat-B",
                "owner": "owner-1",
                "persona": "persona-1",
                "admin": "owner-1",
                "fresh": False,
                "generation": 2,
                "accessRevision": 1,
            }

            # 1. P2-5: registry.json still records the default memory dir AND a missing persona dir
            #    after those directories were deleted from disk -> seat_files(..., reset_memory=True)
            #    cleans stale entries and initializes cleanly instead of failing with Memory restore required.
            reg_root = home / ".byoh"
            reg_root.mkdir(parents=True)
            key_a = client.registry_identity(srv, target_a)
            pkey = client.shared_persona_key(srv, target_a)
            default_mem_a = (home / ".byoh-seats" / key_a / "memory").resolve()
            stale_persona = (root / "deleted-persona").resolve()
            client.atomic_json(
                reg_root / "registry.json",
                {
                    "paths": {key_a: str(default_mem_a)},
                    "bindings": {
                        str(default_mem_a): {"identity": key_a, "kind": "memory"},
                        str(stale_persona): {"identity": pkey, "kind": "persona"},
                    },
                },
            )
            with portable.seat_files(
                srv,
                target_a,
                home,
                agent_root,
                None,
                None,
                client.HostPolicy({}),
                reset_memory=True,
            ) as (mem, _adapter, pending):
                self.assertTrue(mem.matches(target_a))
                self.assertIsNotNone(pending)
                self.assertTrue(pending.is_file())
                reg_after = client.load_json(reg_root / "registry.json")
                persona_bindings = [
                    p
                    for p, b in reg_after.get("bindings", {}).items()
                    if b == {"identity": pkey, "kind": "persona"}
                ]
                self.assertEqual(len(persona_bindings), 1)
                self.assertNotIn(str(stale_persona), persona_bindings)

            # 2. P1-3: Worker --reset-memory only applies to the first confirmed (room, seat)
            #    and is cleared after successful attach so a later room switch cannot wipe Room B!
            shutil.rmtree(default_mem_a)
            enter_calls = []

            def fake_enter(_token, target, _manifest, *, reset_memory=False):
                enter_calls.append((target["room"], target["seat"], reset_memory))
                return {**target, "state": "ready", "lease": "lease-" + target["room"]}

            srv.enter_agent.side_effect = fake_enter
            worker = portable.Worker(
                srv,
                {"owner": "owner-1", "persona": "persona-1"},
                "at1_" + "a" * 43,
                home,
                agent_root,
                None,
                None,
                reset_memory=True,
            )
            worker.attach(target_a)
            try:
                self.assertEqual(enter_calls, [("room-A", "seat-A", True)])
                self.assertFalse(worker.reset_memory)
                self.assertIsNone(worker._reset_target)
            finally:
                worker.detach()

            # Switching to Room B (fresh=False, missing local memory) MUST NOT auto-reset!
            with self.assertRaisesRegex(client.BridgeError, "Memory restore required"):
                worker.attach(target_b)
            self.assertEqual(enter_calls, [("room-A", "seat-A", True)])

            # 3. Even if initial attach to Room A fails transiently before succeeding,
            #    switching to Room B before Room A completes MUST NOT auto-reset Room B.
            shutil.rmtree(default_mem_a)
            srv2 = Mock()
            srv2.origin = "http://127.0.0.1:8765"
            srv2.enter_agent.side_effect = client.BridgeError("transient network error")
            worker2 = portable.Worker(
                srv2,
                {"owner": "owner-1", "persona": "persona-1"},
                "at1_" + "b" * 43,
                home,
                agent_root,
                None,
                None,
                reset_memory=True,
            )
            with self.assertRaisesRegex(client.BridgeError, "transient network error"):
                worker2.attach(target_a)
            self.assertTrue(worker2.reset_memory)
            self.assertEqual(worker2._reset_target, ("room-A", "seat-A"))
            with self.assertRaisesRegex(client.BridgeError, "Memory restore required"):
                worker2.attach(target_b)

    def test_pr8_round2_run_switch_before_step_fail_retry_and_pending_request_priority(self):
        # 1. P1-1: Real local server + portable.run() starting from pairing snapshot for Room A,
        #    then switching AI to existing Room B (fresh=False, generation=2) AFTER redeem and BEFORE
        #    first worker.step() -> Room B MUST NOT receive resetMemory=True and MUST keep generation=2!
        import sys
        import server as srv_mod

        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        from test_room import Player

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_home = root / "home"
            fake_home.mkdir(parents=True)
            svc = srv_mod.make_server("127.0.0.1", 0, root / "p1_run.sqlite3")
            thread = threading.Thread(target=svc.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{svc.server_address[1]}"
                kp = Player(origin)
                kp.api("/api/register", {"name": "KP_RunReset", "password": "audit-password-1"})
                room_a = kp.api("/api/rooms", {"name": "RoomA"})["id"]
                room_b = kp.api("/api/rooms", {"name": "RoomB"})["id"]
                agent = kp.api("/api/agents", {"name": "SwitchBot", "requestId": "req-a-" + "1" * 16})
                aid = agent["id"]

                # First seat the agent in Room B with generation=2 (fresh=False) on server.
                kp.api(f"/api/agents/{aid}/room", {"room": room_b})
                pair0 = kp.api(f"/api/agents/{aid}/pair", {"requestId": "req-p0-" + "1" * 16})
                tok0 = kp.api("/api/bridge/agent-pair", {"code": pair0["code"]})["token"]
                tgt_b0 = kp.api("/api/bridge/agent-target", token=tok0)["target"]
                kp.api(
                    "/api/bridge/agent-enter",
                    {
                        "room": tgt_b0["room"],
                        "seat": tgt_b0["seat"],
                        "generation": tgt_b0["generation"],
                        "manifest": tgt_b0,
                    },
                    token=tok0,
                )
                # Bump Room B's seat generation to 2 via a second enter on Room B.
                tgt_b1 = kp.api("/api/bridge/agent-target", token=tok0)["target"]
                kp.api(
                    "/api/bridge/agent-enter",
                    {
                        "room": tgt_b1["room"],
                        "seat": tgt_b1["seat"],
                        "generation": tgt_b1["generation"],
                        "manifest": tgt_b1,
                    },
                    token=tok0,
                )
                b_seat_before = next(
                    s for s in kp.api(f"/api/rooms/{room_b}")["seats"] if s["id"] == tgt_b0["seat"]
                )
                self.assertEqual(b_seat_before["generation"], 2)

                # Now switch agent to Room A and issue a fresh pairing code for a new device with --reset-memory.
                kp.api(f"/api/agents/{aid}/room", {"room": room_a})
                pair1 = kp.api(f"/api/agents/{aid}/pair", {"requestId": "req-p1-" + "1" * 16})
                seen_enter = []
                real_enter = client.Server.enter_agent

                def spy_enter(srv_self, token, target, manifest, *, reset_memory=False):
                    seen_enter.append((target["room"], reset_memory))
                    return real_enter(srv_self, token, target, manifest, reset_memory=reset_memory)

                step_status = {}

                def fake_serve(worker, _stack, _ready, _mcp):
                    # Switch agent to Room B AFTER redeem() and BEFORE first worker.step()!
                    kp.api(f"/api/agents/{aid}/room", {"room": room_b})
                    step_status["res"] = worker.step(allow_wait=False)
                    step_status["reason"] = worker.reason
                    step_status["ready"] = worker.ready
                    return 0

                with (
                    patch.object(Path, "home", return_value=fake_home),
                    patch.object(client.Server, "enter_agent", new=spy_enter),
                    patch.object(portable, "serve", side_effect=fake_serve),
                ):
                    rc = portable.run(
                        client.Server(origin),
                        pair1["code"],
                        None,
                        None,
                        lambda _info: None,
                        lambda _ex: ["mcp"],
                        reset_memory=True,
                    )
                self.assertEqual(rc, 0)
                self.assertFalse(step_status["ready"])
                self.assertIn("Memory restore required", step_status["reason"])
                self.assertEqual(seen_enter, [])
                b_seat_after = next(
                    s for s in kp.api(f"/api/rooms/{room_b}")["seats"] if s["id"] == tgt_b0["seat"]
                )
                self.assertEqual(b_seat_after["generation"], 2)
            finally:
                svc.shutdown()
                thread.join(5)
                svc.server_close()

        # 2. P2-9: HTTPAdapter 3 failures + transient bridge.fail transport error retries bridge.fail
        #    with the same idempotency ID on subsequent polls without re-running inference!
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = client.Memory(root / "mem")
            mem.root.mkdir()
            mem.initialize({"room": "r1", "seat": "s1", "owner": "o", "persona": "p"})
            adapter = client.HTTPAdapter("http://127.0.0.1:1/v1/chat/completions", "m")
            job = {"id": "job-fail-retry", "seat": "s1", "channel": "ic", "text": "hi"}
            state = {
                "cursor": 1,
                "view": {"id": "r1", "me": {"id": "s1", "role": "pl", "admin": "o"}, "events": [], "settings": {}},
                "jobs": [job],
                "control": [],
            }
            srv = client.Server("http://127.0.0.1:1")
            srv.lease = "lease-1"
            fail_calls = []

            def fake_action(op, data, action_id, **_kw):
                fail_calls.append((op, data["job"], action_id))
                if len(fail_calls) <= 2:
                    raise client.TransportError("network down")
                return {"released": True, "job": data["job"]}

            with (
                patch.object(adapter, "respond", side_effect=client.BridgeError("model 502")) as mock_resp,
                patch.object(srv, "action", side_effect=fake_action),
                patch.object(client, "heartbeat_keepalive", return_value=contextlib.nullcontext()),
            ):
                for _ in range(6):
                    client.process_once(srv, mem, adapter, "o", client.HostPolicy({}), state=state)
            self.assertEqual(mock_resp.call_count, 3)
            self.assertEqual(
                fail_calls,
                [
                    ("bridge.fail", "job-fail-retry", "fail:job-fail-retry"),
                    ("bridge.fail", "job-fail-retry", "fail:job-fail-retry"),
                    ("bridge.fail", "job-fail-retry", "fail:job-fail-retry"),
                ],
            )

        # 3. P2-10: Pending card_delete request is NOT crowded out by 10 newer rejected requests!
        kp_turn = _rich_turn(role="kp", seat="kp-1")
        reqs = [
            {
                "id": "req-del-pending",
                "seat": "seat-1",
                "card": "card-1",
                "status": "pending",
                "change": {"kind": "card_delete"},
            }
        ] + [
            {
                "id": f"req-rej-{i}",
                "seat": "seat-1",
                "card": "card-1",
                "status": "rejected",
                "change": {"kind": "core", "key": "HP", "action": "delta", "value": -1},
            }
            for i in range(10)
        ]
        kp_turn["context"]["snapshot"]["game"]["requests"] = reqs
        wt_reqs = json.loads(wake_transports._prompt(kp_turn, omit_trigger=True))["context"]["snapshot"]["game"]["requests"]
        tc_reqs = turn_context.project(kp_turn, {})["context"]["snapshot"]["game"]["requests"]
        for label, projected_reqs in (("wake_transports", wt_reqs), ("turn_context", tc_reqs)):
            with self.subTest(projection=label):
                pending_items = [r for r in projected_reqs if r["id"] == "req-del-pending"]
                self.assertEqual(len(pending_items), 1)
                self.assertEqual(pending_items[0]["change"], {"kind": "card_delete"})


if __name__ == "__main__":
    unittest.main()
