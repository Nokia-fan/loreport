"""Application-owned terminal work, action receipts and recent seat activity."""

import time
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from threading import RLock


PRESENCE_TTL = 45
AGENT_REPORT_TTL = 90
AGENT_REPLY_TTL = 3600
AGENT_MOVE_TTL = 45
SEAT_HEALTH_TTL = 1800


class RoomRuntime:
    def __init__(self, *, clock=time.time, monotonic=time.monotonic):
        self.clock = clock
        self.monotonic = monotonic
        self._lock = RLock()
        self._records = defaultdict(dict)
        self._receipts = {}
        self._presence = {}
        self._agent_reports = {}
        self._agent_replies = {}
        self._agent_moves = {}
        self._seat_health = {}
        self._next_purge = 0

    def transaction(self, *, write=False):
        return RuntimeTransaction(self, write)

    def _clear_seats(self, seats):
        """Called under the runtime lock only after SQLite has committed."""
        for bucket in (
            self._presence,
            self._seat_health,
            self._receipts,
            self._agent_moves,
        ):
            for key in list(bucket):
                if key[:2] in seats:
                    del bucket[key]

    def _forget_account(self, user_id, agent_ids, seats):
        """Called under the runtime lock only after SQLite has committed."""
        for rid, bucket in list(self._records.items()):
            for record_id, record in list(bucket.items()):
                if (record.get("actor") == user_id or record.get("admin") == user_id
                        or (rid, record.get("seat")) in seats):
                    del bucket[record_id]
            if not bucket:
                del self._records[rid]
        self._clear_seats(seats)
        for bucket in (self._agent_reports, self._agent_replies):
            for key in list(bucket):
                if key[0] in agent_ids:
                    del bucket[key]

    def _purge(self):
        now = self.monotonic()
        if now < self._next_purge:
            return
        self._next_purge = now + PRESENCE_TTL
        wall = self.clock()
        for rid, bucket in list(self._records.items()):
            for record_id, row in list(bucket.items()):
                if row["expires"] <= wall:
                    del bucket[record_id]
            if not bucket:
                del self._records[rid]
        for key, (expires, _, _) in list(self._receipts.items()):
            if expires <= wall:
                del self._receipts[key]
        for key, expires in list(self._presence.items()):
            if expires < now:
                del self._presence[key]
        for bucket in (self._agent_reports, self._agent_replies, self._agent_moves, self._seat_health):
            for key, value in list(bucket.items()):
                if value[0] <= now:
                    del bucket[key]


class RuntimeTransaction:
    def __init__(self, runtime, write):
        self._runtime = runtime
        self._write = write
        self._locked = False
        self._records = defaultdict(dict)
        self._receipts = {}
        self._presence = {}
        self._agent_reports = {}
        self._agent_replies = {}
        self._agent_moves = {}
        self._seat_health = {}
        self._cleared_seats = set()
        self._forgotten = []

    def clear_seat(self, rid, sid, *, keep_receipt_for=None):
        self._require_write()
        pair = (rid, sid)
        with self._private_guard():
            # Rotation can retain live receipts. Stage them with their original
            # expiry, respecting any earlier writes or full clear in this transaction.
            if keep_receipt_for is not None and pair not in self._cleared_seats:
                for key, receipt in self._runtime._receipts.items():
                    if key[:2] == pair:
                        self._receipts.setdefault(key, receipt)
            for key, (_, _, result) in list(self._receipts.items()):
                if key[:2] != pair:
                    continue
                if keep_receipt_for is not None:
                    record = self._record(rid, result["id"])
                    if record and keep_receipt_for(record):
                        continue
                del self._receipts[key]
            self._cleared_seats.add(pair)
            self._presence.pop(pair, None)
            self._seat_health.pop(pair, None)
            for key in list(self._agent_moves):
                if key[:2] == pair:
                    del self._agent_moves[key]

    def forget_account(self, user_id, agent_ids, seats):
        self._require_write()
        with self._private_guard():
            self._forgotten.append((user_id, agent_ids, seats))

    @contextmanager
    def _private_guard(self):
        runtime = self._runtime
        if self._write:
            # A following writer can acquire SQLite immediately after commit.
            # Keep it from reading the relay until the current writer publishes.
            if not self._locked:
                runtime._lock.acquire()
                self._locked = True
            runtime._purge()
            yield
        else:
            with runtime._lock:
                runtime._purge()
                yield

    def _require_write(self):
        if not self._write:
            raise RuntimeError("Terminal writes require a write transaction")

    def expires(self, ttl):
        return self._runtime.clock() + ttl

    def _record(self, rid, record_id):
        pending = self._records.get(rid, {})
        record = pending.get(record_id)
        if record is None:
            record = self._runtime._records.get(rid, {}).get(record_id)
        if record is not None and record["expires"] > self._runtime.clock():
            return record
        return None

    def record(self, rid, record_id):
        with self._private_guard():
            return deepcopy(self._record(rid, record_id))

    def records(self, rid):
        with self._private_guard():
            records = {
                **self._runtime._records.get(rid, {}),
                **self._records.get(rid, {}),
            }
            now = self._runtime.clock()
            return {
                record_id: deepcopy(record)
                for record_id, record in records.items()
                if record["expires"] > now
            }

    def add_record(self, rid, record):
        self._require_write()
        with self._private_guard():
            self._records[rid][record["id"]] = deepcopy(record)

    def update_record(self, rid, record_id, **changes):
        self._require_write()
        with self._private_guard():
            record = self._record(rid, record_id)
            if record:
                self._records[rid][record_id] = {**record, **changes}

    def receipt(self, rid, sid, client_id):
        with self._private_guard():
            key = (rid, sid, client_id)
            if key in self._receipts:
                receipt = self._receipts[key]
            elif (rid, sid) in self._cleared_seats:
                receipt = None
            else:
                receipt = self._runtime._receipts.get(key)
            if receipt:
                expires, signature, result = receipt
                if expires > self._runtime.clock():
                    return signature, deepcopy(result)
        return None

    def save_receipt(self, rid, sid, client_id, signature, result):
        self._require_write()
        with self._private_guard():
            record = self._record(rid, result["id"])
            if record:
                self._receipts[(rid, sid, client_id)] = (
                    record["expires"],
                    signature,
                    deepcopy(result),
                )

    def seen(self, rid, sid):
        key = (rid, sid)
        self._presence[key] = self._runtime.monotonic() + PRESENCE_TTL

    def recently_seen(self, rid, sid):
        key = (rid, sid)
        runtime = self._runtime
        with runtime._lock:
            runtime._purge()
            pending = self._presence.get(key)
            stored = None if key in self._cleared_seats else runtime._presence.get(key)
            expires = max((v for v in (pending, stored) if v is not None), default=None)
            return expires is not None and expires >= runtime.monotonic()

    def _agent_value(self, pending, stored, key):
        with self._private_guard():
            value = pending.get(key) or stored.get(key)
            if value and value[0] > self._runtime.monotonic():
                return deepcopy(value[1])
        return None

    def agent_report(self, key):
        return self._agent_value(self._agent_reports, self._runtime._agent_reports, key)

    def save_agent_report(self, key, bridge, wake):
        self._require_write()
        with self._private_guard():
            self._agent_reports[key] = (
                self._runtime.monotonic() + AGENT_REPORT_TTL,
                {"bridge": {**bridge, "lastSeenAt": int(self._runtime.clock() * 1000)},
                 "wake": dict(wake)},
            )

    def agent_reply(self, key):
        return self._agent_value(self._agent_replies, self._runtime._agent_replies, key)

    def save_agent_reply(self, key, result, *, draft=None):
        self._require_write()
        with self._private_guard():
            self._agent_replies[key] = (
                self._runtime.monotonic() + AGENT_REPLY_TTL,
                {"result": result, "at": int(self._runtime.clock() * 1000), "draft": draft},
            )

    def start_agent_move(self, key, generation, *, deadline=None):
        self._require_write()
        with self._private_guard():
            if deadline is None:
                deadline = self._runtime.monotonic() + AGENT_MOVE_TTL
            self._agent_moves[key] = (deadline, generation, None)

    def _agent_move(self, key):
        if key in self._agent_moves:
            return self._agent_moves[key]
        if key[:2] in self._cleared_seats:
            return 0, None, None
        return self._runtime._agent_moves.get(key, (0, None, None))

    def agent_move_deadline(self, key, generation):
        with self._private_guard():
            deadline, original_generation, _ = self._agent_move(key)
            if original_generation == generation and deadline > self._runtime.monotonic():
                return deadline
            return None

    @staticmethod
    def _current_move_mention(mention, access_revision):
        return mention is not None and (
            access_revision is None
            or not mention[0]["channel"].startswith("dm/")
            or mention[1] == access_revision
        )

    def agent_move(self, key, *, access_revision=None):
        with self._private_guard():
            deadline, _, mention = self._agent_move(key)
            remaining = max(0, int((deadline - self._runtime.monotonic()) * 1000))
            return remaining, self._current_move_mention(mention, access_revision)

    def queue_move_mention(self, key, job, access_revision):
        self._require_write()
        with self._private_guard():
            deadline, generation, mention = self._agent_move(key)
            remaining = int((deadline - self._runtime.monotonic()) * 1000)
            if remaining > 0 and not self._current_move_mention(mention, access_revision):
                event = job["event"]
                # Keep a reference to the version in the timeline. Entering the
                # room rechecks the author's and recipient's current access.
                job = {name: value for name, value in job.items() if name not in ("text", "event")}
                job["event"] = {key: event[key] for key in ("id", "version", "seat")}
                self._agent_moves[key] = (deadline, generation, (job, access_revision))
                return remaining
            return 0

    def finish_agent_move(self, key):
        self._require_write()
        with self._private_guard():
            deadline, generation, mention = self._agent_move(key)
            if deadline > self._runtime.monotonic():
                self._agent_moves[key] = (0, generation, None)
                if mention is not None:
                    return generation, deepcopy(mention)

    def cancel_move_mentions(self, rid, *, event_id=None, sender_id=None, can_send=None):
        self._require_write()
        with self._private_guard():
            now = self._runtime.monotonic()
            for key in self._agent_moves.keys() | self._runtime._agent_moves.keys():
                if key[0] != rid:
                    continue
                deadline, generation, mention = self._agent_move(key)
                if deadline <= now or mention is None:
                    continue
                job = mention[0]
                event = job["event"]
                if (
                    (event_id is None or event["id"] == event_id)
                    and (sender_id is None or event["seat"] == sender_id)
                    and (can_send is None or not can_send(job["channel"]))
                ):
                    self._agent_moves[key] = (deadline, generation, None)

    def seat_health(self, rid, sid):
        key = (rid, sid)
        with self._private_guard():
            if key in self._seat_health:
                value = self._seat_health[key]
            elif key in self._cleared_seats:
                value = None
            else:
                value = self._runtime._seat_health.get(key)
            if value and value[0] > self._runtime.monotonic():
                return deepcopy(value[1])
        return None

    def save_seat_health(self, rid, sid, state, *, reason="", stage=None):
        self._require_write()
        payload = {"state": state, "at": int(self._runtime.clock() * 1000)}
        if reason:
            payload["reason"] = reason
        if stage:
            payload["stage"] = stage
        with self._private_guard():
            self._seat_health[(rid, sid)] = (
                self._runtime.monotonic() + SEAT_HEALTH_TTL,
                payload,
            )

    def commit(self):
        if not (
            self._records
            or self._receipts
            or self._presence
            or self._agent_reports
            or self._agent_replies
            or self._agent_moves
            or self._seat_health
            or self._cleared_seats
            or self._forgotten
        ):
            return
        runtime = self._runtime
        with runtime._lock:
            runtime._purge()
            if self._cleared_seats:
                runtime._clear_seats(self._cleared_seats)
            for rid, records in self._records.items():
                runtime._records[rid].update(records)
            runtime._receipts.update(self._receipts)
            runtime._agent_reports.update(self._agent_reports)
            runtime._agent_replies.update(self._agent_replies)
            for key, move in self._agent_moves.items():
                if move[0]:
                    runtime._agent_moves[key] = move
                else:
                    runtime._agent_moves.pop(key, None)
            runtime._seat_health.update(self._seat_health)
            for key, expires in self._presence.items():
                runtime._presence[key] = max(expires, runtime._presence.get(key, -1))
            for removal in self._forgotten:
                runtime._forget_account(*removal)

    def close(self):
        self._records.clear()
        self._receipts.clear()
        self._presence.clear()
        self._agent_reports.clear()
        self._agent_replies.clear()
        self._agent_moves.clear()
        self._seat_health.clear()
        self._cleared_seats.clear()
        self._forgotten.clear()
        if self._locked:
            self._locked = False
            self._runtime._lock.release()
