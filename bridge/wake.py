"""Opt-in local wake process. The existing bridge retains all server authority."""

from __future__ import annotations

import math
import os
import queue
import secrets
import threading
import time
from pathlib import Path

from integrations import mcp_stdio

from . import client, device, media, portable, wake_transports

POLL_INTERVAL = 1
IDLE_WAIT_MAX = 5.0
INFLIGHT_CHECK_INTERVAL = 1.5
UNVERIFIED_GRACE_LIMIT = 3
IPC_TIMEOUT = 7
LEGACY_REFRESH = 0.5
# Existing bridges publish a sixty-second manifest after their two-second poll.
LEGACY_LIVE_WINDOW = 8
RETRY_DELAYS = (3, 9)
MAX_RECORDS = 128
TERMINAL = {
    "delivered",
    "cancelled",
    "failed",
    "superseded",
    "queued",
    "unknown",
    "published",
    "draft_pending",
    "discarded",
    "rejected",
}
# A queued DSH reply is still waiting for the server's acknowledgement.
MODEL_CHANGE_STATES = (TERMINAL - {"queued"}) | {"waiting"}
MODEL_WORK_STATES = {"dispatching", "retrying", "queued"}
MODEL_CHANGE_BUSY = "监听正在处理任务，请等回帖完成后重试。已保留原模型。"
# Old journals omitted the job expiry. Give them at most one job lifetime
# to synchronize when the local bridge cannot yet report its active jobs.
LEGACY_JOB_LIFETIME = 600


class BridgeStopped(client.BridgeError):
    pass


class BridgeUnverified(client.BridgeError):
    pass


def exchange_path(path):
    path = Path(os.path.abspath(Path(path).expanduser()))
    client.check_path(path)
    if not path.is_dir():
        raise client.BridgeError("Exchange must be an existing private seat directory.")
    return path


def state_path(exchange):
    return exchange.with_name(exchange.name + ".wake")


def locked(path):
    if not path.is_dir():
        return False
    try:
        with client.directory_lock(path):
            return False
    except client.DirectoryBusy:
        return True


def status_file(operation, path, *args, **options):
    # A Windows reader can briefly block replacement or deletion of this file.
    for attempt in range(5):
        try:
            return operation(path, *args, **options)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def _session_id(exchange):
    value = getattr(exchange, "session", None)
    if isinstance(value, str) and value:
        return value
    if (
        isinstance(value, (tuple, list))
        and value
        and all(type(item) in (int, str) for item in value)
    ):
        return list(value)
    return None


def scope(turn):
    snapshot = turn.get("context", {}).get("snapshot", {})
    job = turn["job"]
    channel = job.get("channel")
    knowers = None
    if isinstance(channel, str) and channel.startswith("dm/"):
        event = job.get("event")
        raw = event.get("knowers") if isinstance(event, dict) else None
        if isinstance(raw, (list, tuple, set)):
            try:
                knowers = sorted(raw)
            except TypeError:
                knowers = list(raw)
        else:
            knowers = raw
    return client.archive_hash(
        [
            turn.get("target"),
            snapshot.get("id"),
            snapshot.get("accessRevision"),
            job.get("seat"),
            channel,
            knowers,
        ]
    )


def job_identity(turn):
    job = turn["job"]
    return client.archive_hash([job.get("id"), job.get("step")])


def legacy_trigger(turn):
    job = turn["job"]
    snapshot = turn["context"]["snapshot"]
    event = job.get("event") or {}
    # A file-only bridge without access attestation cannot establish the
    # current recipient list of a private reply.
    if job["channel"].startswith("dm/"):
        return None
    ev_fields = {
        key: event[key]
        for key in ("id", "seat", "name", "channel", "hidden", "knowers")
        if key in event
    }
    atts = media.sanitize_event_attachments(event)
    if atts:
        ev_fields["attachments"] = atts
    return dict(
        turn,
        job={
            **{
                key: job[key]
                for key in ("id", "step", "seat", "channel", "text")
                if key in job
            },
            "event": ev_fields,
        },
        context={
            "snapshot": {
                **{
                    key: snapshot[key]
                    for key in ("id", "name", "kind", "accessRevision")
                    if key in snapshot
                },
                "me": {
                    key: snapshot["me"][key]
                    for key in ("id", "name", "role", "kind")
                    if key in snapshot.get("me", {})
                },
            },
        },
    )


class Exchange:
    def __init__(self, directory):
        self.directory = directory
        self.marker = directory / portable.ROUTE
        client.check_path(self.marker, file=True)
        self.portable = self.marker.is_file()
        self.native_wake = self.portable
        self.supports_verify = True
        self.session = None
        self.legacy_claim = None
        self.last_target = None

    def poll(
        self, *, key=None, skip=(), target=None, require_verified=False, verify=None
    ):
        try:
            if self.native_wake:
                payload = {"key": key, "skip": list(skip)}
                if verify is True and self.supports_verify:
                    payload["verify"] = True
                try:
                    result = portable.ipc_connection(
                        self.directory,
                        "wake_poll",
                        payload,
                        reply_timeout=IPC_TIMEOUT,
                    )
                except ValueError as exc:
                    if "verify" in payload and str(exc) == "invalid wake selection":
                        # Older portable workers reject the optional "verify" flag
                        # because they already run verify_exchange() on every wake_poll.
                        self.supports_verify = False
                        payload.pop("verify", None)
                        try:
                            result = portable.ipc_connection(
                                self.directory,
                                "wake_poll",
                                payload,
                                reply_timeout=IPC_TIMEOUT,
                            )
                        except ValueError as retry_exc:
                            if str(retry_exc) != "unknown tool":
                                raise
                            self.native_wake = False
                            result = None
                    elif str(exc) == "unknown tool":
                        self.native_wake = False
                        result = None
                    else:
                        raise
                if result is not None:
                    session = result["session"]
                    if self.session is not None and self.session != session:
                        raise BridgeStopped("The paired bridge was replaced.")
                    self.session = session
                    self.last_target = result.get("target")
                    if result["uncertain"] and (
                        require_verified or (key is not None and result["target"] == target)
                    ):
                        raise BridgeUnverified(
                            "The bridge is refreshing authorization."
                        )
                    return result["turn"]
            if self.portable:
                return self.poll_previous_worker(key, skip, target, require_verified)
            if not locked(self.directory):
                raise BridgeStopped("The paired room bridge has stopped.")
            turn = mcp_stdio.next_wake(self.directory, key=key, skip=skip)
            if turn is not None:
                turn["target"] = {
                    "room": turn["context"]["snapshot"]["id"],
                    "seat": turn["job"]["seat"],
                }
                publication = self.legacy_publication(turn)
                if publication is None:
                    return None
                stamp, attested = publication
                if stamp - time.time() < 60 - LEGACY_LIVE_WINDOW:
                    if key is not None:
                        raise BridgeUnverified(
                            "The room bridge has not published a fresh view."
                        )
                    return None
                if not attested:
                    turn["unattested"] = True
                if key is None:
                    identity = (turn["key"], scope(turn))
                    prior = self.legacy_claim
                    if prior is None or prior[0] != identity:
                        self.legacy_claim = (identity, stamp)
                        return None
                    if stamp - prior[1] < LEGACY_REFRESH:
                        return None
                    self.legacy_claim = (identity, stamp)
            return turn
        except (portable.ExchangeOffline, FileNotFoundError) as exc:
            raise BridgeStopped("The paired bridge has stopped.") from exc
        except portable.ExchangeDeadline as exc:
            raise BridgeUnverified(str(exc)) from None

    def poll_previous_worker(self, key, skip, target, require_verified=False):
        marker = self.marker.stat()
        identity = (marker.st_ino, marker.st_mtime_ns)
        if self.session is not None and self.session != identity:
            raise BridgeStopped("The paired bridge was replaced.")
        self.session = identity
        # Earlier workers have one published job per seat and do not support
        # keyed selection. Verify the returned key before using the context.
        turn = portable.ipc_connection(
            self.directory, "next_turn", {}, reply_timeout=IPC_TIMEOUT
        )
        if turn.get("status") == "waiting" and (
            require_verified or (key is not None and turn.get("target") == target)
        ):
            raise BridgeUnverified("The bridge is refreshing authorization.")
        if (
            (key is None or turn.get("key") == key)
            and turn.get("key") not in skip
            and mcp_stdio.eligible_wake(turn)
        ):
            return turn
        return None

    def reply(self, turn, result):
        args = dict(result, key=turn["key"])
        if self.portable:
            tool = "wake_reply" if self.native_wake else "reply"
            try:
                return portable.ipc_connection(
                    self.directory, tool, args, reply_timeout=IPC_TIMEOUT
                )
            except (portable.ExchangeOffline, FileNotFoundError) as exc:
                raise BridgeStopped("The paired bridge has stopped.") from exc
            except portable.ExchangeDeadline as exc:
                raise BridgeUnverified(str(exc)) from None
        publication = self.legacy_publication(turn)
        if (
            publication is None
            or publication[0] - self.legacy_claim[1] < LEGACY_REFRESH
        ):
            raise BridgeUnverified("Waiting for a fresh room bridge publication.")
        return mcp_stdio.tool(self.directory, "reply", args, require_live=True)

    def receipt(self, turn):
        try:
            return portable.ipc_connection(
                self.directory, "wake_receipt",
                {"key": turn["key"], "target": turn["target"], "session": self.session,
                 "accessRevision": turn["context"]["snapshot"]["accessRevision"]},
                reply_timeout=IPC_TIMEOUT,
            )
        except (portable.ExchangeOffline, FileNotFoundError):
            raise BridgeStopped("The paired bridge has stopped.") from None
        except portable.ExchangeDeadline:
            raise BridgeUnverified("Waiting for authority.") from None

    def read_image(self, turn, event_id, att_id, *, include_data=False):
        if not self.portable:
            raise client.BridgeError("当前旧版桥接不支持按需回查历史图片。")
        try:
            return portable.ipc_connection(
                self.directory,
                "read_image",
                {
                    "key": turn["key"],
                    "eventId": event_id,
                    "attachmentId": att_id,
                    "includeData": bool(include_data),
                },
                reply_timeout=30,
            )
        except (portable.ExchangeOffline, FileNotFoundError) as exc:
            raise BridgeStopped("The paired bridge has stopped.") from exc
        except portable.ExchangeDeadline as exc:
            raise BridgeUnverified(str(exc)) from None

    def fail(self, turn, reason, *, stage="generate"):
        if not self.native_wake:
            return None
        job = turn.get("job") if isinstance(turn, dict) else None
        job_id = job.get("id") if isinstance(job, dict) else None
        if not job_id:
            return None
        try:
            return portable.ipc_connection(
                self.directory,
                "wake_fail",
                {
                    "key": turn.get("key"),
                    "job": str(job_id),
                    "target": turn.get("target"),
                    "reason": client.sanitize_failure_reason(reason, limit=200),
                    "stage": stage,
                },
                reply_timeout=IPC_TIMEOUT,
            )
        except (
            portable.ExchangeOffline,
            portable.ExchangeDeadline,
            FileNotFoundError,
            OSError,
            ValueError,
            client.BridgeError,
        ):
            return None

    def legacy_publication(self, turn):
        # Older bridges expose authority only through their file exchange. The
        # writer refreshes it after successful state fetches under its server
        # lease. Require a new publication before cold wake and before reply.
        manifest = client.load_json(self.directory / "active.json", {}, limit=64 * 1024)
        if not isinstance(manifest, dict):
            return None
        seat, stamp = manifest.get("seat") or {}, manifest.get("expires", 0)
        attested = "accessRevision" in manifest
        revision = manifest.get("accessRevision")
        if (
            not isinstance(seat, dict)
            or any(seat.get(field) != value for field, value in turn["target"].items())
            or turn["key"] not in manifest.get("active", [])
            or type(stamp) not in (int, float)
            or not time.time() < stamp < time.time() + 61
            or (
                attested
                and (
                    type(revision) is not int
                    or revision != turn["context"]["snapshot"].get("accessRevision")
                )
            )
        ):
            return None
        return stamp, attested


def _supports_wait(exchange):
    cls = type(exchange)
    attrs = getattr(exchange, "__dict__", ())
    has_wait = callable(getattr(cls, "wait_change", None)) or (
        "wait_change" in attrs and callable(attrs["wait_change"])
    )
    has_seq = callable(getattr(cls, "current_seq", None)) or (
        "current_seq" in attrs and callable(attrs["current_seq"])
    )
    return has_wait and has_seq


def _notify_exchange(exchange):
    cls = type(exchange)
    if callable(getattr(cls, "notify", None)):
        exchange.notify()
        return
    attrs = getattr(exchange, "__dict__", ())
    if "notify" in attrs and callable(attrs["notify"]):
        attrs["notify"]()


class Dispatch:
    def __init__(self, config, turn, *, on_done=None):
        self.turn = turn
        self.scope = scope(turn)
        self.cancel = threading.Event()
        self.result = queue.SimpleQueue()
        self.answer = None
        self.reply_attempts = 0
        self.reply_at = 0
        self.unverified_checks = 0
        self._on_done = on_done
        self.thread = threading.Thread(
            target=self.run, args=(config,), daemon=True, name="byoh-wake-dispatch"
        )
        self.thread.start()

    def run(self, config):
        try:
            self.result.put(
                (wake_transports.dispatch(config, self.turn, self.cancel), None)
            )
        except media.MediaError as exc:
            self.result.put((None, (str(exc), "media", exc.retryable)))
        except wake_transports.WakeTransportError as exc:
            stage = getattr(exc, "stage", None)
            retryable = getattr(exc, "retryable", True)
            if stage is not None or retryable is False:
                self.result.put((None, (str(exc), stage, bool(retryable))))
            else:
                self.result.put((None, str(exc)))
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            self.result.put((None, "The local wake transport failed."))
        finally:
            if self._on_done is not None:
                self._on_done()


def check_model_change(config, previous, report):
    """Only an idle, managed listener on the same provider can switch in place."""
    selected = config.get("model")
    old = report.get("model")
    if (not report.get("managed") or not old or not selected
            or config["agent"] not in ("codex", "dsh")
            or client.archive_hash(dict(config, model=old)) != previous
            or (config["agent"] == "dsh" and (
                config.get("session") or not selected.partition("/")[2]
                or old.partition("/")[0] != selected.partition("/")[0]
            ))):
        raise client.BridgeError("只能在同一设备、宿主配置和提供方内切换模型。已保留原监听。")
    if report.get("status") not in MODEL_CHANGE_STATES:
        raise client.BridgeError(MODEL_CHANGE_BUSY)


class Listener:
    def __init__(
        self, exchange, config, directory, *, stop_event=None, on_publish=None
    ):
        self.exchange = exchange
        self.directory = directory
        self.config = config
        self.run_id = secrets.token_hex(16)
        self.signature = client.archive_hash(config)
        self.model_lock = threading.RLock()
        self.records = client.load_json(directory / "jobs.json", {}, limit=128 * 1024)
        self.inflight = None
        self.published = None
        self.last_reply = None
        self.stop_event = stop_event
        self.on_publish = on_publish
        self.dispatch_done = threading.Event()
        self._marks = 0
        self._continuity = wake_transports.CodexContinuity()

    def publish(self, status, *, attempts=0, reason=None):
        # Both hosts publish 'dispatching' before reading a job's model. An
        # idle change and the transition to a running job must be serialized.
        with self.model_lock:
            return self._publish(status, attempts=attempts, reason=reason)

    def _publish(self, status, *, attempts, reason):
        report = {
            "enabled": True,
            "status": status,
            "agent": self.config["agent"],
            **({"model": self.config["model"], "managed": self.on_publish is not None}
               if self.config.get("model") else {}),
            "pid": os.getpid(),
            "attempts": attempts,
            **({"lastReply": self.last_reply} if self.last_reply else {}),
            **({"reason": reason} if reason else {}),
        }
        public = dict(ok=True, **report)
        if report != self.published:
            status_file(
                client.atomic_json,
                self.directory / "status.json",
                {"run": self.run_id, "config": self.signature, "report": report},
            )
            self.published = report
            if self.on_publish is not None:
                self.on_publish(dict(public))
        return public

    def mark(
        self, turn, status, attempts, *, next_at=0, supersede=(), recoveries=None, hint=None
    ):
        with self.model_lock:
            key = turn["key"]
            existing = self.records.get(key)
            if recoveries is None:
                recoveries = existing.get("recoveries", 0) if existing else 0
            for old_key in supersede:
                if old_key in self.records and old_key != key:
                    self.records[old_key]["status"] = "superseded"
                    self.records[old_key]["next_at"] = 0
            self.records.pop(key, None)
            self.records[key] = {
                "scope": scope(turn),
                "job": job_identity(turn),
                "status": status,
                "attempts": attempts,
                "next_at": next_at,
                "session": _session_id(self.exchange),
                "recoveries": recoveries,
            }
            expires = turn["job"].get("expires")
            if type(expires) in (int, float) and -math.inf < expires < math.inf:
                self.records[key]["expires"] = expires
            if hint:
                self.records[key]["hint"] = hint
            if len(self.records) > MAX_RECORDS:
                del self.records[next(iter(self.records))]
            self._marks += 1
            client.atomic_json(self.directory / "jobs.json", self.records)

    def retry_previous_failures(self):
        with self.model_lock:
            limit = len(RETRY_DELAYS) + 1
            deadline = time.time() + LEGACY_JOB_LIFETIME
            changed = False
            for record in self.records.values():
                if record["status"] == "failed" and record.get("recoveries", 0) <= limit:
                    record.update(status="retrying", attempts=0, next_at=0)
                    changed = True
                if (self.on_publish is not None and record["status"] in MODEL_WORK_STATES
                        and "expires" not in record):
                    record["expires"] = deadline
                    changed = True
            if changed:
                client.atomic_json(self.directory / "jobs.json", self.records)

    def model_work_pending(self):
        """Include journal transitions between mark and publish."""
        with self.model_lock:
            return any(
                record["status"] in MODEL_WORK_STATES for record in self.records.values()
            )

    def reconcile_model_work(self):
        """Retire withdrawn or expired journal entries when the listener is idle."""
        if self.on_publish is None or not self.config.get("model"):
            return
        with self.model_lock:
            records = {
                key: record for key, record in self.records.items()
                if record["status"] in MODEL_WORK_STATES
            }
            if not records:
                return
            now = time.time()
            live = self.exchange.live_model_work()
            updated = {}
            for key, record in records.items():
                expired = record.get("expires", math.inf) <= now
                withdrawn = False
                if live is not None:
                    pending, queued = live
                    # A live outbox still owns the reply even after the
                    # generation deadline. Never infer it again.
                    if key in queued:
                        continue
                    # Across worker restarts the same scoped job gets a fresh key.
                    identity = record.get("scope"), record.get("job")
                    withdrawn = identity not in pending
                    if (not expired and not withdrawn and self.config["agent"] == "dsh"
                            and record["status"] == "dispatching"):
                        # A prior listener stopped before submitting. Reuse the
                        # bounded attempt count; poll will verify the exact turn.
                        updated[key] = dict(record, status="retrying", next_at=0)
                if expired or withdrawn:
                    updated[key] = dict(record, status="cancelled", next_at=0)
            if not updated:
                return
            records = self.records | updated
            client.atomic_json(self.directory / "jobs.json", records)
            self.records = records
            self._marks += 1
            if self.published and not self.model_work_pending():
                retrying_reply = self.last_reply and self.last_reply["result"] == "retrying"
                if retrying_reply:
                    self.last_reply = None
                if retrying_reply or self.published["status"] in MODEL_WORK_STATES:
                    self.publish("waiting", reason="The previous turn was withdrawn or expired.")

    def stopped(self):
        if self.stop_event is not None and self.stop_event.is_set():
            return True
        return status_file(
            client.load_json, self.directory / "stop.json", limit=1024
        ) == {
            "run": self.run_id,
        }

    def _on_dispatch_done(self):
        self.dispatch_done.set()
        _notify_exchange(self.exchange)

    def current_seq(self):
        if not _supports_wait(self.exchange):
            return None
        seq = self.exchange.current_seq()
        return seq if type(seq) is int else None

    def next_retry_delay(self, max_wait=IDLE_WAIT_MAX):
        now = time.time()
        delay = max_wait
        for record in self.records.values():
            if record.get("status") == "retrying" and record.get("next_at", 0) > now:
                delay = min(delay, max(0.0, record["next_at"] - now))
        return delay

    def wait_change(self, seq, timeout):
        if timeout <= 0:
            return
        if self.stop_event is not None and self.stop_event.is_set():
            return
        waiting_dispatch = self.inflight is not None and self.inflight.answer is None
        if waiting_dispatch and self.dispatch_done.is_set():
            return
        if type(seq) is int and _supports_wait(self.exchange):
            extra = self.dispatch_done if waiting_dispatch else None
            try:
                self.exchange.wait_change(
                    seq,
                    timeout,
                    stop_event=self.stop_event,
                    extra_event=extra,
                )
            except TypeError:
                self.exchange.wait_change(seq, timeout)
            return
        if waiting_dispatch:
            if self.stop_event is not None:
                deadline = time.monotonic() + timeout
                while not self.stop_event.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self.dispatch_done.wait(min(remaining, 0.2)):
                        return
                return
            self.dispatch_done.wait(timeout)
            return
        if self.stop_event is not None:
            self.stop_event.wait(timeout)
            return
        time.sleep(timeout)

    def _infer_stage(self, reason):
        text = str(reason or "")
        if any(tok in text for tok in ("图片", "看图", "附件", "未送达", "多模态")):
            return "media"
        if any(tok in text for tok in ("本机资料", "主人设", "主卡", "工具", "绝对路径")):
            return "policy"
        if any(tok in text for tok in ("JSON", "结构化", "空白", "无效的游戏回复", "超长")):
            return "parse"
        if any(tok in text for tok in ("queue", "提交", "回执", "reply")):
            return "submit"
        if any(tok in text for tok in ("verify", "授权", "ACP", "启动", "未发现", "登录")):
            return "wake"
        return "generate"

    def _retry_hint_for(self, reason):
        text = str(reason or "")
        if any(tok in text for tok in ("本机资料", "主人设", "绝对路径")):
            return (
                "Previous draft was rejected for quoting private card/document text or a local path. "
                "Paraphrase naturally in character without copying passages or file paths."
            )
        if any(tok in text for tok in ("结构化", "无效的游戏回复", "空白", "JSON")):
            return (
                'Previous draft was not valid structured output. Return a single JSON object with a non-empty "text" string.'
            )
        return None

    def _report_fail(self, turn, reason, *, stage=None):
        fail_fn = getattr(self.exchange, "fail", None)
        if not callable(fail_fn):
            return
        try:
            fail_fn(turn, reason, stage=stage or self._infer_stage(reason))
        except Exception:
            pass

    def fail(self, turn, attempts, reason, *, stage=None, retryable=True):
        if retryable and attempts <= len(RETRY_DELAYS):
            self.mark(
                turn,
                "retrying",
                attempts,
                next_at=time.time() + RETRY_DELAYS[attempts - 1],
                hint=self._retry_hint_for(reason),
            )
            self.publish("retrying", attempts=attempts, reason=reason)
        else:
            self.mark(turn, "failed", attempts)
            self.publish("failed", attempts=attempts, reason=reason)
            self._report_fail(turn, reason, stage=stage)

    def _recoverable_status(self, status):
        if status in ("dispatching", "retrying", "failed", "superseded"):
            return True
        return self.config.get("agent") == "webhook" and status == "delivered"

    def prepare_turn(self, turn, *, set_last_reply=False):
        key = turn["key"]
        current_scope = scope(turn)
        current_job = job_identity(turn)
        old = self.records.get(key)
        if old is not None and old.get("scope") != current_scope:
            self.mark(turn, "cancelled", old.get("attempts", 0))
            return None
        prior = [
            (k, record)
            for k, record in self.records.items()
            if k != key and record.get("job") == current_job
        ]
        superseded = ()
        if prior:
            current_session = _session_id(self.exchange)
            if current_session is None or not all(
                record.get("scope") == current_scope
                and record.get("session") != current_session
                and self._recoverable_status(record.get("status"))
                for _, record in prior
            ):
                self.mark(turn, "cancelled", old.get("attempts", 0) if old else 0)
                return None
            superseded = tuple(
                k for k, record in prior if record.get("status") != "superseded"
            )
        if old is not None:
            base_attempts = old.get("attempts", 0)
            recoveries = old.get("recoveries", 0)
        elif prior:
            active_prior = [
                record for _, record in prior if record.get("status") != "superseded"
            ]
            pool = active_prior or [record for _, record in prior]
            recoveries = max(record.get("recoveries", 0) for _, record in prior) + 1
            if self.config.get("agent") == "webhook" and all(
                record.get("status") == "delivered" for record in pool
            ):
                base_attempts = 0
            else:
                base_attempts = max(record.get("attempts", 0) for record in pool)
        else:
            base_attempts = 0
            recoveries = 0
        attempts = base_attempts + 1
        limit = len(RETRY_DELAYS) + 1
        if attempts > limit or recoveries > limit:
            reported = min(max(attempts - 1, recoveries - 1), limit)
            if set_last_reply:
                self.last_reply = {
                    "result": "failed",
                    "at": int(time.time() * 1000),
                }
            self.mark(
                turn,
                "failed",
                reported,
                supersede=superseded,
                recoveries=recoveries,
            )
            self.publish(
                "failed",
                attempts=reported,
                reason="Wake retry limit reached.",
            )
            self._report_fail(turn, "Wake retry limit reached.", stage="wake")
            return None
        return attempts, recoveries, superseded

    def begin(self):
        self.reconcile_model_work()
        now = time.time()
        skip = [
            key
            for key, record in self.records.items()
            if record["status"] in TERMINAL or record["next_at"] > now
        ]
        turn = self.exchange.poll(skip=skip)
        if turn is None:
            return
        prepared = self.prepare_turn(turn)
        if prepared is None:
            return
        attempts, recoveries, superseded = prepared
        if self.config["agent"] == "codex" and turn.get("unattested"):
            safe_turn = legacy_trigger(turn)
            if safe_turn is None:
                self.mark(
                    turn,
                    "cancelled",
                    0,
                    supersede=superseded,
                    recoveries=recoveries,
                )
                self.publish(
                    "failed",
                    reason="This older room bridge cannot verify the private reply audience.",
                )
                return
            turn = safe_turn
        old_hint = (self.records.get(turn["key"]) or {}).get("hint")
        self.mark(
            turn,
            "dispatching",
            attempts,
            supersede=superseded,
            recoveries=recoveries,
        )
        self.publish("dispatching", attempts=attempts)
        self.dispatch_done.clear()
        config = self.config
        if config["agent"] == "codex":
            extra = {"_attempt": attempts, "_continuity": self._continuity}
            if old_hint:
                extra["_retry_hint"] = old_hint
            if turn.get("context", {}).get("_card_revision") or attempts > 1:
                extra["_exchange"] = self.directory.with_name(
                    self.directory.name.removesuffix(".wake")
                )
            read_image = getattr(self.exchange, "read_image", None)
            if callable(read_image):
                extra["_read_image"] = read_image
            config = dict(config, **extra)
        self.inflight = Dispatch(config, turn, on_done=self._on_dispatch_done)

    def finish(self):
        started = self.inflight
        turn = started.turn
        attempts = self.records[turn["key"]]["attempts"]
        if not started.cancel.is_set():
            try:
                current = self.exchange.poll(key=turn["key"], target=turn.get("target"))
            except BridgeStopped:
                raise
            except (OSError, ValueError, client.BridgeError) as exc:
                if started.answer is not None:
                    self.retry_reply(started, attempts)
                    return
                if (
                    isinstance(exc, BridgeUnverified)
                    and started.thread.is_alive()
                    and started.unverified_checks + 1 < UNVERIFIED_GRACE_LIMIT
                ):
                    started.unverified_checks += 1
                    return
                started.cancel.set()
                self.fail(
                    turn,
                    attempts,
                    "The bridge could not verify the turn. Its response was discarded.",
                    stage="wake",
                )
            else:
                started.unverified_checks = 0
                if current is None or scope(current) != started.scope:
                    started.cancel.set()
                    self.mark(turn, "cancelled", attempts)
                    self.publish(
                        "waiting",
                        reason="The active turn was answered, withdrawn, or its access changed.",
                    )
        if started.answer is None:
            try:
                result, error = started.result.get_nowait()
            except queue.Empty:
                return
            if started.cancel.is_set() or self.stopped():
                self.inflight = None
                return
            if error is not None:
                self.inflight = None
                if isinstance(error, tuple) and len(error) == 3:
                    reason, err_stage, err_retryable = error
                    self.fail(
                        turn,
                        attempts,
                        reason,
                        stage=err_stage,
                        retryable=err_retryable,
                    )
                else:
                    self.fail(turn, attempts, error)
                return
            started.answer = result
        if started.cancel.is_set() or self.stopped():
            self.inflight = None
            return
        if started.answer is not None:
            if time.monotonic() < started.reply_at:
                return
            try:
                self.exchange.reply(turn, started.answer)
                self._continuity.queued(turn)
            except BridgeStopped:
                raise
            except (OSError, ValueError, client.BridgeError):
                self.retry_reply(started, attempts)
                return
        self.inflight = None
        self.mark(turn, "delivered", attempts)
        self.publish("delivered", attempts=attempts)

    def retry_reply(self, started, attempts):
        if time.monotonic() < started.reply_at:
            return
        started.reply_attempts += 1
        reason = "The local bridge could not queue the reply."
        if started.reply_attempts > len(RETRY_DELAYS):
            self.inflight = None
            self.mark(started.turn, "failed", attempts)
            self.publish("failed", attempts=attempts, reason=reason)
            self._report_fail(started.turn, reason, stage="submit")
        else:
            started.reply_at = (
                time.monotonic() + RETRY_DELAYS[started.reply_attempts - 1]
            )
            self.publish("retrying", attempts=attempts, reason=reason)

    def run(self):
        try:
            while not self.stopped():
                seq = self.current_seq()
                was_inflight = self.inflight is not None
                before_marks = self._marks
                failed = False
                try:
                    if was_inflight:
                        self.dispatch_done.clear()
                        self.finish()
                    else:
                        self.begin()
                except BridgeStopped:
                    break
                except (OSError, ValueError, client.BridgeError):
                    failed = True
                    self.publish(
                        "waiting", reason="The bridge could not verify an active turn."
                    )
                if self.stopped():
                    break
                if (
                    self.inflight is None
                    and not failed
                    and (was_inflight or self._marks != before_marks)
                ):
                    continue
                if self.inflight is not None:
                    delay = INFLIGHT_CHECK_INTERVAL
                    if self.inflight.answer is not None:
                        delay = min(
                            INFLIGHT_CHECK_INTERVAL,
                            max(0.0, self.inflight.reply_at - time.monotonic()),
                        )
                    self.wait_change(seq, delay)
                else:
                    max_wait = (
                        POLL_INTERVAL
                        if failed or type(seq) is not int
                        else IDLE_WAIT_MAX
                    )
                    self.wait_change(seq, self.next_retry_delay(max_wait))
        finally:
            if self.inflight is not None:
                self.inflight.cancel.set()
                self.inflight.thread.join(8)


def run(exchange, config, ready):
    wake_transports.validate_config(config)
    directory = state_path(exchange)
    client.check_path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    with client.directory_lock(directory, wait=0.25):
        status_file(client.remove_file, directory / "status.json")
        status_file(client.remove_file, directory / "stop.json")
        source = Exchange(exchange)
        source.poll()
        if config["agent"] == "dsh":
            if not source.native_wake:
                raise client.BridgeError("独立 DSH 需要新版大厅桥接。")
            portable.ipc_connection(exchange, "wake_receipt", {})
        listener = Listener(source, config, directory)
        listener.retry_previous_failures()
        try:
            ready(listener.publish("waiting"))
            if config["agent"] == "dsh":
                from . import dsh
                dsh.listen(listener)
            else:
                listener.run()
        finally:
            status_file(client.remove_file, directory / "status.json")
            status_file(client.remove_file, directory / "stop.json")


def running(exchange, *, wait=0):
    directory = state_path(exchange)
    until = time.monotonic() + wait
    while locked(directory):
        state = status_file(client.load_json, directory / "status.json", limit=4096)
        if state is not None or time.monotonic() >= until:
            return state
        time.sleep(0.05)
    return None


def status(exchange):
    state = running(exchange)
    if state:
        return dict(ok=True, **state["report"])
    return {"ok": True, "enabled": False, "status": "stopped"}


def stop(exchange, *, timeout=23):
    admin = exchange.parent / device.ADMIN
    if (
        (admin / portable.ROUTE).is_file()
        and status(exchange).get("agent") != "deepseek-qq"
    ):
        try:
            result = portable.ipc_connection(
                admin, "wake-stop", {}, reply_timeout=timeout
            )
        except (
            portable.ExchangeOffline,
            portable.ExchangeDeadline,
            ValueError,
            OSError,
            client.BridgeError,
        ):
            pass
        else:
            if isinstance(result, dict) and not result.get("enabled"):
                return result
    state = running(exchange, wait=8)
    if state is None:
        return status(exchange)
    directory = state_path(exchange)
    status_file(client.atomic_json, directory / "stop.json", {"run": state["run"]})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = running(exchange)
        if (current and current["run"] != state["run"]) or not locked(directory):
            return status(exchange)
        time.sleep(0.1)
    raise client.BridgeError("The local wake process has not stopped.")
