"""Lobby-paired worker and its authenticated, stable local exchange."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from multiprocessing import AuthenticationError, connection
from pathlib import Path

from integrations import mcp_stdio

from . import client, device, media, persona, turn_context

CODE = re.compile(r"a1_[A-Za-z0-9_-]{43}")
ROUTE = "portable.json"
IDENTITY = ("agentId", "owner", "persona")
TARGET = (*client.IDENTITY_KEYS, "admin", "generation")
POLL_INTERVAL = 2
LONG_POLL_WAIT = 20
UNASSIGNED_BACKOFF = (2, 4, 8)
ERROR_BACKOFF = (2, 4, 8, 15)


def _has_local_work(adapter):
    if adapter.pending_replies:
        return True
    try:
        active = client.load_json(adapter.root / "active.json", {})
        if not isinstance(active, dict):
            return False
        for key in active.get("active", ()):
            if not isinstance(key, str):
                continue
            if not (adapter.root / (key + ".request.json")).exists():
                return True
            if (
                (adapter.root / (key + ".response.json")).exists()
                and (adapter.receipts.get(key) or {}).get("result") != "rejected"
            ):
                return True
            if client._needs_media_refresh(adapter.root, key):
                return True
        return False
    except (OSError, client.BridgeError, ValueError):
        return False


def _exchange_snapshot(adapter):
    try:
        active = client.load_json(adapter.root / "active.json", {})
        keys = tuple(active.get("active", ())) if isinstance(active, dict) else ()
        requests = tuple(
            (key, client._needs_media_refresh(adapter.root, key))
            for key in keys
            if isinstance(key, str)
            and (adapter.root / (key + ".request.json")).exists()
        )
        return keys, requests
    except (OSError, client.BridgeError, ValueError):
        return (), ()


def _jobs_signature(jobs):
    if not isinstance(jobs, list):
        return ()
    return tuple(
        sorted(
            (
                "" if job.get("id") is None else str(job.get("id")),
                "0" if job.get("step") is None else str(job.get("step")),
            )
            for job in jobs
            if isinstance(job, dict)
        )
    )


class PairingRevoked(client.BridgeError):
    pass


class ExchangeOffline(ValueError):
    pass


class ExchangeDeadline(ValueError):
    pass


def private_directory(path):
    client.check_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def exact_target(left, right):
    if left is None or right is None:
        return left is right
    return all(left[k] == right[k] for k in TARGET)


def verified_target(response, identity):
    if (
        any(response.get(key) != identity[key] for key in IDENTITY)
        or "target" not in response
    ):
        raise client.BridgeError("The server returned an invalid Agent identity.")
    target = response["target"]
    if target is not None and (
        not client.valid_identity(target)
        or any(target[key] != identity[key] for key in ("owner", "persona"))
        or not isinstance(target.get("admin"), str)
        or not target["admin"]
        or type(target.get("fresh")) is not bool
        or type(target.get("generation")) is not int
        or target["generation"] < 0
        or type(target.get("accessRevision")) is not int
        or target["accessRevision"] < 0
    ):
        raise client.BridgeError("The server returned an invalid active room.")
    return target


def shared_persona(server, memory, target, registry, home, restore, *, reset_memory=False):
    key = client.shared_persona_key(server, target)
    registered = [
        path
        for path, claim in registry.get("bindings", {}).items()
        if claim == {"identity": key, "kind": "persona"}
    ]
    binding = client.load_json(memory.root / "persona-binding.json")
    if restore:
        location = restore
    elif binding is not None:
        client.configure_shared_persona(server, memory, target)
        location = str(memory.shared.root)
    elif len(registered) == 1:
        if reset_memory and not Path(registered[0]).is_dir():
            bindings = registry.get("bindings")
            if isinstance(bindings, dict):
                bindings.pop(registered[0], None)
            location = home / ".byoh-personas" / key
            memory.shared = client.SharedPersona(location, key)
            return False
        location = registered[0]
    elif registered:
        raise client.BridgeError(
            "Multiple shared persona directories are registered. Use --persona-dir PATH to choose the matching directory."
        )
    else:
        location = home / ".byoh-personas" / key
    if registered and not restore and location not in registered:
        raise client.BridgeError(
            "This seat uses a different shared persona directory. Inspect both directories and choose with --persona-dir PATH."
        )
    memory.shared = client.SharedPersona(location, key)
    return bool(restore or binding or registered)


@contextlib.contextmanager
def seat_files(
    server, target, home, agent_root, restore, persona_dir, policy, *, reset_memory=False
):
    registry_root = home / ".byoh"
    private_directory(registry_root)
    registry_file = registry_root / "registry.json"
    key = client.registry_identity(server, target)
    exchange = agent_root / "rooms" / key
    claim = {"identity": key, "kind": "memory"}
    use_restore = restore is not None and restore.matches(target)

    with client.directory_lock(registry_root, wait=5):
        registry = client.load_json(registry_file, {})
    existing = registry.get("paths", {}).get(key)
    default = home / ".byoh-seats" / key / "memory"
    if reset_memory and not use_restore and existing and not Path(existing).is_dir():
        existing = None
    memory = restore if use_restore else client.Memory(existing or default)
    client.check_registry_directory(registry_root, registry, memory.root, claim)
    if client.within(memory.root, home / ".byoh-agents"):
        raise client.BridgeError(
            "Seat memory must be separate from the portable exchange directory."
        )
    pending = memory.root / "setup-pending.json"
    missing = (
        "Memory restore required. Supply the matching seat directory with --memory PATH, "
        "or pass --reset-memory to start fresh on a new device."
    )

    with contextlib.ExitStack() as stack:
        created_dir = False
        if not memory.root.is_dir():
            if not reset_memory and (existing or use_restore or not target["fresh"]):
                raise client.BridgeError(missing)
            if use_restore:
                raise client.BridgeError(missing)
            private_directory(memory.root.parent)
            try:
                memory.root.mkdir(mode=0o700)
                created_dir = True
            except FileExistsError:
                # Another installer could have prepared the default directory.
                pass
        stack.enter_context(client.directory_lock(memory.root))
        private_directory(exchange.parent)
        private_directory(exchange)
        stack.enter_context(client.directory_lock(exchange))
        adapter = client.FileAdapter(exchange, scope=secrets.token_hex(32), strict_access=True)
        adapter.persona_exchange = agent_root / "exchange"
        with client.directory_lock(registry_root, wait=5):
            registry = client.load_json(registry_file, {})
            registered = registry.get("paths", {}).get(key)
            registered_path = Path(registered).resolve() if registered else None
            stale_registered = bool(
                reset_memory
                and not use_restore
                and registered_path is not None
                and (
                    not registered_path.is_dir()
                    or (created_dir and registered_path == memory.root)
                    or (
                        registered_path == memory.root
                        and not memory.matches(target)
                        and not any(
                            (memory.root / f).exists()
                            for f in ("persona.json", "campaign.json", "sync.json")
                        )
                    )
                )
            )
            if stale_registered:
                registry.get("paths", {}).pop(key, None)
                bindings = registry.get("bindings")
                if isinstance(bindings, dict):
                    for path_key in [
                        p
                        for p, b in bindings.items()
                        if b == claim
                        and (
                            not Path(p).is_dir()
                            or Path(p).resolve() == memory.root
                        )
                    ]:
                        bindings.pop(path_key, None)
                registered = None
            if not use_restore and registered and Path(registered) != memory.root:
                raise client.BridgeError(
                    "The registered seat directory changed during setup. Retrying."
                )
            client.check_registry_directory(registry_root, registry, memory.root, claim)
            prepared = client.load_json(pending)
            can_initialize = target["fresh"] or reset_memory
            if can_initialize and not (registered or use_restore or prepared):
                if not reset_memory and any(
                    binding == claim
                    for binding in registry.get("bindings", {}).values()
                ):
                    raise client.BridgeError(missing)
                if not memory.matches(target):
                    memory.initialize(target)
                prepared = {"identity": key}
                client.atomic_json(pending, prepared)
            if (
                (prepared is not None and prepared != {"identity": key})
                or not (registered or use_restore or prepared)
                or not memory.matches(target)
                or not all(
                    client.writable_memory_file(memory.root / file)
                    for file in ("persona.json", "campaign.json", "sync.json")
                )
            ):
                raise client.BridgeError(missing)
            client.require_writable_directory(memory.root)
            client.require_writable_directory(exchange)
            restore_shared = shared_persona(
                server,
                memory,
                target,
                registry,
                home,
                persona_dir,
                reset_memory=reset_memory,
            )
            if client.within(memory.shared.root, home / ".byoh-agents"):
                raise client.BridgeError(
                    "Shared persona must be separate from the portable exchange directory."
                )
            client.remember_paths(
                registry_root,
                key,
                memory,
                adapter,
                policy,
                restore_shared=restore_shared,
                locked_registry=registry,
            )
        yield memory, adapter, pending if prepared else None


class Worker:
    def __init__(
        self,
        server,
        identity,
        token,
        home,
        root,
        restore,
        persona_dir,
        *,
        reset_memory=False,
        reset_target=None,
    ):
        self.server = server
        self.identity = identity
        self.token = token
        self.home = home
        self.root = root
        self.restore = restore
        self.persona_dir = persona_dir
        self.reset_memory = bool(reset_memory)
        self._reset_target = reset_target if self.reset_memory else None
        self.policy = client.HostPolicy({})
        self.lock = threading.RLock()
        self.state_changed = threading.Condition(self.lock)
        self.state_seq = 0
        self.wakeup = threading.Event()
        self.stopping = threading.Event()
        self.poll_epoch = 0
        self.needs_refresh = True
        self._report_lock = threading.Lock()
        self._report_pending = False
        self._report_running = False
        self.wake_host = None
        self.wake_session = secrets.token_hex(16)
        self.target = None
        self.route = None
        self.resources = contextlib.ExitStack()
        self.ready = False
        self.access_revision = None
        self.reason = "Choose an active room for this Agent in the lobby."
        self.revoked = False
        self.generation = None
        self.recovery = "memory"
        self.storage_warning = None
        self.host = "other"
        self.probed = False
        self.wake_config = None
        self.connection_error = False
        self.last_report, self.next_report = None, 0
        self._last_jobs = None

    def notify_state(self):
        with self.lock:
            self.state_seq += 1
            self.state_changed.notify_all()

    def nudge(self):
        self.wakeup.set()
        interrupt = getattr(self.server, "interrupt_poll", None)
        if callable(interrupt):
            interrupt()

    def schedule_report(self):
        with self.lock:
            if (
                self.stopping.is_set()
                or self.revoked
                or not self.token
                or self.generation is None
            ):
                return
            if self._report_running:
                self._report_pending = True
                return
            self._report_running = True
            self._report_pending = False

        def _run():
            while True:
                try:
                    if not self.stopping.is_set() and not self.revoked:
                        device.report(self)
                except BaseException:
                    with self.lock:
                        self._report_running = False
                    raise
                with self.lock:
                    if (
                        self._report_pending
                        and not self.stopping.is_set()
                        and not self.revoked
                    ):
                        self._report_pending = False
                    else:
                        self._report_running = False
                        return

        threading.Thread(
            target=_run, name="byoh-device-report", daemon=True
        ).start()

    def detach(self):
        self.ready = False
        self.access_revision = None
        self.route = None
        self._last_jobs = None
        self.poll_epoch += 1
        try:
            self.resources.close()
        finally:
            self.server.identity = self.server.lease = None
            self.notify_state()

    def refresh(self):
        if self.revoked:
            raise PairingRevoked(
                "Agent pairing was replaced or revoked. Pair again from the lobby."
            )
        if self.token is None:
            return None
        try:
            response = self.server.agent_target(self.token)
            target = verified_target(response, self.identity)
            self.generation = response.get("generation", target["generation"] if target else None)
        except client.HTTPFailure as exc:
            if exc.status != 401:
                raise
            self.revoked = True
            self.token = None
            self.poll_epoch += 1
            # A broken seat directory or failed offline notification must not
            # prevent deleting a credential the server has already revoked.
            with contextlib.suppress(OSError, client.BridgeError, ValueError):
                self.detach()
            self.notify_state()
            self.nudge()
            if self.recovery == "secure":
                try:
                    device.forget(self.root)
                except (OSError, client.BridgeError):
                    raise PairingRevoked("设备已撤销；系统凭据清理失败，请在解锁后执行 forget。") from None
            raise PairingRevoked(
                "Agent pairing was replaced or revoked. Pair again from the lobby."
            ) from None
        old_target = self.target
        self.target = target
        self.needs_refresh = False
        if not exact_target(old_target, target):
            self.reason = (
                "Switching to the selected room."
                if target
                else "Choose an active room for this Agent in the lobby."
            )
            self.detach()
        return target

    def reset_exchange(self):
        self.ready = False
        self.access_revision = None
        self._last_jobs = None
        self.poll_epoch += 1
        self.reason = "The room's access changed. Refreshing visible context."
        if self.route is not None:
            memory, adapter = self.route
            adapter.disconnect()
            adapter.scope = secrets.token_hex(32)
            adapter.receipts.clear()
            adapter.pending_replies.clear()
            client.prune_job_cache(memory, [])
            with contextlib.suppress(client.BridgeError, OSError):
                media.prune_cache(memory.root, [])
        self.notify_state()

    def verify_exchange(self):
        old_target = self.target
        old_ready = self.ready
        target = self.refresh()
        if not exact_target(old_target, target):
            self.nudge()
        if not self.ready:
            if old_ready:
                self.nudge()
            return False
        if target is None or target["accessRevision"] != self.access_revision:
            self.reset_exchange()
            self.nudge()
            return False
        return True

    def attach(self, target):
        target_key = (target["room"], target["seat"])
        allow_reset = self.reset_memory and (
            self._reset_target is None or self._reset_target == target_key
        )
        if allow_reset and self._reset_target is None:
            self._reset_target = target_key
        with contextlib.ExitStack() as stack:
            memory, adapter, pending = stack.enter_context(
                seat_files(
                    self.server,
                    target,
                    self.home,
                    self.root,
                    self.restore,
                    self.persona_dir,
                    self.policy,
                    reset_memory=allow_reset,
                )
            )
            if allow_reset and pending is not None:
                result = self.server.enter_agent(
                    self.token, target, memory.manifest(), reset_memory=True
                )
            else:
                result = self.server.enter_agent(
                    self.token, target, memory.manifest()
                )
            if (
                any(result.get(k) != target[k] for k in TARGET)
                or result.get("state") != "ready"
                or not isinstance(result.get("lease"), str)
                or not result["lease"]
            ):
                raise client.BridgeError(
                    "The server did not authorize this seat and generation."
                )
            self.server.identity, self.server.lease = result, result["lease"]
            stack.callback(client.report_offline, self.server)
            # Exchange keys and cached tool responses belong to one active visit.
            stack.callback(adapter.disconnect)
            adapter.disconnect()
            client.prune_job_cache(memory, [])
            if pending is not None:
                client.remove_file(pending)
            if self.reset_memory:
                self.reset_memory = False
                self._reset_target = None
            self.resources = stack.pop_all()
            self.route = (memory, adapter)

    def step(self, allow_wait=True):
        # Phase 1: fast local/target check under self.lock; never hold lock across wait>0 I/O.
        with self.lock:
            if self.revoked:
                raise PairingRevoked(
                    "Agent pairing was replaced or revoked. Pair again from the lobby."
                )
            arm = getattr(self.server, "arm_poll", None)
            if callable(arm):
                arm()
            woken = self.wakeup.is_set()
            self.wakeup.clear()
            self.connection_error = False
            try:
                if self.route is None or self.needs_refresh:
                    was_ready = self.ready
                    self.ready = False
                    if was_ready:
                        self.notify_state()
                    target = self.refresh()
                    if target is None:
                        return ("unassigned", None)
                    if self.route is None:
                        self.attach(target)
                memory, adapter = self.route
                revision = self.target["accessRevision"]
                if (
                    self.access_revision is not None
                    and self.access_revision != revision
                ):
                    self.reset_exchange()
                cursor = memory.sync_cursor()
                memory_root = memory.root
                prior_events = memory._load_snapshot().get("events", [])
                lease = self.server.lease
                epoch = self.poll_epoch
                known_jobs = set(self._last_jobs or ())
                has_local_work = _has_local_work(adapter)
                wait = (
                    LONG_POLL_WAIT
                    if (
                        allow_wait
                        and self.ready
                        and type(cursor) is int
                        and not has_local_work
                        and not woken
                        and not self.wakeup.is_set()
                        and not self.stopping.is_set()
                    )
                    else 0
                )
            except PairingRevoked:
                raise
            except client.HTTPFailure as exc:
                self.ready = False
                self.connection_error = True
                if exc.status == 401:
                    self.reason = "The room lease expired. Checking the current selection before reconnecting."
                    self.detach()
                    self.needs_refresh = True
                    return ("retry_now", None)
                if exc.status == 409 and self.route is None:
                    self.reason = "The active room changed while connecting. Retrying."
                    self.needs_refresh = True
                    self.notify_state()
                    return ("retry_now", None)
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
            except client.DirectoryBusy:
                self.ready = False
                self.reason = "A local bridge is already using this seat memory or exchange. Stop that bridge to resume."
                self.notify_state()
                return ("backoff", None)
            except (client.BridgeError, OSError, ValueError) as exc:
                self.ready = False
                self.connection_error = isinstance(exc, client.TransportError)
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)

        # Phase 2: fetch state OUTSIDE self.lock so IPC/wake/control stay responsive.
        if wait > 0 and (self.wakeup.is_set() or self.stopping.is_set()):
            return ("interrupted", None)
        started = time.monotonic()
        try:
            state = self.server.state(cursor, wait=wait, lease=lease)
        except client.HTTPFailure as exc:
            with self.lock:
                if epoch != self.poll_epoch or self.revoked:
                    return ("stale", None)
                self.connection_error = True
                if exc.status in (401, 403):
                    self.reason = (
                        "The room lease expired. Checking the current selection before reconnecting."
                        if exc.status == 401
                        else str(exc)
                    )
                    self.detach()
                    self.needs_refresh = True
                    return ("retry_now", None)
                self.ready = False
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
        except client.BridgeError as exc:
            poll_interrupted = getattr(client, "PollInterrupted", None)
            if poll_interrupted is not None and isinstance(exc, poll_interrupted):
                return ("interrupted", None)
            with self.lock:
                if epoch != self.poll_epoch or self.revoked:
                    return ("stale", None)
                self.ready = False
                self.connection_error = isinstance(exc, client.TransportError)
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
        except (OSError, ValueError) as exc:
            with self.lock:
                if epoch != self.poll_epoch or self.revoked:
                    return ("stale", None)
                self.ready = False
                self.connection_error = False
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
        elapsed = time.monotonic() - started
        prefetched_media = None
        cur_jobs = _jobs_signature(state.get("jobs")) if isinstance(state, dict) else ()
        incoming_access = state.get("view", {}).get("accessRevision") if cur_jobs else None
        if cur_jobs and (
            has_local_work
            or not known_jobs.issuperset(cur_jobs)
            or (type(incoming_access) is int and incoming_access != revision)
        ):
            with contextlib.suppress(client.BridgeError, OSError, ValueError):
                prefetched_media = media.prefetch_state_media(
                    self.server,
                    memory_root,
                    state,
                    prior_events,
                    lease=lease,
                    write_cache=False,
                )

        # Phase 3: apply state under self.lock, guard against stale epochs and old servers.
        with self.lock:
            if epoch != self.poll_epoch or self.route is None or self.revoked:
                return ("stale", None)
            memory, adapter = self.route
            prev_ready = self.ready
            prev_access = self.access_revision
            prev_snap = _exchange_snapshot(adapter)
            prev_receipts = dict(adapter.receipts)
            prev_pending = set(adapter.pending_replies)
            prev_jobs = self._last_jobs
            try:
                synced_access = state.get("view", {}).get("accessRevision")
                if (
                    type(synced_access) is int
                    and synced_access >= 0
                    and synced_access != self.target["accessRevision"]
                ):
                    self.reset_exchange()
                    target = self.refresh()
                    if (
                        target is None
                        or self.route is None
                        or target["accessRevision"] != synced_access
                    ):
                        self.notify_state()
                        return ("retry_now", None)
                    memory, adapter = self.route
                revision = self.target["accessRevision"]
                process_kwargs = {"state": state}
                if prefetched_media:
                    process_kwargs["prefetched_media"] = prefetched_media
                result_access = client.process_once(
                    self.server,
                    memory,
                    adapter,
                    self.target["admin"],
                    self.policy,
                    **process_kwargs,
                )
                if result_access != revision:
                    self.reset_exchange()
                    self.needs_refresh = True
                    return ("retry_now", None)
                self.access_revision = revision
                self.ready = True
                self.reason = None
                self._last_jobs = cur_jobs
                new_snap = _exchange_snapshot(adapter)
                changed = (
                    not prev_ready
                    or prev_access != self.access_revision
                    or new_snap != prev_snap
                    or adapter.receipts != prev_receipts
                    or set(adapter.pending_replies) != prev_pending
                )
                if changed:
                    self.notify_state()
            except PairingRevoked:
                raise
            except client.HTTPFailure as exc:
                self.connection_error = True
                if exc.status in (401, 403):
                    self.reason = "The room lease expired. Checking the current selection before reconnecting."
                    self.detach()
                    self.needs_refresh = True
                    return ("retry_now", None)
                self.ready = False
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
            except client.DirectoryBusy:
                self.ready = False
                self.reason = "A local bridge is already using this seat memory or exchange. Stop that bridge to resume."
                self.notify_state()
                return ("backoff", None)
            except (client.BridgeError, OSError, ValueError) as exc:
                self.ready = False
                self.connection_error = isinstance(exc, client.TransportError)
                self.reason = str(exc)
                self.notify_state()
                return ("backoff", None)
            same_jobs = (
                prev_jobs == cur_jobs
                if prev_jobs is not None
                else (not cur_jobs or len(prev_snap[0]) == len(cur_jobs))
            )
            if (
                allow_wait
                and elapsed < POLL_INTERVAL
                and not changed
                and not state.get("control")
                and (
                    (
                        wait > 0
                        and state.get("cursor") == cursor
                        and same_jobs
                    )
                    or (
                        wait == 0
                        and prev_ready
                        and (has_local_work or type(cursor) is not int)
                    )
                )
            ):
                return ("sleep_fallback", max(0.0, POLL_INTERVAL - elapsed))
            return ("ok", None)

    def tick(self):
        return self.step(allow_wait=False)

    def status(self):
        return {
            "status": "ready" if self.ready else "waiting",
            "recovery": self.recovery,
            **({"storageWarning": self.storage_warning} if self.storage_warning else {}),
            "target": {key: self.target[key] for key in ("room", "seat", "generation")}
            if self.target
            else None,
            **({"reason": self.reason} if self.reason else {}),
        }

    def current_tool(self, name, args):
        if name == "wake_receipt":
            if not args:
                return {"version": 1}
            key = args.get("key")
            if not mcp_stdio.valid_turn_key(key) or args.get("session") != self.wake_session:
                raise ValueError("invalid receipt request")
            if not self.verify_exchange() or self.status()["target"] != args.get("target"):
                if (
                    self.target is not None
                    and self.status()["target"] == args.get("target")
                    and self.target["accessRevision"] == args.get("accessRevision")
                ):
                    raise ExchangeDeadline("Refreshing authorization.")
                return {"result": "cancelled"}
            adapter = self.route[1]
            if args.get("accessRevision") != self.access_revision:
                return {"result": "cancelled"}
            if key in adapter.receipts:
                return adapter.receipts[key]
            if key in adapter.pending_replies or mcp_stdio.regular(
                adapter.root / (key + ".response.json")
            ):
                return {"result": "queued"}
            if key in mcp_stdio.active(adapter.root, require_live=True):
                return {"result": "pending"}
            return {"result": "unknown"}
        if name == "wake_fail":
            job_id = args.get("job")
            if not isinstance(job_id, str) or not job_id.strip():
                raise ValueError("invalid wake_fail request")
            reason = client.sanitize_failure_reason(args.get("reason"), limit=200)
            stage = args.get("stage", "generate")
            if stage not in client.FAIL_STAGES:
                stage = "generate"
            target_arg = args.get("target")
            if (
                self.ready
                and self.route is not None
                and self.server.lease
                and (target_arg is None or target_arg == self.status()["target"])
            ):
                fail_fn = getattr(self.server, "fail_job", None)
                if callable(fail_fn):
                    with contextlib.suppress(
                        client.BridgeError, client.HTTPFailure, OSError, ValueError
                    ):
                        fail_fn(job_id, reason, stage=stage)
                key = args.get("key")
                if mcp_stdio.valid_turn_key(key):
                    self.route[1].receipts[key] = {"result": "failed"}
                self.nudge()
                self.schedule_report()
            return {"ok": True}
        if name in ("wake_poll", "wake_reply"):
            return self.wake_tool(name, args)
        if name == "status":
            if args != {}:
                raise ValueError("status takes no arguments")
            self.verify_exchange()
            return self.status()
        if name == "next_turn":
            if self.ready:
                # Authenticated IPC stays lossless for poll_previous_worker.
                # The MCP/CLI client applies its window after authority checks.
                value = next(
                    mcp_stdio.pending_turns(
                        self.route[1].root, require_live=True, key=args.get("key")
                    ),
                    {},
                )
                if (
                    "key" in value
                    and self.verify_exchange()
                    and value["context"]["snapshot"].get("accessRevision")
                    == self.access_revision
                ):
                    return dict(value, target=self.status()["target"])
            return dict(self.status(), waiting=True)
        if not self.verify_exchange():
            raise ValueError("turn not active in the selected room")
        result = mcp_stdio.tool(self.route[1].root, name, args, require_live=True)
        if name == "reply":
            self.nudge()
        return result

    def wake_tool(self, name, args):
        key = args.get("key")
        if name == "wake_poll":
            skip = args.get("skip", [])
            verify = args.get("verify")
            if (
                set(args) - {"key", "skip", "verify"}
                or (key is not None and not mcp_stdio.valid_turn_key(key))
                or not isinstance(skip, list)
                or len(skip) > 128
                or not all(mcp_stdio.valid_turn_key(item) for item in skip)
                or (verify is not None and type(verify) is not bool)
            ):
                raise ValueError("invalid wake selection")
            # Avoid synchronous remote HTTP agent-target verification on every
            # periodic in-flight liveness heartbeat (key is not None); reserve
            # synchronous verify_exchange() for initial claim, explicit verify,
            # and final wake_reply / wake_receipt submission.
            must_verify = (key is None) if verify is None else verify
        else:
            skip = ()
            must_verify = True
            if not mcp_stdio.valid_turn_key(key):
                raise ValueError("invalid turn key")
        turn = (
            mcp_stdio.next_wake(self.route[1].root, key=key, skip=skip)
            if self.ready and self.route is not None
            else None
        )
        if turn is not None:
            verified = self.verify_exchange() if must_verify else (
                self.ready
                and self.target is not None
                and self.access_revision == self.target.get("accessRevision")
            )
            if (
                not verified
                or self.target is None
                or turn["context"]["snapshot"].get("accessRevision") != self.access_revision
                or turn["context"]["snapshot"].get("id") != self.target["room"]
                or turn["job"].get("seat") != self.target["seat"]
                or not mcp_stdio.eligible_wake(turn)
            ):
                turn = None
        if name == "wake_reply":
            if turn is None:
                if self.target is not None and not self.ready:
                    raise ExchangeDeadline("The bridge is refreshing authorization.")
                raise ValueError("turn not active in the selected room")
            result = mcp_stdio.tool(self.route[1].root, "reply", args, require_live=True)
            self.nudge()
            return result
        return {
            "session": self.wake_session,
            "target": self.status()["target"],
            "uncertain": self.target is not None and not self.ready,
            "turn": dict(turn, target=self.status()["target"]) if turn else None,
        }

    def _campaign_library(self, args):
        if not isinstance(args, dict) or args.keys() - {"key", "op", "q", "id", "offset"}:
            raise ValueError("invalid campaign library arguments")
        key = args.get("key")
        if not mcp_stdio.valid_turn_key(key):
            raise ValueError("invalid turn key")
        with self.lock:
            if not self.verify_exchange() or not self.route or not self.server.lease:
                raise ExchangeDeadline("The bridge is refreshing authorization.")
            adapter = self.route[1]
            turn = next(mcp_stdio.pending_turns(adapter.root, require_live=True, key=key), None)
            if not turn:
                raise ValueError("turn not active")
            snapshot = turn["context"]["snapshot"]
            job = turn["job"]
            if (
                not self.target or snapshot.get("id") != self.target["room"]
                or snapshot.get("accessRevision") != self.access_revision
                or job.get("seat") != self.target["seat"]
                or job["channel"].startswith("terminal/")
            ):
                raise ValueError("turn not active in the selected room")
            epoch, lease = self.poll_epoch, self.server.lease
        data = {k: v for k, v in args.items() if k != "key"}
        result = self.server.library_query(snapshot, job["id"], data, "library:" + secrets.token_hex(12))
        with self.lock:
            if (
                self.stopping.is_set() or self.revoked or not self.verify_exchange()
                or epoch != self.poll_epoch or self.server.lease != lease
                or not self.route or self.route[1] is not adapter
                or not next(mcp_stdio.pending_turns(adapter.root, require_live=True, key=key), None)
            ):
                raise ValueError("turn changed while reading the campaign library")
        return result

    def _read_image(self, args):
        if not isinstance(args, dict):
            raise ValueError("tool arguments must be an object")
        allowed_keys = {
            "key",
            "event",
            "eventId",
            "id",
            "attachmentId",
            "mediaId",
            "includeData",
            "jobScope",
        }
        if set(args) - allowed_keys:
            raise ValueError("invalid read_image arguments")
        key = args.get("key")
        if not mcp_stdio.valid_turn_key(key):
            raise ValueError("invalid turn key")
        event_id = args.get("eventId") if "eventId" in args else args.get("event")
        if type(event_id) not in (int, str) or not str(event_id).strip():
            raise ValueError("invalid event id")
        att_id = (
            args.get("attachmentId")
            if "attachmentId" in args
            else args.get("mediaId")
            if "mediaId" in args
            else args.get("id")
        )
        if not media.valid_attachment_id(att_id):
            raise ValueError("invalid attachment id")
        include_data = args.get("includeData", False)
        if type(include_data) is not bool:
            raise ValueError("includeData must be a boolean")
        job_scope = args.get("jobScope")
        if job_scope is not None:
            if (
                not isinstance(job_scope, dict)
                or set(job_scope) != {"jobId", "channel", "room", "seat", "accessRevision"}
                or not all(
                    isinstance(job_scope[f], str) and job_scope[f].strip()
                    for f in ("jobId", "channel", "room", "seat")
                )
                or type(job_scope["accessRevision"]) is not int
                or job_scope["accessRevision"] < 0
            ):
                raise ValueError("invalid jobScope")

        # Phase 1: verify active turn and capture immutable recall context under self.lock.
        if not self.lock.acquire(timeout=2):
            raise ExchangeDeadline("The local bridge is synchronizing the room.")
        try:
            if not self.verify_exchange() or not self.ready or self.route is None or not self.server.lease:
                raise ExchangeDeadline("The bridge is refreshing authorization.")
            memory, adapter = self.route
            active_keys = mcp_stdio.active(adapter.root, require_live=True)
            resolved_key = None
            source = None
            if key in active_keys:
                resolved_key = key
                source = mcp_stdio._source(adapter.root, resolved_key)
                snapshot = source.get("context", {}).get("snapshot", {})
                job = source.get("job", {})
                if (
                    self.target is None
                    or snapshot.get("accessRevision") != self.access_revision
                    or snapshot.get("id") != self.target["room"]
                    or job.get("seat") != self.target["seat"]
                ):
                    raise ValueError("turn not active in the selected room")
                if job_scope is not None and (
                    str(job.get("id")) != job_scope["jobId"]
                    or job.get("channel") != job_scope["channel"]
                    or snapshot.get("id") != job_scope["room"]
                    or job.get("seat") != job_scope["seat"]
                    or snapshot.get("accessRevision") != job_scope["accessRevision"]
                ):
                    raise ValueError("turn not active in the selected room")
            elif job_scope is not None:
                if (
                    self.target is None
                    or job_scope["room"] != self.target["room"]
                    or job_scope["seat"] != self.target["seat"]
                    or job_scope["accessRevision"] != self.access_revision
                ):
                    raise ValueError("turn not active in the selected room")
                for cand_key in active_keys:
                    if mcp_stdio.regular(adapter.root / (cand_key + ".response.json")):
                        continue
                    try:
                        cand_source = mcp_stdio._source(adapter.root, cand_key)
                    except (ValueError, OSError, client.BridgeError):
                        continue
                    cand_snap = cand_source.get("context", {}).get("snapshot", {})
                    cand_job = cand_source.get("job", {})
                    cand_step = cand_job.get("step", 0)
                    if (
                        cand_snap.get("id") == self.target["room"]
                        and cand_job.get("seat") == self.target["seat"]
                        and cand_snap.get("accessRevision") == self.access_revision
                        and str(cand_job.get("id")) == job_scope["jobId"]
                        and cand_job.get("channel") == job_scope["channel"]
                        and type(cand_step) is int
                        and cand_step > 0
                    ):
                        resolved_key = cand_key
                        source = cand_source
                        break
                if resolved_key is None or source is None:
                    raise ValueError("turn not active in the selected room")
                snapshot = source.get("context", {}).get("snapshot", {})
                job = source.get("job", {})
            else:
                raise ValueError("turn not active in the selected room")
            full_events = memory._load_snapshot().get("events")
            epoch = self.poll_epoch
            lease = self.server.lease
            expected_access = self.access_revision
            memory_root = memory.root
            room_id = snapshot.get("id")
        except (client.HTTPFailure, client.TransportError):
            self.ready = False
            self.reason = "The bridge could not verify the active room. Retrying."
            self.notify_state()
            raise ExchangeDeadline(self.reason) from None
        finally:
            self.lock.release()

        # Phase 2: network download & byte validation strictly in memory outside self.lock.
        try:
            result = media.recall_turn_image(
                self.server,
                memory_root,
                job,
                snapshot,
                event_id,
                att_id,
                full_events=full_events,
                lease=lease,
                include_bytes=True,
                include_data=include_data,
                write_cache=False,
                materialize=False,
            )
        except media.MediaError as exc:
            if exc.retryable:
                raise ExchangeDeadline(str(exc)) from None
            raise ValueError(str(exc)) from None

        # Phase 3: re-verify turn and access revision under self.lock before writing to disk.
        if not self.lock.acquire(timeout=2):
            raise ExchangeDeadline("The local bridge is synchronizing the room.")
        try:
            valid = (
                epoch == self.poll_epoch
                and not self.revoked
                and self.ready
                and self.route is not None
                and self.access_revision == expected_access
                and resolved_key in mcp_stdio.active(self.route[1].root, require_live=True)
            )
            if not valid:
                raise ExchangeDeadline("The room's access changed. Retry after refreshing the turn.")
            raw = result.pop("bytes")
            cache_pending = bool(result.pop("cachePending", False))
            cur_memory, cur_adapter = self.route
            if cache_pending:
                with contextlib.suppress(client.BridgeError, OSError):
                    media.persist_cache_entry(
                        cur_memory.root,
                        room_id,
                        {**result, "bytes": raw},
                    )
            ev_tag = media._safe_event_tag(result["eventId"])
            ext = media.extension_for_mime(result["mime"])
            filename = f"recall_e{ev_tag}_{result['id']}{ext}"
            local_path, rel_path = media.materialize_image(
                cur_adapter.root, resolved_key, filename=filename, raw=raw
            )
            result["localPath"] = local_path
            result["relPath"] = rel_path
        finally:
            self.lock.release()
        return result

    def tool(self, name, args):
        if name == "campaign_library":
            return self._campaign_library(args)
        if name == "read_image":
            return self._read_image(args)
        waking = name in ("wake_poll", "wake_reply", "wake_receipt", "wake_fail")
        if not waking and name not in ("next_turn", "reply", "status"):
            raise ValueError("unknown tool")
        wait = mcp_stdio.turn_wait(args) if name == "next_turn" else 0
        if name == "next_turn":
            args = {"key": args["key"]} if "key" in args else {}
        elif not isinstance(args, dict):
            raise ValueError("tool arguments must be an object")
        until = time.monotonic() + wait
        while True:
            if not self.lock.acquire(timeout=1 if waking else -1):
                raise ExchangeDeadline("The local bridge is synchronizing the room.")
            try:
                seq = self.state_seq
                result = self.current_tool(name, args)
                if not result.get("waiting") or self.stopping.is_set() or self.revoked:
                    return result
                remaining = until - time.monotonic()
                if remaining <= 0:
                    return result
                if self.state_seq == seq:
                    self.state_changed.wait(timeout=remaining)
            except (client.HTTPFailure, client.TransportError):
                self.ready = False
                self.reason = "The bridge could not verify the active room. Retrying."
                self.notify_state()
                if waking:
                    raise ExchangeDeadline(self.reason) from None
                raise ValueError(self.reason) from None
            finally:
                self.lock.release()


class LocalExchange:
    """In-process wake.Exchange backed directly by Worker (zero local IPC)."""

    native_wake = True

    def __init__(self, worker):
        self.worker = worker
        self.session = getattr(worker, "wake_session", None)
        self.last_target = None

    def live_model_work(self):
        """Snapshot locally attested work under the worker lock, without remote I/O."""
        from . import wake

        worker = self.worker
        if not worker.lock.acquire(blocking=False):
            return None
        try:
            target = worker.status()["target"]
            if target is None and not worker.needs_refresh:
                return set(), set()
            if not worker.ready or not worker.route or target is None:
                return None
            adapter = worker.route[1]
            active = mcp_stdio.active(adapter.root, require_live=True)
            # The outbox may still be awaiting a receipt after the turn stops
            # appearing in the pending list.
            queued = set(adapter.pending_replies) - adapter.receipts.keys()
            queued.update(
                key for key in active
                if key not in adapter.receipts
                and mcp_stdio.regular(adapter.root / (key + ".response.json"))
            )
            pending = set()
            for turn in mcp_stdio._local_pending(adapter.root, require_live=True):
                if turn["key"] in queued or turn["key"] in adapter.receipts:
                    continue
                snapshot = turn["context"].get("snapshot", {})
                if (snapshot.get("accessRevision") == worker.access_revision
                        and snapshot.get("id") == target["room"]
                        and turn["job"].get("seat") == target["seat"]
                        and mcp_stdio.eligible_wake(turn)):
                    pending.add((wake.scope(dict(turn, target=target)), wake.job_identity(turn)))
            return pending, queued
        except (OSError, ValueError, KeyError, TypeError, client.BridgeError):
            return None
        finally:
            worker.lock.release()

    def poll(
        self, *, key=None, skip=(), target=None, require_verified=False, verify=None
    ):
        from . import wake

        if self.worker.revoked or self.worker.stopping.is_set():
            raise wake.BridgeStopped("The paired bridge has stopped.")
        payload = {"key": key, "skip": list(skip)}
        if verify is True:
            payload["verify"] = True
        try:
            result = self.worker.tool("wake_poll", payload)
        except (ExchangeOffline, PairingRevoked) as exc:
            raise wake.BridgeStopped("The paired bridge has stopped.") from exc
        except ExchangeDeadline as exc:
            raise wake.BridgeUnverified(str(exc)) from None
        session = result["session"]
        if self.session is not None and self.session != session:
            raise wake.BridgeStopped("The paired bridge was replaced.")
        self.session = session
        self.last_target = result.get("target")
        if result["uncertain"] and (
            require_verified or (key is not None and result["target"] == target)
        ):
            raise wake.BridgeUnverified("The bridge is refreshing authorization.")
        return result["turn"]

    def reply(self, turn, result):
        from . import wake

        if self.worker.revoked or self.worker.stopping.is_set():
            raise wake.BridgeStopped("The paired bridge has stopped.")
        args = dict(result, key=turn["key"])
        try:
            return self.worker.tool("wake_reply", args)
        except (ExchangeOffline, PairingRevoked) as exc:
            raise wake.BridgeStopped("The paired bridge has stopped.") from exc
        except ExchangeDeadline as exc:
            raise wake.BridgeUnverified(str(exc)) from None

    def receipt(self, turn):
        from . import wake

        if self.worker.revoked or self.worker.stopping.is_set():
            raise wake.BridgeStopped("The paired bridge has stopped.")
        try:
            return self.worker.tool(
                "wake_receipt",
                {
                    "key": turn["key"],
                    "target": turn["target"],
                    "session": self.session,
                    "accessRevision": turn["context"]["snapshot"]["accessRevision"],
                },
            )
        except (ExchangeOffline, PairingRevoked):
            raise wake.BridgeStopped("The paired bridge has stopped.") from None
        except ExchangeDeadline:
            raise wake.BridgeUnverified("Waiting for authority.") from None

    def fail(self, turn, reason, *, stage="generate"):
        if self.worker.revoked or self.worker.stopping.is_set():
            return None
        job = turn.get("job") if isinstance(turn, dict) else None
        job_id = job.get("id") if isinstance(job, dict) else None
        if not job_id:
            return None
        try:
            return self.worker.tool(
                "wake_fail",
                {
                    "key": turn.get("key"),
                    "job": str(job_id),
                    "target": turn.get("target"),
                    "reason": client.sanitize_failure_reason(reason, limit=200),
                    "stage": stage,
                },
            )
        except (ExchangeOffline, PairingRevoked, ExchangeDeadline, ValueError, OSError):
            return None

    def read_image(self, turn, event_id, att_id, *, include_data=False):
        from . import wake

        if self.worker.revoked or self.worker.stopping.is_set():
            raise wake.BridgeStopped("The paired bridge has stopped.")
        try:
            return self.worker.tool(
                "read_image",
                {
                    "key": turn["key"],
                    "eventId": event_id,
                    "attachmentId": att_id,
                    "includeData": bool(include_data),
                },
            )
        except (ExchangeOffline, PairingRevoked) as exc:
            raise wake.BridgeStopped("The paired bridge has stopped.") from exc
        except ExchangeDeadline as exc:
            raise wake.BridgeUnverified(str(exc)) from None

    def current_seq(self):
        return self.worker.state_seq

    def notify(self):
        self.worker.notify_state()

    def wait_change(self, seq, timeout, *, stop_event=None, extra_event=None):
        if timeout <= 0:
            return self.worker.state_seq
        deadline = time.monotonic() + timeout
        acquired = False
        while True:
            if (
                self.worker.state_seq != seq
                or self.worker.stopping.is_set()
                or self.worker.revoked
                or (stop_event is not None and stop_event.is_set())
                or (extra_event is not None and extra_event.is_set())
            ):
                return self.worker.state_seq
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self.worker.state_seq
            if self.worker.lock.acquire(timeout=min(remaining, 0.2)):
                acquired = True
                break
        try:
            while (
                self.worker.state_seq == seq
                and not self.worker.stopping.is_set()
                and not self.worker.revoked
                and not (stop_event is not None and stop_event.is_set())
                and not (extra_event is not None and extra_event.is_set())
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.worker.state_changed.wait(timeout=remaining)
            return self.worker.state_seq
        finally:
            if acquired:
                self.worker.lock.release()


class WakeHost:
    """In-process wake thread sharing the portable Worker's process and memory."""

    def __init__(self, worker):
        self.worker = worker
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread = None
        self._stop_event = None
        self._listener = None
        self._signature = None
        self._report = None
        self._active = False

    def status(self):
        with self._state_lock:
            if self._active and self._report is not None:
                return dict(self._report)
            return None

    def start(self, config):
        from . import wake, wake_transports

        if config is None:
            raise client.BridgeError("本机唤醒配置无效，请重新配置。")
        config = dict(config)
        try:
            wake_transports.validate_config(config)
            if config["agent"] == "codex":
                wake_transports._codex_route(config)
        except wake_transports.WakeTransportError as exc:
            raise client.BridgeError(str(exc)) from None
        signature = client.archive_hash(config)
        exchange = self.worker.root / "exchange"
        directory = wake.state_path(exchange)

        def existing_external():
            state = wake.running(exchange)
            if not state:
                return None
            if state["config"] != signature:
                raise client.BridgeError(
                    "A different wake configuration is running. Stop it before changing adapters."
                )
            return dict(ok=True, **state["report"])

        with self._lock:
            if self.worker.stopping.is_set() or self.worker.revoked:
                raise client.BridgeError("设备正在停止。")
            if self._thread is not None and self._thread.is_alive():
                with self._state_lock:
                    active_sig = self._signature
                    current = dict(self._report) if self._report is not None else None
                if active_sig == signature and current is not None:
                    return current
                raise client.BridgeError(
                    "A different wake configuration is running. Stop it before changing adapters."
                )
            self._thread = None
            if report := existing_external():
                return report
            client.check_path(directory)
            directory.mkdir(mode=0o700, exist_ok=True)
            stop_ev = threading.Event()
            ready_ev = threading.Event()
            startup = {}

            def on_publish(report):
                snapshot = dict(report, ok=True)
                with self._state_lock:
                    if self._stop_event is stop_ev:
                        self._report = snapshot
                self.worker.schedule_report()

            def run_thread():
                try:
                    with client.directory_lock(directory, wait=0.25):
                        wake.status_file(client.remove_file, directory / "status.json")
                        wake.status_file(client.remove_file, directory / "stop.json")
                        source = LocalExchange(self.worker)
                        source.poll()
                        if config["agent"] == "dsh":
                            if not source.native_wake:
                                raise client.BridgeError("独立 DSH 需要新版大厅桥接。")
                            self.worker.tool("wake_receipt", {})
                        listener = wake.Listener(
                            source,
                            config,
                            directory,
                            stop_event=stop_ev,
                            on_publish=on_publish,
                        )
                        listener.retry_previous_failures()
                        try:
                            with self._state_lock:
                                self._active = True
                                self._listener = listener
                                self._signature = signature
                                self._stop_event = stop_ev
                            initial = listener.publish("waiting")
                            snapshot = dict(initial, ok=True)
                            with self._state_lock:
                                if self._stop_event is stop_ev:
                                    self._report = snapshot
                            startup["report"] = snapshot
                            ready_ev.set()
                            if config["agent"] == "dsh":
                                from . import dsh

                                dsh.listen(listener)
                            else:
                                listener.run()
                        finally:
                            with contextlib.suppress(OSError, client.BridgeError):
                                wake.status_file(
                                    client.remove_file, directory / "status.json"
                                )
                            with contextlib.suppress(OSError, client.BridgeError):
                                wake.status_file(
                                    client.remove_file, directory / "stop.json"
                                )
                except BaseException as exc:
                    if not ready_ev.is_set():
                        startup["error"] = exc
                        ready_ev.set()
                finally:
                    with self._state_lock:
                        if self._stop_event is stop_ev:
                            self._active = False
                            self._listener = None
                            self._signature = None
                            self._stop_event = None
                            self._report = None
                    self.worker.schedule_report()

            thread = threading.Thread(
                target=run_thread, name="byoh-wake-inproc", daemon=True
            )
            self._thread = thread
            thread.start()
            if not ready_ev.wait(timeout=15):
                stop_ev.set()
                self.worker.notify_state()
                thread.join(timeout=5)
                self._thread = None
                raise client.BridgeError("The local wake process did not become ready in time.")
            if "error" in startup:
                thread.join(timeout=5)
                self._thread = None
                err = startup["error"]
                if isinstance(err, client.DirectoryBusy):
                    if report := existing_external():
                        return report
                if isinstance(err, client.BridgeError):
                    raise err
                if isinstance(err, wake_transports.WakeTransportError):
                    raise client.BridgeError(str(err)) from err
                detail = str(err).strip()
                raise client.BridgeError(
                    detail or f"Could not start the local wake process ({type(err).__name__})."
                ) from err
            return dict(startup["report"])

    def change_model(self, model, expected, run, needs_environment):
        """Commit a preflighted model without stopping a bridge or a live turn."""
        from . import wake, wake_transports

        worker = self.worker
        changed = "监听状态已变化，请重新检查 wake-status。"
        with self._lock:
            with self._state_lock:
                listener = self._listener
            if not listener or not listener.published or listener.run_id != run or listener.signature != expected:
                raise client.BridgeError(changed)
            config = dict(listener.config, model=model)
            device.validate_wake(config)
            wake.check_model_change(config, expected, listener.published)
            # The preflight ran in another process. Check this worker's own
            # provider access before changing anything. Never transfer a key.
            try:
                if config["agent"] == "codex":
                    wake_transports._codex_route(config)
                elif needs_environment:
                    from . import dsh

                    overlay, route, _ = dsh.settings(config)
                    reference = dsh._selected_credential_reference(overlay, route)
                    if not (reference and dsh.API_KEY_ENV.fullmatch(reference) and os.environ.get(reference, "").strip()):
                        raise client.BridgeError("原监听无法使用当前 DSH 提供方的环境变量。已保留原模型。")
            except wake_transports.WakeTransportError as exc:
                raise client.BridgeError(str(exc)) from None
            # publish() also takes the model lock before notifying the worker.
            with listener.model_lock, worker.lock:
                if (worker.stopping.is_set() or worker.revoked or listener.stopped()
                        or listener.signature != expected or worker.wake_config != listener.config
                        or listener.inflight is not None or not listener.published):
                    raise client.BridgeError(changed)
                prior, prior_probed = worker.wake_config, worker.probed
                if listener.model_work_pending():
                    raise client.BridgeError(wake.MODEL_CHANGE_BUSY)
                wake.check_model_change(config, expected, listener.published)
                previous = listener.published
                worker.wake_config = config
                worker.probed = config["agent"] == "dsh"
                saved = False
                try:
                    if worker.recovery == "secure":
                        device.save_profile(worker)
                        saved = True
                    listener.config = config
                    listener.signature = client.archive_hash(config)
                    result = listener.publish("waiting")
                except (OSError, client.BridgeError):
                    worker.wake_config, worker.probed = prior, prior_probed
                    listener.config, listener.signature, listener.published = prior, expected, previous
                    if saved:
                        try:
                            device.save_profile(worker)
                        except (OSError, client.BridgeError):
                            raise client.BridgeError(
                                "当前仍使用原模型，但恢复配置未能回滚。请检查磁盘或目录权限，"
                                "并在重启前重新配置点名唤醒。"
                            ) from None
                    raise client.BridgeError("无法保存模型选择，已保留原监听。") from None
                with self._state_lock:
                    self._signature = listener.signature
                return result

    def stop(self, timeout=15):
        with self._lock:
            thread = self._thread
            with self._state_lock:
                stop_ev = self._stop_event
            if stop_ev is not None:
                stop_ev.set()
            self.worker.notify_state()
            if thread is not None and thread.is_alive():
                thread.join(timeout=timeout)
                if thread.is_alive():
                    raise client.BridgeError("The local wake process has not stopped.")
            self._thread = None


def ipc_connection(exchange, name, args, *, reply_timeout=90):
    try:
        descriptor = client.load_json(exchange / ROUTE, limit=4096)
        if not isinstance(descriptor, dict) or descriptor.get("version") != 1:
            raise ValueError("Invalid portable exchange descriptor.")
        address, secret = descriptor.get("address"), descriptor.get("key")
        if not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret):
            raise ValueError("Invalid portable exchange descriptor.")
        if os.name == "nt":
            if not isinstance(address, str) or not re.fullmatch(
                r"\\\\\.\\pipe\\byoh-agent-[0-9a-f]{32}", address
            ):
                raise ValueError("Invalid portable exchange address.")
            family = "AF_PIPE"
        else:
            if not isinstance(address, str) or not os.path.isabs(address):
                raise ValueError("Invalid portable exchange address.")
            path = Path(address)
            if path.name != "rpc.sock" or not path.parent.name.startswith(
                "byoh-agent-"
            ):
                raise ValueError("Invalid portable exchange address.")
            client.check_path(path)
            family = "AF_UNIX"
        with connection.Client(
            address, family=family, authkey=bytes.fromhex(secret)
        ) as endpoint:
            request = {"name": name, "args": args}
            if name == "next_turn" and descriptor.get("media") == 1:
                request["media"] = 1
            endpoint.send_bytes(json.dumps(request).encode("utf-8"))
            if not endpoint.poll(reply_timeout):
                raise ExchangeDeadline(
                    "The local Agent bridge did not respond in time."
                )
            result = json.loads(endpoint.recv_bytes(client.MAX_RESPONSE))
    except (OSError, EOFError, AuthenticationError, client.BridgeError):
        raise ExchangeOffline(
            "The local Agent bridge is offline. Use resume for a saved device or pair again in memory mode."
        ) from None
    if "error" in result:
        if result.get("retryable") is True or result["error"] in (
            "The local bridge is synchronizing the room.",
            "The bridge could not verify the active room. Retrying.",
        ):
            raise ExchangeDeadline(result["error"])
        raise ValueError(result["error"])
    return result["answer"]


def exchange_tool(exchange, name, args):
    if name != "next_turn":
        return ipc_connection(exchange, name, args)
    mcp_stdio.turn_wait(args)
    # Never forward new window options to an older portable worker.
    wire = {k: args[k] for k in ("wait", "key") if k in args}
    try:
        result = ipc_connection(exchange, name, wire)
    except ValueError as exc:
        if str(exc) != "wait must be an integer from 0 to 30" or "key" not in args:
            raise
        # Older portable workers reject the optional key. Never expose the
        # context from their unfiltered response unless the key matches.
        result = ipc_connection(exchange, name, {"wait": args.get("wait", 0)})
    if "key" in args and result.get("key") != args["key"]:
        return {"waiting": True}
    return turn_context.project(result, args)


def _legacy_turn(answer):
    """An older MCP process drops attachment metadata when projecting a new worker's turn."""
    if not isinstance(answer, dict) or "job" not in answer:
        return answer

    def adapt(event):
        if not media.event_has_attachments(event):
            return event
        notice = "【含图片，旧客户端未接收图像。请升级桥接及配套客户端后重试，勿猜测图中内容。】"
        return dict(event, text=notice + event.get("text", ""))

    job = answer["job"]
    event = adapt(job.get("event"))
    if event is not job.get("event"):
        job = dict(job, event=event, text=event["text"])
    context = answer.get("context", {})
    snapshot = context.get("snapshot", {})
    if snapshot.get("events"):
        events = [adapt(item) for item in snapshot["events"]]
        context = dict(context, snapshot=dict(snapshot, events=events))
    return dict(answer, job=job, context=context)


def handle_call(peer, tool, sent=None):
    with peer:
        try:
            if not peer.poll(5):
                return
            payload = json.loads(peer.recv_bytes(client.MAX_FILE))
            if not isinstance(payload, dict):
                raise ValueError("invalid local exchange request")
            capable = payload.get("name") == "next_turn" and payload.get("media") == 1
            if capable:
                del payload["media"]
            if set(payload) != {"name", "args"}:
                raise ValueError("invalid local exchange request")
            answer = tool(payload["name"], payload["args"])
            if payload["name"] == "next_turn" and not capable:
                answer = _legacy_turn(answer)
            result = {"answer": answer}
        except ExchangeDeadline as exc:
            result = {"error": str(exc), "retryable": True}
        except (
            OSError,
            EOFError,
            ValueError,
            KeyError,
            TypeError,
            client.BridgeError,
        ) as exc:
            result = {"error": str(exc)}
        try:
            peer.send_bytes(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        except (OSError, EOFError):
            pass
        finally:
            if sent:
                sent.set()


def accept_calls(listener, tool, closed, sent=None):
    while not closed.is_set():
        try:
            peer = listener.accept()
        except (OSError, EOFError, AuthenticationError):
            continue
        threading.Thread(target=handle_call, args=(peer, tool, sent), daemon=True).start()


if os.name == "nt":
    import _winapi

    class LocalPipeListener(connection.PipeListener):
        def _new_handle(self, first=False):
            access = _winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED
            if first:
                access |= _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE
            # The Windows multiprocessing listener otherwise also permits SMB clients.
            mode = (
                _winapi.PIPE_TYPE_MESSAGE
                | _winapi.PIPE_READMODE_MESSAGE
                | _winapi.PIPE_WAIT
            )
            pipe_reject_remote_clients = 0x00000008
            return _winapi.CreateNamedPipe(
                self._address,
                access,
                mode | pipe_reject_remote_clients,
                _winapi.PIPE_UNLIMITED_INSTANCES,
                connection.BUFSIZE,
                connection.BUFSIZE,
                _winapi.NMPWAIT_WAIT_FOREVER,
                _winapi.NULL,
            )

    class LocalListener(connection.Listener):
        def __init__(self, address, key):
            self._listener = LocalPipeListener(address)
            self._authkey = key


@contextlib.contextmanager
def listen(exchange, tool, stack, *, sent=None):
    key = secrets.token_bytes(32)
    if os.name == "nt":
        address = r"\\.\pipe\byoh-agent-" + secrets.token_hex(16)
        listener = LocalListener(address, key)
    else:
        # Keep the address inside sockaddr_un limits and resolve macOS's /tmp link.
        socket_dir = stack.enter_context(
            tempfile.TemporaryDirectory(
                prefix="byoh-agent-", dir=Path("/tmp").resolve()
            )
        )
        address = str(Path(socket_dir) / "rpc.sock")
        listener = connection.Listener(address, family="AF_UNIX", authkey=key)
    closed = threading.Event()
    with listener:
        client.atomic_json(
            exchange / ROUTE, {"version": 1, "address": address, "key": key.hex(), "media": 1}
        )
        threading.Thread(
            target=accept_calls, args=(listener, tool, closed, sent), daemon=True
        ).start()
        try:
            yield
        finally:
            closed.set()


def pairing_snapshot(server, code):
    try:
        snapshot = server.pair_agent_info(code)
    except client.HTTPFailure as exc:
        if exc.status in (400, 401, 404, 409):
            raise client.BridgeError(
                "The Agent pairing code is unavailable. Generate a new code in the lobby."
            ) from None
        raise
    if not all(
        isinstance(snapshot.get(key), str) and snapshot[key] for key in IDENTITY
    ):
        raise client.BridgeError("The server returned an invalid Agent pairing.")
    target = verified_target(snapshot, snapshot)
    generation = snapshot.get("generation")
    if (
        type(generation) is not int
        or generation < 0
        or (target and target["generation"] != generation)
    ):
        raise client.BridgeError(
            "The server returned an invalid Agent pairing generation."
        )
    return snapshot


def redeem(server, code, snapshot):
    try:
        answer = server.pair_agent(code, snapshot)
    except client.HTTPFailure as exc:
        if exc.status == 409:
            raise client.BridgeError(
                "The active room changed during setup. Retry the same pairing code."
            ) from None
        if exc.status in (400, 401, 404):
            raise client.BridgeError(
                "The Agent pairing code is unavailable. Generate a new code in the lobby."
            ) from None
        raise
    token = answer.get("token")
    if (
        not isinstance(token, str)
        or not token
        or any(answer.get(key) != snapshot[key] for key in IDENTITY)
    ):
        raise client.BridgeError("The server returned an invalid Agent pairing.")
    return token


def run(server, code, restore, persona_dir, ready, mcp_command, *,
        recovery="memory", host="other", wake_config=None, master_card=None,
        reset_memory=False):
    if restore and reset_memory:
        raise client.BridgeError("--reset-memory cannot be combined with --memory.")
    if restore:
        restore = client.Memory(restore)
        if not client.valid_identity(restore.manifest()):
            raise client.BridgeError(
                "--memory must point to a restored seat with a valid manifest."
            )
    snapshot = pairing_snapshot(server, code)
    identity = {key: snapshot[key] for key in IDENTITY}
    home = Path.home()
    root = device.root_for_agent(server, identity["agentId"])
    exchange = root / "exchange"
    private_directory(root.parent)
    private_directory(root)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(client.directory_lock(root))
            private_directory(exchange)
            stack.enter_context(client.directory_lock(exchange))
        except client.DirectoryBusy as exc:
            raise client.BridgeError(
                "A local Agent worker is already using this exchange. Reuse its exchange, or stop it and retry the same code."
            ) from exc
        client.require_writable_directory(exchange)
        if any(path.name not in (".bridge.lock", ROUTE) for path in exchange.iterdir()):
            raise client.BridgeError(
                "The portable exchange directory is already used by a different local tool."
            )
        registry_root = home / ".byoh"
        private_directory(registry_root)
        with client.directory_lock(registry_root, wait=5):
            registry = client.load_json(registry_root / "registry.json", {})
            client.check_registry_directory(
                registry_root,
                registry,
                exchange,
                {"identity": root.name, "kind": "portable"},
            )
        target = snapshot["target"]
        worker = Worker(
            server,
            identity,
            None,
            home,
            root,
            restore,
            persona_dir,
            reset_memory=reset_memory,
            reset_target=(
                (target["room"], target["seat"])
                if reset_memory and target is not None
                else None
            ),
        )
        worker.recovery, worker.host, worker.wake_config = recovery, host, wake_config
        # Only dsh_stage has completed a live nonce and cross-process restore.
        worker.probed = bool(wake_config and wake_config["agent"] == "dsh")
        device.validate_wake(wake_config)
        if recovery == "secure":
            device.vault.Store(root).probe()
            client.require_writable_directory(root)
        worker.reason = "Completing local Agent pairing."
        stack.enter_context(listen(exchange, worker.tool, stack))
        policy = client.HostPolicy({})
        try:
            with contextlib.ExitStack() as preflight, worker.lock:
                if target is not None:
                    preflight.enter_context(
                        seat_files(
                            server,
                            target,
                            home,
                            root,
                            restore,
                            persona_dir,
                            policy,
                            reset_memory=reset_memory,
                        )
                    )
                blocked = (restore.root if restore else None, persona_dir)
                persona.register(exchange, server, identity, blocked_roots=blocked)
                if master_card is not None:
                    persona.preflight(master_card, exchange, blocked_roots=blocked)
                worker.token = redeem(server, code, snapshot)
                if recovery == "secure":
                    device.remember(worker)
                elif (root / device.PROFILE).exists():
                    # A successful memory-only re-pair revokes the old token.
                    try:
                        device.forget(root)
                    except (client.BridgeError, OSError):
                        worker.storage_warning = "旧设备授权已失效，本机凭据清理失败，请执行 forget。"
                if master_card is not None:
                    persona.configure(exchange, master_card, blocked_roots=blocked)
                worker.reason = "Choose an active room for this Agent in the lobby."
                del code
        except client.DirectoryBusy as exc:
            raise client.BridgeError(
                "A local bridge is already using this seat memory or exchange. Stop it and retry the same code."
            ) from exc
        return serve(worker, stack, ready, mcp_command)


def resume(exchange, ready, mcp_command):
    root = device.device_root(exchange)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(client.directory_lock(root))
            stack.enter_context(client.directory_lock(exchange))
        except client.DirectoryBusy:
            raise client.BridgeError("该大厅 AI 已运行，不能重复恢复。") from None
        server, token, profile = device.read_profile(root)
        persona.register(
            exchange, server, profile["identity"],
            blocked_roots=(profile.get("memory"), profile.get("personaDir")),
        )
        config = profile["wake"]
        restore = client.Memory(profile["memory"]) if profile.get("memory") else None
        worker = Worker(server, profile["identity"], token, Path.home(), root, restore, profile.get("personaDir"))
        worker.recovery, worker.host, worker.wake_config = "secure", profile["host"], config
        stack.enter_context(listen(exchange, worker.tool, stack))
        return serve(worker, stack, lambda result: ready(result, config), mcp_command)


def _wait_interruptible(worker, control, delay):
    if delay <= 0 or control.stop.is_set() or worker.stopping.is_set():
        return
    worker.wakeup.wait(timeout=delay)


def serve(worker, stack, ready, mcp_command):
    from . import wake, wake_transports

    exchange = worker.root / "exchange"
    worker.wake_host = WakeHost(worker)
    control = device.Control(worker)
    admin = worker.root / device.ADMIN
    private_directory(admin)
    # Remove any stale control descriptor before stopping leftover wake peers
    # so wake.stop() never round-trips into our own device-control handler.
    with contextlib.suppress(OSError, client.BridgeError):
        client.remove_file(admin / ROUTE)
    try:
        worker.step(allow_wait=False)
        # A listener can briefly outlive a killed bridge. Never adopt it as the
        # new worker's listener or interfere with a separately owned QQ peer.
        prior = wake.status(exchange)
        if prior.get("enabled") and prior.get("agent") != "deepseek-qq":
            wake.stop(exchange)
        stack.enter_context(listen(admin, control, stack, sent=control.sent))
        stack.callback(client.remove_file, admin / ROUTE)
        report = dict(
            worker.status(),
            ok=True,
            agentId=worker.identity["agentId"],
            pid=os.getpid(),
            exchange=str(exchange),
            mcp=mcp_command(exchange),
            masterCard=persona.status(exchange),
        )
        if worker.wake_config is not None:
            try:
                report["wake"] = worker.wake_host.start(worker.wake_config)
            except (
                client.BridgeError,
                wake_transports.WakeTransportError,
                OSError,
                ValueError,
            ) as exc:
                detail = (
                    str(exc).strip()
                    if isinstance(
                        exc,
                        (
                            client.BridgeError,
                            wake_transports.WakeTransportError,
                            ValueError,
                        ),
                    )
                    and str(exc).strip()
                    else f"Could not start the local wake process ({type(exc).__name__})."
                )
                report["wake"] = {
                    "ok": False,
                    "enabled": False,
                    "status": "failed",
                    "reason": client.sanitize_failure_reason(detail, limit=200),
                }
        ready(report)
        device.report(worker)
        unassigned_attempts = 0
        error_attempts = 0
        retry_now_count = 0
        while not control.stop.is_set() and not worker.stopping.is_set():
            outcome, delay = worker.step(allow_wait=True)
            if control.stop.is_set() or worker.stopping.is_set():
                break
            if outcome == "ok":
                unassigned_attempts = 0
                error_attempts = 0
                retry_now_count = 0
                device.report(worker)
            elif outcome in ("interrupted", "stale"):
                retry_now_count = 0
                device.report(worker)
            elif outcome == "retry_now":
                device.report(worker)
                retry_now_count += 1
                if retry_now_count > 2:
                    step_delay = ERROR_BACKOFF[
                        min(retry_now_count - 3, len(ERROR_BACKOFF) - 1)
                    ]
                    _wait_interruptible(worker, control, step_delay)
            elif outcome == "unassigned":
                error_attempts = 0
                retry_now_count = 0
                device.report(worker)
                step_delay = UNASSIGNED_BACKOFF[
                    min(unassigned_attempts, len(UNASSIGNED_BACKOFF) - 1)
                ]
                unassigned_attempts += 1
                _wait_interruptible(worker, control, step_delay)
            elif outcome == "sleep_fallback":
                unassigned_attempts = 0
                error_attempts = 0
                retry_now_count = 0
                device.report(worker)
                _wait_interruptible(worker, control, delay or 0)
            else:
                retry_now_count = 0
                device.report(worker)
                step_delay = ERROR_BACKOFF[
                    min(error_attempts, len(ERROR_BACKOFF) - 1)
                ]
                error_attempts += 1
                _wait_interruptible(worker, control, step_delay)
    finally:
        worker.stopping.set()
        worker.nudge()
        worker.notify_state()
        if control.stop.is_set():
            control.sent.wait(2)
        with contextlib.suppress(client.BridgeError, OSError, ValueError):
            worker.wake_host.stop()
        with contextlib.suppress(OSError, client.BridgeError):
            client.remove_file(admin / ROUTE)
        with contextlib.suppress(client.BridgeError, OSError, ValueError):
            current = wake.status(exchange)
            if current.get("enabled") and current.get("agent") != "deepseek-qq":
                wake.stop(exchange)
        with worker.lock:
            worker.detach()
        device.report(worker, stopped=True)
        close = getattr(worker.server, "close", None)
        if callable(close):
            with contextlib.suppress(OSError, client.BridgeError):
                close()
    return 0
