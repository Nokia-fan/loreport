"""Local lifecycle of a lobby device. Never put device credentials into MCP."""

from __future__ import annotations

import contextlib
import hmac
import os
from pathlib import Path
import re
import shutil
import threading
import time

from . import client, vault, wake_transports

PROFILE = "device.json"
ADMIN = "device-control"
REPORT_INTERVAL = 19
MANUAL_HOSTS = ("other", "antigravity", "qq")
ACTIVE_STATES = {"waiting", "dispatching", "queued", "retrying", "failed", "stopped"}


def antigravity_probe():
    """Discovery only. A file name proves neither provenance nor cold-wake support."""
    candidates = [Path.home() / ".local" / "bin" / "agy"]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin" / "agy.exe")
    found = bool(shutil.which("agy")) or any(
        path.is_file() and os.access(path, os.X_OK) for path in candidates
    )
    return {
        "ok": True,
        "host": "antigravity",
        "capability": "manual",
        "verification": "unknown",
        "coldVerified": False,
        "nativeEntry": "unverified" if found else "not_found",
        "reason": (
            "发现 agy 候选，尚未验证官方来源及独立唤醒能力。"
            if found
            else "未找到可用的官方 agy 入口。"
        )
        + "本版本不支持自动冷启动。使用 --host antigravity 配对，在打开的官方会话用 MCP 或 "
        "next-turn / reply 持续等候。宿主无法持续等待时只能手动接单。",
    }


def root_for_agent(server, agent_id):
    return Path.home() / ".byoh-agents" / client.archive_hash([server.origin, agent_id])


def locate(server, agent_id):
    """Resolve just this site/identity locally, without opening the credential store."""
    if server.origin[3] or not re.fullmatch(r"[0-9a-f]{24}", agent_id):
        raise client.BridgeError("请使用站点根地址和接入文字中的完整 AI ID。")
    root = root_for_agent(server, agent_id)
    exchange = root / "exchange"
    client.check_path(exchange)
    if not root.is_dir():
        return {"ok": True, "found": False, "action": "pair"}
    try:
        if not exchange.is_dir():
            # During first launch the device lock can precede the exchange.
            with client.directory_lock(root):
                return {"ok": True, "found": False, "action": "pair"}
        state = manage(exchange, "inspect")
    except (client.DirectoryBusy, ValueError):
        # The worker owns its identity before the control listener is ready.
        # Don't recommend launching a second process on an uncertain result.
        return {
            "ok": False, "action": "wait",
            "error": "本机桥接正在切换状态或无法响应，请稍后重新定位。不要重复启动。",
        }
    if state["running"]:
        action = "reuse"
    else:
        profile = root / PROFILE
        client.check_path(profile, file=True)
        # Only resume authenticates the profile. Its existence is a hint, not
        # proof that this user can recover the device or that it is online.
        action = "resume" if profile.is_file() else "pair"
    return {
        "ok": True, "found": True, "agentId": agent_id, "exchange": str(exchange),
        "running": state["running"], "action": action,
    }


def device_root(exchange):
    """Only manage a canonical portable exchange owned by this local profile."""
    path = Path(os.path.abspath(Path(exchange).expanduser()))
    client.check_path(path)
    root = path.parent
    if (
        not path.is_dir()
        or path.name != "exchange"
        or root.parent != Path.home() / ".byoh-agents"
        or not re.fullmatch(r"[0-9a-f]{64}", root.name)
    ):
        raise client.BridgeError("需要当前用户的大厅 AI exchange 目录。")
    return root


def validate_wake(config):
    if config is None:
        return
    try:
        wake_transports.validate_config(config)
        allowed = {
            "codex": {"agent", "executable", "model", "provider", "home"},
            "webhook": {"agent", "url"},
        }
        if config["agent"] in allowed and set(config) - allowed[config["agent"]]:
            raise ValueError()
    except (ValueError, TypeError, KeyError, wake_transports.WakeTransportError):
        raise client.BridgeError("本机唤醒配置无效，请重新配置。") from None


def _signature(token, metadata):
    # Authenticate every routing field before resolving any server or launching
    # a stored host. This prevents a modified origin from receiving the bearer.
    digest = client.archive_hash(["byoh-device-v1", metadata])
    return hmac.digest(token.encode("ascii"), digest.encode("ascii"), "sha256").hex()


def save_profile(worker):
    metadata = {
        "version": 1,
        "origin": worker.server.base,
        "identity": worker.identity,
        "host": worker.host,
        "wake": worker.wake_config,
        "memory": str(worker.restore.root) if worker.restore else None,
        "personaDir": str(Path(worker.persona_dir).expanduser().absolute())
        if worker.persona_dir
        else None,
    }
    client.atomic_json(
        worker.root / PROFILE,
        {"metadata": metadata, "signature": _signature(worker.token, metadata)},
    )


def read_profile(root):
    """Call under the identity lock. No network access until verification."""
    record = client.load_json(root / PROFILE, limit=64 * 1024)
    if record is None:
        raise client.BridgeError(
            "没有可恢复的设备凭据。仅内存模式或已清理凭据的设备需从大厅重新配对。"
        )
    token = vault.Store(root).load()
    if not token:
        raise client.BridgeError("系统未提供设备凭据，请检查凭据存储或重新配对。")
    try:
        metadata = record["metadata"]
        if not hmac.compare_digest(record["signature"], _signature(token, metadata)):
            raise ValueError()
        server = client.Server(metadata["origin"])
        identity = metadata["identity"]
        if (
            metadata["version"] != 1
            or server.origin[3]
            or metadata["host"] not in MANUAL_HOSTS
            or client.archive_hash([server.origin, identity["agentId"]]) != root.name
        ):
            raise ValueError()
        validate_wake(metadata["wake"])
        return server, token, metadata
    except (KeyError, ValueError, TypeError, AttributeError):
        raise client.BridgeError("恢复记录校验失败，已阻止连接。请重新配对。") from None


def forget(root):
    """Forget only this device's OS credential and authenticated route."""
    if (root / PROFILE).exists() or (root / "credential").exists():
        vault.Store(root).delete()
        client.remove_file(root / PROFILE)
    else:
        with contextlib.suppress(client.BridgeError):
            vault.Store(root).delete()


def remember(worker):
    store = vault.Store(worker.root)
    try:
        save_profile(worker)
        store.save(worker.token)
        if store.load() != worker.token:
            raise client.BridgeError("设备凭据写入校验失败。")
    except (client.BridgeError, OSError):
        # The server already consumed the code. Keep this live bridge usable,
        # report the failure explicitly, and never write an unprotected copy.
        with contextlib.suppress(client.BridgeError, OSError):
            forget(worker.root)
        worker.recovery = "memory"
        worker.storage_warning = (
            "安全存储失败，本次仅在内存中运行。请勿在关闭前假定可以恢复。"
        )


def _wake_summary(config, host, probed, wake_host, exchange, *, stopped=False):
    from . import wake

    selected = config["agent"] if config else host
    if stopped:
        raw = {}
    else:
        inproc = wake_host.status() if wake_host is not None else None
        raw = inproc if inproc is not None else wake.status(exchange)
    running = raw.get("enabled") is True
    agent = raw.get("agent") if running else selected
    if agent == "deepseek-qq":
        agent = "qq"
    if agent not in (*MANUAL_HOSTS, "dsh", "codex", "webhook"):
        agent = "other"
    state = (
        raw.get("status")
        if running
        else ("stopped" if config or stopped else "disabled")
    )
    if state in ("delivered", "published", "draft_pending"):
        state = "waiting"
    if state not in ACTIVE_STATES and state != "disabled":
        state = "unknown"
    capability, verification = "manual", "unknown"
    if agent in ("dsh", "codex") and running:
        capability = "cold"
        verification = "probed" if probed and agent == "dsh" else "detected"
    elif agent in ("qq", "webhook") and running:
        capability, verification = "session", "detected"
    elif config:
        capability = "unavailable"
    summary = dict(
        host=agent, capability=capability, verification=verification, state=state
    )
    if state in ("failed", "retrying"):
        reason = client.sanitize_failure_reason(raw.get("reason"), limit=160)
        if reason:
            summary["reason"] = reason
    return summary


def wake_summary(worker, stopped=False):
    with worker.lock:
        config = worker.wake_config
        host = worker.host
        probed = worker.probed
        wake_host = getattr(worker, "wake_host", None)
        exchange = worker.root / "exchange"
    return _wake_summary(config, host, probed, wake_host, exchange, stopped=stopped)


def report(worker, *, stopped=False):
    """Send only bounded enums and the current assignment, never raw status."""
    with worker.lock:
        token = worker.token
        generation = worker.generation
        if not token or generation is None:
            return
        ready = worker.ready
        connection_error = worker.connection_error
        recovery = worker.recovery
        target = dict(worker.target) if worker.target else None
        config = dict(worker.wake_config) if worker.wake_config else None
        host = worker.host
        probed = worker.probed
        wake_host = getattr(worker, "wake_host", None)
        exchange = worker.root / "exchange"
        server = worker.server
    got_409 = False
    try:
        state = (
            "stopped"
            if stopped
            else "ready"
            if ready
            else "reconnecting"
            if connection_error
            else "waiting"
        )
        payload = {
            "generation": generation,
            "target": {k: target[k] for k in ("room", "seat", "accessRevision")}
            if target
            else None,
            "bridge": {"state": state, "recovery": recovery},
            "wake": _wake_summary(
                config, host, probed, wake_host, exchange, stopped=stopped
            ),
        }
        with worker._report_lock:
            now = time.monotonic()
            if not stopped and payload == worker.last_report and now < worker.next_report:
                return
            # Reporting is optional for old servers. A report failure cannot
            # invalidate a device: only agent-target authenticates its revocation.
            try:
                agent_report = getattr(server, "agent_report", None)
                if callable(agent_report):
                    agent_report(token, payload, timeout=3)
                else:
                    client.request_json(
                        server.base + "/api/bridge/agent-report",
                        payload,
                        token=token,
                        timeout=3,
                    )
            except client.HTTPFailure as exc:
                if exc.status == 400 and "reason" in payload.get("wake", {}):
                    compat_payload = dict(
                        payload,
                        wake={k: v for k, v in payload["wake"].items() if k != "reason"},
                    )
                    try:
                        if callable(agent_report):
                            agent_report(token, compat_payload, timeout=3)
                        else:
                            client.request_json(
                                server.base + "/api/bridge/agent-report",
                                compat_payload,
                                token=token,
                                timeout=3,
                            )
                    except client.HTTPFailure as retry_exc:
                        if retry_exc.status == 409:
                            worker.last_report = None
                            got_409 = True
                        else:
                            worker.last_report, worker.next_report = (
                                payload,
                                now + REPORT_INTERVAL,
                            )
                    else:
                        worker.last_report, worker.next_report = (
                            payload,
                            now + REPORT_INTERVAL,
                        )
                elif exc.status == 409:
                    worker.last_report = None
                    got_409 = True
                else:
                    worker.last_report, worker.next_report = payload, now + REPORT_INTERVAL
                # Never revoke or forget credentials on agent-report 401/409.
            else:
                worker.last_report, worker.next_report = payload, now + REPORT_INTERVAL
    except (client.BridgeError, ValueError, OSError, TypeError, KeyError):
        return
    if got_409 and not stopped:
        with worker.lock:
            worker.needs_refresh = True
        worker.nudge()


class Control:
    """A separate authenticated local socket, never exposed as an MCP tool."""

    def __init__(self, worker):
        self.worker = worker
        self.stop = threading.Event()
        self.sent = threading.Event()
        self._wake_op_lock = threading.Lock()

    def _ensure_active(self):
        if self.stop.is_set() or self.worker.stopping.is_set() or self.worker.revoked:
            raise ValueError("设备正在停止。")

    def __call__(self, name, data):
        worker = self.worker
        if not isinstance(data, dict):
            raise ValueError("设备正在停止。")
        if name == "stop" and not data:
            with worker.lock:
                self._ensure_active()
                self.sent.clear()
                self.stop.set()
                worker.stopping.set()
                recovery = worker.recovery
            worker.nudge()
            worker.notify_state()
            return {"ok": True, "pid": os.getpid(), "recovery": recovery}
        if name == "wake-start" and set(data) == {"config"}:
            config = data["config"]
            if config is None:
                raise client.BridgeError("本机唤醒配置无效，请重新配置。")
            validate_wake(config)
            with self._wake_op_lock:
                with worker.lock:
                    self._ensure_active()
                    wake_host = getattr(worker, "wake_host", None)
                if wake_host is None:
                    raise ValueError("无效的设备管理请求。")
                already_running = wake_host.status() is not None
                wake_report = wake_host.start(config)
                rollback = False
                stopping_race = False
                with worker.lock:
                    if (
                        self.stop.is_set()
                        or worker.stopping.is_set()
                        or worker.revoked
                    ):
                        stopping_race = True
                    else:
                        prior = worker.wake_config
                        prior_probed = worker.probed
                        worker.wake_config = dict(config)
                        try:
                            if worker.recovery == "secure":
                                save_profile(worker)
                        except (client.BridgeError, OSError):
                            worker.wake_config = prior
                            worker.probed = prior_probed
                            rollback = True
                        else:
                            worker.probed = bool(
                                worker.wake_config
                                and worker.wake_config["agent"] == "dsh"
                            )
                if stopping_race:
                    if not already_running:
                        with contextlib.suppress(client.BridgeError, OSError):
                            wake_host.stop()
                    raise ValueError("设备正在停止。")
                if rollback:
                    if not already_running:
                        with contextlib.suppress(client.BridgeError, OSError):
                            wake_host.stop()
                    raise ValueError("无法保存唤醒设置。")
                worker.schedule_report()
                return wake_report
        if name == "wake-model" and set(data) == {"model", "expected", "run", "needs_environment"}:
            if (type(data["needs_environment"]) is not bool
                    or not all(isinstance(data[k], str) and data[k] for k in ("model", "expected", "run"))):
                raise ValueError("模型选择无效。")
            with self._wake_op_lock:
                with worker.lock:
                    self._ensure_active()
                    wake_host = getattr(worker, "wake_host", None)
                if wake_host is None:
                    raise ValueError("当前监听不支持在线切换模型。")
                return wake_host.change_model(**data)
        if name == "wake-stop" and not data:
            from . import wake

            with self._wake_op_lock:
                with worker.lock:
                    self._ensure_active()
                    wake_host = getattr(worker, "wake_host", None)
                    exchange = worker.root / "exchange"
                if wake_host is not None:
                    wake_host.stop()
                with worker.lock:
                    self._ensure_active()
                    prior = worker.wake_config
                    prior_probed = worker.probed
                    worker.wake_config = None
                    worker.probed = False
                    try:
                        if worker.recovery == "secure":
                            save_profile(worker)
                    except (client.BridgeError, OSError):
                        worker.wake_config = prior
                        worker.probed = prior_probed
                        raise ValueError("无法保存唤醒设置。") from None
                worker.schedule_report()
                return wake.status(exchange)
        if name == "set-wake" and set(data) == {"config"}:
            with self._wake_op_lock, worker.lock:
                self._ensure_active()
                validate_wake(data["config"])
                prior = worker.wake_config
                worker.wake_config = data["config"]
                try:
                    if worker.recovery == "secure":
                        save_profile(worker)
                except (client.BridgeError, OSError):
                    worker.wake_config = prior
                    raise ValueError("无法保存唤醒设置。") from None
                worker.probed = bool(
                    worker.wake_config and worker.wake_config["agent"] == "dsh"
                )
                recovery = worker.recovery
            worker.schedule_report()
            return {"ok": True, "pid": os.getpid(), "recovery": recovery}
        with worker.lock:
            self._ensure_active()
            if name == "forget" and not data:
                forget(worker.root)
                worker.recovery = "memory"
                recovery = worker.recovery
            elif name == "inspect" and not data:
                recovery = worker.recovery
            else:
                raise ValueError("无效的设备管理请求。")
        if name == "forget":
            worker.schedule_report()
        return {"ok": True, "pid": os.getpid(), "recovery": recovery}


def manage(exchange, name):
    from . import portable

    root = device_root(exchange)
    try:
        with client.directory_lock(root):
            if name == "forget":
                forget(root)
            return {"ok": True, "running": False, "status": "stopped"}
    except client.DirectoryBusy:
        pass
    result = portable.ipc_connection(root / ADMIN, name, {}, reply_timeout=30)
    if name == "stop":
        with client.directory_lock(root, wait=35):
            return {"ok": True, "running": False, "status": "stopped"}
    return dict(result, running=True)


def persist_listener(exchange, config):
    """Remember only explicitly selected listeners. Old bridges lack this IPC."""
    from . import portable

    root = exchange.parent
    if not (root / ADMIN).is_dir():
        return
    try:
        with client.directory_lock(device_root(exchange)):
            # No live supervisor (e.g. wake-stop after a crash). Preserve the
            # user's opt-out across the next resume, without starting a bridge.
            if config is None and (root / PROFILE).is_file():
                _, token, data = read_profile(root)
                data["wake"] = None
                client.atomic_json(
                    root / PROFILE,
                    {"metadata": data, "signature": _signature(token, data)},
                )
            return
    except client.DirectoryBusy:
        portable.ipc_connection(root / ADMIN, "set-wake", {"config": config})
