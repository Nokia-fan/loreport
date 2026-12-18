"""Pair the local file bridge and expose its exchange through MCP or one-shot commands."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

from . import client, device, persona, portable

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
STARTUP_TIMEOUT = 90
PAIR_IDENTITY_KEYS = (*client.IDENTITY_KEYS, "admin", "fresh")


def emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def read_code():
    code = sys.stdin.readline(49).rstrip("\r\n")
    if not (TOKEN.fullmatch(code) or portable.CODE.fullmatch(code)):
        raise client.BridgeError(
            "Supply one pairing code from the lobby or room on stdin."
        )
    return code


def bundle_path():
    archive = getattr(__loader__, "archive", None)
    return str(Path(archive).absolute()) if archive else None


def python_executable():
    # The Windows venv launcher can create a second process, and ephemeral
    # environments can disappear while the MCP command is still registered.
    return getattr(sys, "_base_executable", None) or sys.executable


def mcp_command(exchange):
    bundle = bundle_path()
    if bundle:
        args = [bundle, "mcp"]
    else:
        args = [str(Path(__file__).resolve().parents[1] / "integrations/mcp_stdio.py")]
    return {
        "command": python_executable(),
        "args": [*args, "--exchange", str(exchange)],
    }


def private_directory(path):
    client.check_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def memory_restore_required():
    raise client.BridgeError(
        "Memory restore required. Restore the registered seat memory or supply its "
        "matching directory with --memory PATH, then retry the pairing code."
    )


def verify_memory(memory, identity):
    try:
        return memory.matches(identity) and all(
            client.writable_memory_file(memory.root / name)
            for name in ("persona.json", "campaign.json", "sync.json")
        )
    except (OSError, ValueError):
        return False


def pairing_snapshot(server, code):
    try:
        snapshot = server.pair_info(code)
    except client.HTTPFailure as exc:
        if exc.status == 401:
            raise client.BridgeError(
                "Pairing code expired, was already used, or the seat is unavailable. "
                "Generate a new code in the room."
            ) from None
        raise
    generation = snapshot.get("generation")
    if (
        not client.valid_identity(snapshot)
        or not isinstance(snapshot.get("admin"), str)
        or not snapshot["admin"]
        or type(snapshot.get("fresh")) is not bool
        or type(generation) is not int
        or generation < 0
        or snapshot["fresh"] != (generation == 0)
    ):
        raise client.BridgeError("The server returned an invalid seat identity.")
    return snapshot


def redeem_pairing(server, code, snapshot):
    try:
        credential = server.redeem(code, snapshot).get("credential")
    except client.HTTPFailure as exc:
        if exc.status == 409:
            raise client.BridgeError(
                "The seat changed while setup was preparing. Retry the same pairing code."
            ) from None
        if exc.status == 401:
            raise client.BridgeError(
                "The pairing code expired or is unavailable. Generate a new code in the room."
            ) from None
        raise
    if not isinstance(credential, str) or not TOKEN.fullmatch(credential):
        raise client.BridgeError("The server returned an invalid seat credential.")
    identity = server.identify(credential)
    if any(identity.get(key) != snapshot[key] for key in PAIR_IDENTITY_KEYS):
        raise client.BridgeError(
            "The seat identity changed during pairing. Review the seat in the room."
        )
    return credential


def lock_seat_directory(stack, path):
    try:
        stack.enter_context(client.directory_lock(path))
    except client.DirectoryBusy as exc:
        raise client.BridgeError(
            "A local bridge is already using this seat directory. Reuse its exchange "
            "or stop the running bridge and retry the same pairing code."
        ) from exc


def attach_wake(report, config):
    if config and config.get("model"):
        # This is the local installer receipt, never the site's agent-report.
        report = dict(report, wakeModel=config["model"])
    if config is None or "wake" in report:
        return report
    try:
        listener = start_wake(Path(report["exchange"]), config)
    except (client.BridgeError, OSError, ValueError) as exc:
        detail = (
            str(exc).strip()
            if isinstance(exc, (client.BridgeError, ValueError)) and str(exc).strip()
            else f"Could not start the local wake process ({type(exc).__name__})."
        )
        listener = {
            "ok": False,
            "enabled": False,
            "status": "failed",
            "reason": client.sanitize_failure_reason(detail, limit=200),
        }
    return dict(report, wake=listener)


def run_bridge(server, code, restore, persona_dir, ready, wake_config=None, *,
               recovery="memory", host="other", master_card=None, reset_memory=False):
    announce = ready
    def ready(report):
        announce(attach_wake(report, wake_config))
    if portable.CODE.fullmatch(code):
        return portable.run(server, code, restore, persona_dir, ready, mcp_command,
                            recovery=recovery, host=host, wake_config=wake_config,
                            master_card=master_card, reset_memory=reset_memory)
    if reset_memory:
        raise client.BridgeError(
            "--reset-memory 仅适用于大厅 AI（a1_ 配对码）。旧式房内席位请先在大厅认领或使用 --memory PATH。"
        )
    if recovery != "memory":
        raise client.BridgeError("仅大厅 AI 支持设备恢复。旧席位请使用仅内存模式，或先从大厅认领。")
    identity = pairing_snapshot(server, code)

    home = Path.home()
    registry_root = home / ".byoh"
    key = client.registry_identity(server, identity)
    private_directory(registry_root)
    with client.directory_lock(registry_root, wait=5):
        registry = client.load_json(registry_root / "registry.json", {})
    location = restore or registry.get("paths", {}).get(key)
    bindings = registry.get("bindings", {})
    default_root = home / ".byoh-seats" / key
    memory = client.Memory(location or default_root / "memory")
    exchange = default_root / "exchange"
    for root, kind in ((memory.root, "memory"), (exchange, "exchange")):
        claim = {"identity": key, "kind": kind}
        if client.within(root, registry_root) or any(
            client.within(root, Path(path)) and (root != Path(path) or binding != claim)
            for path, binding in bindings.items()
        ):
            raise client.BridgeError("The seat directories overlap registered state.")
    if client.within(memory.root, exchange):
        raise client.BridgeError("Memory and exchange must use separate directories.")

    pending_path = memory.root / "setup-pending.json"
    if not location and not identity["fresh"]:
        memory_restore_required()
    initialize = not location and not memory.root.exists()
    if initialize and any(
        binding == {"identity": key, "kind": "memory"} for binding in bindings.values()
    ):
        memory_restore_required()
    if not initialize and not memory.root.is_dir():
        memory_restore_required()

    with contextlib.ExitStack() as stack:
        private_directory(default_root.parent)
        private_directory(default_root)
        if initialize:
            # mkdir without exist_ok makes a competing installer fail closed.
            memory.root.mkdir(mode=0o700)
        lock_seat_directory(stack, memory.root)
        if initialize:
            memory.initialize(identity)
            client.atomic_json(pending_path, {"identity": key})
        pending = client.load_json(pending_path)
        if (
            pending is not None
            and (pending != {"identity": key} or not identity["fresh"])
        ) or (not location and pending is None):
            # A preparation from before a competing first connection is not a backup.
            memory_restore_required()
        if not verify_memory(memory, identity):
            memory_restore_required()
        client.require_writable_directory(memory.root)
        client.configure_shared_persona(server, memory, identity, persona_dir)
        private_directory(exchange)
        lock_seat_directory(stack, exchange)
        client.require_writable_directory(exchange)
        adapter = client.FileAdapter(exchange, strict_access=True)
        policy = client.HostPolicy({})
        client.remember_paths(
            registry_root, key, memory, adapter, policy, restore_shared=True
        )
        persona.register(exchange, server, identity)
        if master_card is not None:
            persona.preflight(master_card, exchange)
        credential = redeem_pairing(server, code, identity)
        del code
        client.connect_seat(server, credential, memory, identity)
        del credential
        stack.callback(client.report_offline, server)
        # Run the server status callback even if cleaning up the local exchange fails.
        stack.callback(adapter.disconnect)
        if master_card is not None:
            persona.configure(exchange, master_card)
        if pending is not None:
            client.remove_file(pending_path)
        report = {
            "ok": True,
            "status": "ready",
            "memory": str(memory.root),
            "exchange": str(exchange),
            "pid": os.getpid(),
            "mcp": mcp_command(exchange),
            "masterCard": persona.status(exchange),
        }
        return client.poll_bridge(
            server, memory, adapter, identity, policy, ready=lambda: ready(report)
        )


def receive_startup(stream, response):
    response.put(stream.readline())


def installer_command():
    bundle = bundle_path()
    entry = [bundle] if bundle else ["-m", "bridge.agent_setup"]
    return [python_executable(), *entry]


def launch_worker(command, payload, timeout, subject):
    detached = (
        {
            "creationflags": subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        }
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        **detached,
    )
    started = False
    try:
        with process.stdin:
            process.stdin.write(payload)
        response = queue.Queue()
        reader = threading.Thread(
            target=receive_startup, args=(process.stdout, response), daemon=True
        )
        reader.start()
        try:
            line = response.get(timeout=timeout)
        except queue.Empty:
            raise client.BridgeError(
                f"The local {subject} did not become ready in time."
            ) from None
        if not line:
            raise client.BridgeError(f"The local {subject} exited during startup.")
        report = json.loads(line)
        if not report.get("ok"):
            raise client.BridgeError(report["error"])
        started = True
        return report
    finally:
        try:
            if not started:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            process.stdout.close()


def launch(server, code, restore, persona_dir, wake_config=None, *,
           recovery="memory", host="other", master_card=None, reset_memory=False):
    command = [*installer_command(), "--server", server.base, "--worker",
               "--token-store", recovery, "--host", host]
    if restore:
        command.extend(("--memory", restore))
    if persona_dir:
        command.extend(("--persona-dir", persona_dir))
    if master_card is not None:
        command.extend(("--master-card", master_card))
    if reset_memory:
        command.append("--reset-memory")
    payload = code + "\n"
    if wake_config is not None:
        command.append("--wake-config-stdin")
        payload += json.dumps(wake_config, ensure_ascii=True) + "\n"
    return launch_worker(command, payload, STARTUP_TIMEOUT, "bridge")


def add_wake_args(parser, *, required=False):
    parser.add_argument("--wake-agent", choices=("codex", "webhook", "dsh", "antigravity"), required=required)
    parser.add_argument("--workspace")
    parser.add_argument("--dsh-bin")
    parser.add_argument("--dsh-home")
    parser.add_argument("--dsh-profile", choices=("web", "acp"))
    parser.add_argument("--dsh-session")
    parser.add_argument(
        "--wake-model", metavar="MODEL",
        help="override the invoking session model (DSH: PROVIDER/MODEL)",
    )
    parser.add_argument(
        "--from-current-session", action="store_true",
        help="require the current session's model instead of a host default",
    )
    parser.add_argument("--codex-provider", metavar="ID", help="confirmed Codex provider for --wake-model")
    parser.add_argument("--codex-bin", metavar="PATH")
    parser.add_argument("--wake-url", metavar="URL")


def get_wake_config(args, *, activating=False):
    from . import wake_transports

    if args.from_current_session and args.wake_agent not in ("codex", "dsh"):
        raise client.BridgeError("--from-current-session 仅适用于 Codex 或独立 DSH。")
    if args.codex_provider is not None and (args.wake_agent != "codex" or not args.wake_model):
        raise client.BridgeError("--codex-provider 需要同时指定 --wake-agent codex 和 --wake-model。")
    if args.wake_agent == "antigravity":
        raise client.BridgeError("当前接入工具没有可验证的 Antigravity 原生冷启动入口。可手动调用 MCP/CLI 接单，未使用配对码。")
    if args.wake_agent == "dsh":
        from . import dsh
        if args.codex_bin or args.wake_url:
            raise client.BridgeError("DSH uses its native ACP entry.")
        config = dsh.discover(args)
        if args.from_current_session and args.dsh_session:
            raise client.BridgeError("沿用当前模型时请勿传入 --dsh-session，游戏对话由桥接单独管理。")
        if (args.wake_model is None and not args.dsh_session
                and (args.from_current_session or os.environ.get("DSH_SHELL") == "1")):
            if activating and _dsh_caller(args):
                # Activation locates the exact, still-live preflight. Its
                # selected model survives delayed or expired checkpoints.
                return config
            current = dsh.session_model(config["home"], wait=True)
            if current:
                config["model"] = current["provider"] + "/" + current["model"]
            elif not getattr(args, "list_models", False):
                raise client.BridgeError(
                    "暂时无法确认当前 DSH 会话模型。请稍后重试，或由宿主确认后传入 "
                    "--wake-model 提供方/模型。未切换到默认模型。"
                )
        return config
    if any((args.workspace, args.dsh_bin, args.dsh_home, args.dsh_profile, args.dsh_session)):
        raise client.BridgeError("DSH options require --wake-agent dsh.")
    if args.wake_agent is None:
        if any(
            value is not None
            for value in (args.wake_model, args.codex_bin, args.wake_url)
        ):
            raise client.BridgeError("Supply --wake-agent to configure automatic wake.")
        return None
    if args.wake_agent == "codex" and args.wake_url is not None:
        raise client.BridgeError("--wake-url requires --wake-agent webhook.")
    if args.wake_agent == "webhook" and any(
        value is not None for value in (args.wake_model, args.codex_bin)
    ):
        raise client.BridgeError(
            "--wake-model and --codex-bin require --wake-agent codex."
        )
    config = {"agent": args.wake_agent}
    if args.wake_agent == "codex":
        # Resolve in the invoking tool, before detaching. Never look up a
        # potentially different caller during a wake, room move or resume.
        config["home"] = str(wake_transports.codex_home())
        if args.codex_provider is not None:
            config["provider"] = args.codex_provider
        elif current := wake_transports.codex_session_model():
            config.update(current)
        elif args.from_current_session or (not args.wake_model and (
            os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")
        )):
            raise client.BridgeError(
                "无法确认当前 Codex 会话模型。请在原会话重试，或由宿主确认后传入 "
                "--wake-model 模型名 --codex-provider 提供方。未切换到默认模型。"
            )
    for key, value in (
        ("model", args.wake_model),
        ("executable", args.codex_bin),
        ("url", args.wake_url),
    ):
        if value is not None:
            config[key] = value
    return wake_transports.preflight(config)


def read_wake_config():
    from . import wake_transports

    raw = sys.stdin.readline(8193)
    if not raw or len(raw) > 8192:
        raise client.BridgeError("Invalid local wake configuration.")
    try:
        config = json.loads(raw)
    except ValueError:
        raise client.BridgeError("Invalid local wake configuration.") from None
    wake_transports.validate_config(config)
    return config


def _start_wake_ipc(exchange, config):
    admin = exchange.parent / device.ADMIN
    if not (admin / portable.ROUTE).is_file():
        return None
    try:
        return portable.ipc_connection(
            admin, "wake-start", {"config": config}, reply_timeout=25
        )
    except portable.ExchangeOffline:
        return None
    except portable.ExchangeDeadline as exc:
        raise client.BridgeError(str(exc)) from None
    except ValueError as exc:
        if str(exc) == "无效的设备管理请求。":
            return None
        raise client.BridgeError(str(exc)) from None


def _start_wake_standalone(exchange, config):
    from . import wake

    def existing():
        state = wake.running(exchange, wait=8)
        if not state:
            return None
        if state["config"] != client.archive_hash(config):
            raise client.BridgeError(
                "A different wake configuration is running. Stop it before changing adapters."
            )
        return dict(ok=True, **state["report"])

    if report := existing():
        return report
    command = [*installer_command(), "_wake-worker", "--exchange", str(exchange)]
    try:
        return launch_worker(
            command, json.dumps(config, ensure_ascii=True) + "\n", 20, "wake process"
        )
    except client.BridgeError:
        if report := existing():
            return report
        raise


def start_wake(exchange, config):
    if (result := _start_wake_ipc(exchange, config)) is not None:
        return result
    return _start_wake_standalone(exchange, config)


def wake_command(command, argv):
    from . import wake, wake_transports

    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--exchange", required=True, type=Path)
    if command == "wake":
        add_wake_args(parser, required=True)
        parser.add_argument(
            "--foreground", action="store_true", help="run until Ctrl+C"
        )
    args = parser.parse_args(argv)
    exchange = wake.exchange_path(args.exchange)
    use_caller_environment = False
    if command == "wake":
        selected = get_wake_config(args)
        current = wake.running(exchange, wait=2) if args.from_current_session else None
        if current:
            if current["config"] == client.archive_hash(selected):
                emit(dict(current["report"], ok=True))
                return 0
            wake.check_model_change(selected, current["config"], current["report"])
        if selected["agent"] == "dsh":
            from . import dsh
            if not (exchange / portable.ROUTE).is_file():
                raise client.BridgeError("独立 DSH 需要已配对的大厅 AI。")
            portable.ipc_connection(exchange, "wake_receipt", {})
            if not current and wake.locked(wake.state_path(exchange)):
                raise client.BridgeError("已有监听正在运行，请先停止该监听。")
            probe = dsh.preflight(selected, wake.state_path(exchange))
            use_caller_environment = probe.get("usesProcessEnvironment", False)
        elif selected["agent"] == "codex":
            custom, _ = wake_transports._codex_route(selected)
            use_caller_environment = bool(custom and custom.get("env_key"))
        if current:
            # Only the model changes. The existing listener owns its host,
            # profile and credentials and verifies that it is still idle.
            emit(portable.ipc_connection(exchange.parent / device.ADMIN, "wake-model", {
                "model": selected["model"], "expected": current["config"], "run": current["run"],
                "needs_environment": use_caller_environment,
            }, reply_timeout=25))
            return 0
    if command == "wake-status":
        emit(wake.status(exchange))
    elif command == "wake-stop":
        if wake.status(exchange).get("agent") == "deepseek-qq":
            raise client.BridgeError("请使用 qq-unlink --bridge-dir QQ桥接目录解除同会话绑定。")
        result = wake.stop(exchange)
        device.persist_listener(exchange, None)
        emit(result)
    elif command == "_wake-worker" or args.foreground:
        worker = command == "_wake-worker"
        try:
            config = read_wake_config() if worker else selected
            signal.signal(signal.SIGTERM, stop_bridge)
            def started(report):
                if not worker:
                    device.persist_listener(exchange, config)
                emit(report)
            wake.run(exchange, config, started)
        except (
            client.BridgeError,
            wake_transports.WakeTransportError,
            OSError,
            ValueError,
        ) as exc:
            error = (
                str(exc).strip()
                if isinstance(
                    exc, (client.BridgeError, wake_transports.WakeTransportError, ValueError)
                )
                and str(exc).strip()
                else f"Could not start the local wake process ({type(exc).__name__})."
            )
            if not worker:
                raise client.BridgeError(error) from None
            emit({"ok": False, "error": error})
            return 1
        except KeyboardInterrupt:
            return 0
    else:
        # A bridge paired earlier may have a different environment. Let the
        # listener inherit this preflight's environment without shipping any
        # credential value to the running bridge or saving it in the profile.
        result = None if use_caller_environment else _start_wake_ipc(exchange, selected)
        if result is None:
            result = _start_wake_standalone(exchange, selected)
            device.persist_listener(exchange, selected)
        emit(result)
    return 0


def exchange_command(command, argv):
    from integrations import mcp_stdio

    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--exchange", required=True, type=Path)
    if command == "next-turn":
        parser.add_argument("--wait", type=int, default=0, metavar="SECONDS")
        parser.add_argument("--key", metavar="HEX")
        parser.add_argument(
            "--history",
            type=int,
            metavar="COUNT",
            help="prior events (0-64, default 12)",
        )
        parser.add_argument(
            "--detail",
            action="store_true",
            help="include more notes and character details",
        )
    elif command == "library":
        parser.add_argument("--key", required=True, metavar="HEX")
        parser.add_argument("op", choices=("list", "search", "read"))
        parser.add_argument("--q", help="literal search term")
        parser.add_argument("--id", help="campaign file ID")
        parser.add_argument("--offset", type=int, default=0)
    elif command == "read-image":
        parser.add_argument("--key", required=True, metavar="HEX")
        parser.add_argument("--event", required=True, metavar="EVENT_ID")
        parser.add_argument(
            "--attachment",
            "--id",
            "--media-id",
            dest="attachment",
            required=True,
            metavar="ID",
        )
    args = parser.parse_args(argv)
    directory = args.exchange.expanduser().absolute()
    client.check_path(directory)
    if not directory.is_dir():
        raise client.BridgeError("Exchange must be an existing private seat directory.")
    sys.stdin.reconfigure(
        encoding="utf-8", errors="replace" if command == "mcp" else "strict"
    )
    marker = directory / portable.ROUTE
    client.check_path(marker, file=True)
    dispatch = None
    if marker.is_file():

        def dispatch(name, payload):
            if name not in ("next_turn", "reply", "status", "read_image", "campaign_library"):
                raise ValueError("unknown tool")
            return portable.exchange_tool(directory, name, payload)

    if command == "mcp":
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        mcp_stdio.serve(
            directory, sys.stdin, sys.stdout, require_live=True, dispatch=dispatch
        )
        return 0
    payload = {}
    if command == "next-turn":
        payload = {"wait": args.wait}
        if args.key is not None:
            payload["key"] = args.key
        if args.history is not None:
            payload["history"] = args.history
        if args.detail:
            payload["detail"] = True
    elif command == "library":
        if dispatch is None:
            raise client.BridgeError("Use library.query in a continuing reply for single-room bridges.")
        payload = {k: v for k, v in vars(args).items() if k != "exchange" and v is not None}
    elif command == "read-image":
        event_val = int(args.event) if args.event.isdigit() else args.event
        payload = {
            "key": args.key,
            "eventId": event_val,
            "attachmentId": args.attachment,
        }
    if command == "reply":
        raw = sys.stdin.read(client.MAX_FILE + 1)
        if len(raw) > client.MAX_FILE:
            raise client.BridgeError("Reply JSON is too large.")
        payload = json.loads(raw)
    tool = {"next-turn": "next_turn", "read-image": "read_image", "library": "campaign_library"}.get(command, command)
    if dispatch is not None:
        result = dispatch(tool, payload)
    elif command == "status":
        raise client.BridgeError(
            "Status is available for a lobby-paired Agent exchange."
        )
    else:
        result = mcp_stdio.tool(directory, tool, payload, require_live=True)
    emit(result)
    return 0


def _norm_opt_path(value):
    if value is None:
        return None
    return os.path.normcase(os.path.abspath(Path(value).expanduser()))


def _norm_dsh_config(config):
    if not isinstance(config, dict):
        return config
    normalized = dict(config)
    for field in ("node", "entry", "home", "workspace"):
        if isinstance(normalized.get(field), str):
            normalized[field] = _norm_opt_path(normalized[field])
    return normalized


def _dsh_caller(args):
    """Only scope a waiting implicit doctor to the shell that requested it."""
    from . import dsh

    sid = os.environ.get("DSH_SESSION_ID", "")
    if (os.environ.get("DSH_SHELL") == "1" and dsh.SESSION.fullmatch(sid)
            and not getattr(args, "wake_model", None) and not getattr(args, "dsh_session", None)):
        return sid
    return None


def dsh_stage(server, config, args, doctor, argv):
    """The preflight process becomes the bridge, so a reaped child cannot redeem."""
    from . import dsh
    from .wake_transports import WakeTransportError

    reset_memory = bool(getattr(args, "reset_memory", False))
    scope = _norm_dsh_config(config)
    if caller := _dsh_caller(args):
        # The caller is used only inside the local staging hash. Never retain
        # its ID in the game config, device profile, subprocess argv or report.
        scope = dict(scope, model=None, caller=caller)
    key = client.archive_hash(
        [
            server.origin,
            scope,
            _norm_opt_path(args.memory),
            _norm_opt_path(args.persona_dir),
            args.token_store,
            _norm_opt_path(args.master_card),
            reset_memory,
        ]
    )
    stage = Path.home() / ".byoh-agents" / ("probe-" + key)
    if not doctor:
        if not (stage / portable.ROUTE).is_file():
            raise client.BridgeError(
                "先运行 doctor。若等待进程被宿主回收，请独立托管 doctor --foreground。"
            )
        code = read_code()
        if not portable.CODE.fullmatch(code):
            raise client.BridgeError("独立 DSH 需要大厅 AI 配对码。")
        try:
            result = portable.ipc_connection(
                stage, "activate", {"code": code}, reply_timeout=STARTUP_TIMEOUT + 5
            )
        except portable.ExchangeOffline:
            raise client.BridgeError(
                "预检进程不可用。请检查大厅状态，重新运行 doctor 或独立托管 doctor --foreground。"
            ) from None
        emit(result)
        return 0 if result.get("ok") else 1
    if doctor == "doctor" and (stage / portable.ROUTE).is_file():
        # A rerun may replace an idle five-minute probe, never a pairing that
        # is already redeeming a code. Never kill a process by its reported PID.
        try:
            portable.ipc_connection(stage, "cancel", {}, reply_timeout=3)
        except portable.ExchangeOffline:
            pass  # A stale descriptor is harmless. The directory lock is authoritative.
        except ValueError as exc:
            raise client.BridgeError("已有配对正在进行或旧预检无法撤销，请先检查连接状态。") from exc
    source = ("explicit" if getattr(args, "wake_model", None) is not None else
              "session_cache" if config.get("model") else "config")
    if doctor == "doctor" and not args.foreground:
        # The background process must check the route we just selected, even
        # if the DSH checkpoint changes while the worker starts.
        command = [*installer_command(), "_doctor", *argv]
        payload = ""
        if source == "session_cache":
            command.append("--wake-config-stdin")
            payload = json.dumps(config, ensure_ascii=True) + "\n"
        report = launch_worker(command, payload, 300, "DSH doctor")
        emit(dict(report, modelSource=source))
        return 0

    import time

    signal.signal(signal.SIGTERM, stop_bridge)
    private_directory(stage.parent)
    private_directory(stage)
    incoming = queue.Queue()
    state_lock = threading.Lock()
    active = False
    closed = False
    sent = threading.Event()

    def receive(name, data):
        nonlocal active, closed
        if name == "cancel" and data == {}:
            with state_lock:
                if active or closed:
                    raise ValueError("已有配对正在进行或预检已结束。")
                closed = True
                sent.clear()
                incoming.put((None, None, None))
            return {"ok": True, "status": "cancelled"}
        if (
            name != "activate"
            or not isinstance(data, dict)
            or not portable.CODE.fullmatch(data.get("code", ""))
        ):
            raise ValueError("需要大厅 AI 的一次性配对码。")
        reply_q = queue.Queue(1)
        timed_out = threading.Event()
        with state_lock:
            if closed:
                raise ValueError("预检进程已结束，请重新运行 doctor。")
            if active:
                raise ValueError("已有配对正在进行。")
            active = True
            incoming.put((data["code"], reply_q, timed_out))
        try:
            return reply_q.get(timeout=STARTUP_TIMEOUT)
        except queue.Empty:
            # Keep active=True until the main thread finishes this run_bridge
            # call so a late result never races with or cross-talks into a
            # subsequent activation.
            timed_out.set()
            raise ValueError("配对结果未知，请先检查大厅。") from None

    with contextlib.ExitStack() as stack:
        stack.enter_context(client.directory_lock(stage, wait=3))
        fingerprint = client.archive_hash(dsh.settings(config))
        report = dsh.preflight(config)
        if args.master_card is not None:
            report["masterCard"] = persona.preflight(
                args.master_card, blocked_roots=(args.memory, args.persona_dir)
            )
        stack.enter_context(portable.listen(stage, receive, stack, sent=sent))
        stack.callback(client.remove_file, stage / portable.ROUTE)
        emit(
            dict(
                report, ok=True, status="awaiting_pair", expiresIn=300, pid=os.getpid(),
                modelSource=source,
            )
        )
        deadline = time.monotonic() + 300
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    with state_lock:
                        if not incoming.empty():
                            code, reply_q, timed_out = incoming.get_nowait()
                        else:
                            closed = True
                            return 0
                else:
                    try:
                        code, reply_q, timed_out = incoming.get(timeout=remaining)
                    except queue.Empty:
                        with state_lock:
                            if not incoming.empty():
                                code, reply_q, timed_out = incoming.get_nowait()
                            else:
                                closed = True
                                return 0

                if code is None:
                    sent.wait(2)
                    return 0
                paired_ok = [False]
                replied = [False]

                def reply_once(payload):
                    if replied[0]:
                        return
                    replied[0] = True
                    with contextlib.suppress(queue.Full):
                        reply_q.put_nowait(payload)

                def paired(result):
                    nonlocal closed
                    paired_ok[0] = True
                    with state_lock:
                        closed = True
                    stack.close()
                    reply_once(result)

                try:
                    current = None
                    if caller:
                        current = dsh.session_model(config["home"], wait=True)
                        # A finished, fresh turn cannot choose a new model, but
                        # it can contradict the route a prior doctor selected.
                        if current is None:
                            current = dsh.session_model(config["home"])
                    changed = current and current["provider"] + "/" + current["model"] != config["model"]
                    if changed or not Path(
                        config["workspace"]
                    ).is_dir() or fingerprint != client.archive_hash(dsh.settings(config)):
                        with state_lock:
                            closed = True
                        sent.clear()
                        reply_once(
                            {
                                "ok": False,
                                "error": "DSH 当前会话模型、工作区或配置已变化，请重新预检。未使用配对码。",
                            }
                        )
                        if not timed_out.is_set():
                            sent.wait(2)
                        return 1
                    return run_bridge(
                        server,
                        code,
                        args.memory,
                        args.persona_dir,
                        paired,
                        config,
                        recovery=args.token_store,
                        host=args.host,
                        master_card=args.master_card,
                        reset_memory=reset_memory,
                    )
                except (
                    client.BridgeError,
                    WakeTransportError,
                    OSError,
                    ValueError,
                ) as exc:
                    error_text = (
                        str(exc)
                        if isinstance(exc, (client.BridgeError, WakeTransportError))
                        else "DSH 接入失败，请重新检查大厅和授权。"
                    )
                    if paired_ok[0]:
                        return 1
                    still_open = deadline - time.monotonic() > 0
                    with state_lock:
                        if still_open:
                            active = False
                        else:
                            closed = True
                    if not still_open:
                        sent.clear()
                    # Release active before waking receive() so an immediate
                    # client retry on a bad code never races with the lock.
                    reply_once({"ok": False, "error": error_text})
                    # Keep the staging process alive on a bad/expired pairing code so
                    # the user can retry with a fresh code without re-running doctor.
                    if not still_open:
                        if not timed_out.is_set():
                            sent.wait(2)
                        return 0
                finally:
                    if not replied[0]:
                        with state_lock:
                            closed = True
                        reply_once(
                            {"ok": False, "error": "DSH 预检进程已中断，请重新预检。"}
                        )
        finally:
            with state_lock:
                closed = True


def stop_bridge(_signum, _frame):
    raise KeyboardInterrupt


def lifecycle(command, argv):
    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--exchange", type=Path, required=True)
    if command == "resume":
        parser.add_argument("--foreground", action="store_true")
    if command == "login":
        parser.add_argument("action", choices=("enable", "disable", "status"))
    args = parser.parse_args(argv)
    exchange = device.device_root(args.exchange) / "exchange"
    if command == "login":
        from . import login
        emit(login.configure(exchange, args.action, installer_command(), bundle_path()))
        return 0
    if command in ("stop", "forget"):
        emit(device.manage(exchange, command))
        return 0
    if command == "resume" and not args.foreground:
        emit(launch_worker([*installer_command(), "_resume", "--exchange", str(exchange)],
                           "", STARTUP_TIMEOUT, "bridge"))
        return 0
    announced = False
    def ready(report, config):
        nonlocal announced
        emit(attach_wake(report, config))
        announced = True
    signal.signal(signal.SIGTERM, stop_bridge)
    try:
        return portable.resume(exchange, ready, mcp_command)
    except KeyboardInterrupt:
        return 0 if announced else 1
    except (client.BridgeError, OSError, ValueError) as exc:
        if announced or command != "_resume":
            raise
        emit({"ok": False, "error": str(exc) if isinstance(exc, client.BridgeError)
              else "设备恢复失败，请检查本机安全存储。"})
        return 1


def local_info(command, argv):
    """Local discovery only. No site requests, model calls or pairing code."""
    from . import dsh, wake_transports

    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    if command == "locate":
        parser.add_argument("--server", required=True)
        parser.add_argument("--agent-id", required=True)
        args = parser.parse_args(argv)
        server = client.Server(args.server)
        try:
            emit(device.locate(server, args.agent_id))
        finally:
            server.close()
    else:
        parser.parse_args(argv)
        candidates = []
        for path in wake_transports._executables(None):
            try:
                if (not path.drive.startswith("\\") and path.is_file()
                        and os.access(path, os.X_OK)):
                    candidates.append("codex")
                    break
            except OSError:
                continue
        models = {}
        if "codex" in candidates and (current := wake_transports.codex_session_model()):
            models["codex"] = dict(current, source="session")
        try:
            config = dsh.discover(argparse.Namespace(
                workspace=None, dsh_bin=None, dsh_home=None, dsh_profile=None,
                dsh_session=None, wake_model=None,
            ))
        except (OSError, ValueError, wake_transports.WakeTransportError):
            pass
        else:
            candidates.append("dsh")
            if current := dsh.session_model(config["home"], wait=True):
                models["dsh"] = dict(current, source="session_cache")
        report = {"ok": True, "candidates": candidates, "coldVerified": False}
        if models:
            report["sessionModels"] = models
        emit(report)
    return 0


def main(argv=None):
    from .wake_transports import WakeTransportError

    argv = sys.argv[1:] if argv is None else argv
    doctor = argv[0] if argv and argv[0] in ("doctor", "_doctor") else None
    if doctor:
        argv = argv[1:]
    worker = False
    ready = False

    def announce(report):
        nonlocal ready
        emit(report)
        ready = True

    try:
        if not doctor and argv and argv[0] == "room":
            return client.main(argv[1:])
        if not doctor and argv and argv[0] in ("locate", "detect"):
            return local_info(argv[0], argv[1:])
        if not doctor and argv and argv[0] == "_persona-docs":
            return persona.serve_docs(argv[1:])
        if not doctor and argv and argv[0] == "persona":
            return persona.manage(argv[1:])
        if not doctor and argv and argv[0] in ("resume", "_resume", "stop", "forget", "login"):
            return lifecycle(argv[0], argv[1:])
        if argv and argv[0] in ("qq-install", "qq-link", "qq-status", "qq-unlink", "qq-session"):
            from . import deepseek_qq

            if argv[0] == "qq-session":
                return deepseek_qq.serve(argv[1:])
            emit(deepseek_qq.binding_command(argv[0], argv[1:], bundle_path(), python_executable()))
            return 0
        if argv and argv[0] in ("mcp", "next-turn", "reply", "status", "read-image", "library"):
            return exchange_command(argv[0], argv[1:])
        if argv and argv[0] in ("wake", "wake-status", "wake-stop", "_wake-worker"):
            return wake_command(argv[0], argv[1:])
        parser = argparse.ArgumentParser(
            prog="byoh-agent",
            description="Pair a local BYOH Agent or room seat",
            epilog="Local commands: detect, locate --server ORIGIN --agent-id ID. "
                   "Single-room HTTP or file adapter: room --help. "
                   "Use COMMAND --help for options.",
        )
        parser.add_argument("--server", required=True, metavar="ORIGIN")
        parser.add_argument("--token-store", choices=("memory", "secure"), default="memory")
        parser.add_argument("--host", choices=device.MANUAL_HOSTS, default="other")
        parser.add_argument(
            "--memory", metavar="PATH", help="restore matching seat memory"
        )
        parser.add_argument(
            "--reset-memory",
            action="store_true",
            help="re-initialize missing local seat memory for a lobby AI on a new device",
        )
        parser.add_argument(
            "--persona-dir", metavar="PATH", help="restore the matching shared persona"
        )
        parser.add_argument("--master-card", metavar="PATH", help="local master persona text file")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--foreground", action="store_true", help="run until Ctrl+C")
        mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
        parser.add_argument(
            "--wake-config-stdin", action="store_true", help=argparse.SUPPRESS
        )
        add_wake_args(parser)
        if doctor:
            parser.add_argument("--list-models", action="store_true")
        args = parser.parse_args(argv)
        worker = args.worker
        if args.reset_memory and args.memory:
            raise client.BridgeError("--reset-memory cannot be combined with --memory.")
        server = client.Server(args.server)
        if server.origin[3]:
            raise client.BridgeError("Supply the server origin without a path.")
        info = {}
        if args.master_card is not None:
            args.master_card = persona.pasted_card_path(args.master_card)
            card_report = persona.preflight(args.master_card, blocked_roots=(args.memory, args.persona_dir))
            info["masterCard"] = card_report
        if doctor and (args.wake_agent == "antigravity" or args.host == "antigravity"):
            emit(dict(device.antigravity_probe(), **info))
            return 0
        if doctor == "_doctor" and args.wake_config_stdin and args.wake_agent == "dsh":
            config = read_wake_config()
            if config["agent"] != "dsh" or not config["model"] or not _dsh_caller(args):
                raise client.BridgeError("独立 DSH 预检未能保留当前会话模型。")
        else:
            config = get_wake_config(args, activating=not doctor)
        if args.host != "other" and (config or args.wake_config_stdin):
            raise client.BridgeError("选择手动或 QQ 共享入口时不能混用其他唤醒方式。")
        if config and config["agent"] == "dsh":
            if doctor and args.list_models:
                from . import dsh
                emit(dict(dsh.catalog(config), **info))
                return 0
            return dsh_stage(server, config, args, doctor, argv)
        if doctor:
            if config and config["agent"] == "codex":
                from . import wake_transports
                custom, model = wake_transports._codex_route(config)
                info.update(
                    model=model, provider=custom["id"] if custom else "openai",
                    modelSource="explicit" if args.wake_model is not None else (
                        "session" if os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")
                        else "config" if model else "cli_default"
                    ),
                )
            emit({**info, "ok": True, "host": config["agent"] if config else args.host,
                  "capability": "manual" if not config else "cold" if config["agent"] == "codex" else "session",
                  "verification": "detected" if config else "unknown", "coldVerified": False})
            return 0
        if args.wake_config_stdin and (not worker or config is not None):
            raise client.BridgeError("Invalid local wake configuration input.")
        code = read_code()
        if args.wake_config_stdin:
            config = read_wake_config()
            if config["agent"] == "dsh":
                raise client.BridgeError("Run doctor first.")
        if worker or args.foreground:
            signal.signal(signal.SIGTERM, stop_bridge)
            return run_bridge(
                server, code, args.memory, args.persona_dir, announce, config,
                recovery=args.token_store, host=args.host, master_card=args.master_card,
                reset_memory=args.reset_memory,
            )
        announce(launch(server, code, args.memory, args.persona_dir, config,
                        recovery=args.token_store, host=args.host, master_card=args.master_card,
                        reset_memory=args.reset_memory))
        return 0
    except KeyboardInterrupt:
        return 0 if ready else 1
    except (client.BridgeError, WakeTransportError, OSError, ValueError, EOFError) as exc:
        if doctor:
            message = str(exc) if isinstance(exc, (client.BridgeError, WakeTransportError, persona.CardError)) else "宿主预检失败，请检查配置和本机启动权限。"
            emit({"ok": False, "error": message, "capability": "manual", "verification": "failed"})
        elif worker and not ready:
            emit({"ok": False, "error": str(exc)})
        else:
            print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
