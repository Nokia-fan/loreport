"""Transactional account and room records."""

import base64
import copy
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, MutableMapping
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from typing import Protocol


def uid():
    return secrets.token_hex(12)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value):
    if isinstance(value, _RoomState):
        value = dict(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "byoh.sqlite3"
DEFAULT_SITE_NAME = "幕间"
ACTIVE_ACCOUNT = "disabled=0 AND reset_required=0"
BUSY_TIMEOUT = 12
READ_POOL_SIZE = 16
SCHEMA_VERSION = 5
_SECTION_BITS = {"game": 1, "scenes": 2, "modules": 4}
_MISSING = object()
_LOG = logging.getLogger(__name__)


class RoomTransaction(Protocol):
    """Room operations on the same transaction as the relational catalogue queries."""

    def load_room(self, rid: str) -> MutableMapping: ...

    def insert_room(self, room: MutableMapping, invite: str) -> None: ...

    def save_room(self, room: MutableMapping, *, notify: bool = True) -> None: ...

    def refresh_avatar_rooms(self, subject: str, *, agent: bool = False) -> None: ...

    def event_rows(
        self,
        rid: str,
        since: int | None = None,
        through: int | None = None,
        start_id: int = 0,
    ) -> Iterable: ...

    def after_commit(self, callback: Callable[[], None]) -> None: ...


def load_room(con: RoomTransaction, rid):
    """Load a detached room working copy within the active transaction."""
    return con.load_room(rid)


def insert_room(con: RoomTransaction, room, invite):
    con.insert_room(room, invite)


def save(con: RoomTransaction, room, *, notify=True):
    con.save_room(room, notify=notify)


def after_commit(con: RoomTransaction, callback):
    """Run a zero-argument callback after durable commit and runtime publication."""
    con.after_commit(callback)


def cached_campaign_projection(con, room, seat, build):
    """Let a store reuse an authorized game and scene projection, when supported."""
    cache_projection = getattr(con, "cached_campaign_projection", None)
    return build() if cache_projection is None else cache_projection(room, seat, build)


def account_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48:
        raise ValueError("账户名长度无效")
    return name.strip()


def password_hash(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=67108864
    )


def new_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        raise ValueError("口令长度应为 8 至 256 个字符")
    salt = os.urandom(16)
    return salt, password_hash(password, salt)


def public_user(row):
    role = row["site_role"]
    result = {
        "id": row["id"],
        "name": row["name"],
        "siteRole": role,
        "isAdmin": role == "admin",
    }
    if "avatar_id" in row.keys():
        aid = row["avatar_id"] or None
        result["avatar"] = f"/api/avatars/{aid}" if aid else None
        result["avatarId"] = aid
    return result


def active_user(con, user_id):
    return (
        con.execute(
            "SELECT 1 FROM users WHERE id=? AND " + ACTIVE_ACCOUNT, (user_id,)
        ).fetchone()
        is not None
    )


def platform_settings(con):
    row = con.execute(
        "SELECT site_name,registrations_open FROM platform_settings WHERE id=1"
    ).fetchone()
    return {
        "siteName": row["site_name"],
        "registrationsOpen": bool(row["registrations_open"]),
    }


def audit(con, actor, action, target_type, target_id, details=None):
    con.execute(
        """INSERT INTO admin_audit
           (at,actor_id,actor,action,target_type,target_id,details)
           VALUES(?,?,?,?,?,?,?)""",
        (
            int(time.time() * 1000),
            actor.get("id"),
            actor["name"],
            action,
            target_type,
            target_id,
            encode(details or {}),
        ),
    )


class _SnapshotCache:
    """Keep bounded JSON snapshots private to the repository."""

    def __init__(self, max_entries, max_weight):
        self._entries = OrderedDict()
        self._lock = threading.Lock()
        self._weight = 0
        self._max_entries = max_entries
        self._max_weight = max_weight

    def get(self, key):
        with self._lock:
            record = self._entries.get(key)
            if record is None:
                return _MISSING
            self._entries.move_to_end(key)
            return record[0]

    def put(self, key, value, weight):
        # Weight approximates the input size without encoding a second string.
        if weight > self._max_weight:
            return
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing:
                self._weight -= existing[1]
            self._entries[key] = (value, weight)
            self._weight += weight
            while (
                len(self._entries) > self._max_entries
                or self._weight > self._max_weight
            ):
                _, record = self._entries.popitem(last=False)
                self._weight -= record[1]


class _Transaction:
    """One checkout with its own snapshot and commit hooks."""

    def __init__(self, connection, database, runtime, write):
        self._connection = connection
        self._database = database
        self.runtime = runtime
        self._write = write
        self._mutated_rooms = set()
        self._notifications = {}
        self._callbacks = []

    def execute(self, sql, parameters=()):
        if self._connection is None:
            raise RuntimeError("storage transaction has ended")
        return self._connection.execute(sql, parameters)

    def executemany(self, sql, parameters):
        if self._connection is None:
            raise RuntimeError("storage transaction has ended")
        return self._connection.executemany(sql, parameters)

    def iterdump(self):
        if self._connection is None:
            raise RuntimeError("storage transaction has ended")
        return self._connection.iterdump()

    def load_room(self, rid):
        return _load_sqlite_room(self, rid)

    def insert_room(self, room, invite):
        _insert_sqlite_room(self, room, invite)

    def save_room(self, room, *, notify=True):
        _save_sqlite_room(self, room, notify=notify)

    def event_rows(self, rid, since=None, through=None, start_id=0):
        sql = "SELECT id,body FROM events"
        if since is not None:
            sql += " INDEXED BY events_revision"
        sql += " WHERE room=? AND id>?"
        # An edit increases the revision so catch-up can replace a stale event.
        parameters = [rid, start_id]
        if since is not None:
            sql += " AND revision>?"
            parameters.append(since)
        if through is not None:
            sql += " AND revision<=?"
            parameters.append(through)
        return self.execute(sql + " ORDER BY id", parameters)

    def after_commit(self, callback):
        if self._connection is None:
            raise RuntimeError("storage transaction has ended")
        self._callbacks.append(callback)

    def cached_campaign_projection(self, room, seat, build):
        return _cached_sqlite_campaign_projection(self, room, seat, build)

    def _cache_get(self, cache, key):
        if key[0] in self._mutated_rooms:
            return _MISSING
        return cache.get(key)

    def _cache_put(self, cache, key, value, weight):
        if key[0] not in self._mutated_rooms:
            cache.put(key, value, weight)

    def _room_changed(self, rid, revision, notify=True):
        self._mutated_rooms.add(rid)
        if notify:
            self._notifications[rid] = max(revision, self._notifications.get(rid, 0))

    def refresh_avatar_rooms(self, subject, *, agent=False):
        """Wake open room views without changing activity order or campaign data."""
        lookup = "SELECT room FROM agent_seats WHERE agent=?" if agent else (
            "SELECT room FROM members WHERE user=?"
        )
        for row in self.execute(
            f"UPDATE rooms SET revision=revision+1 WHERE id IN ({lookup}) RETURNING id,revision",
            (subject,),
        ):
            self._room_changed(row["id"], row["revision"])


class Database:
    """SQLite unit-of-work factory. The server owns and closes its connection pool."""

    def __init__(self, path=DEFAULT_DB, *, pool_size=0, existing_only=False):
        self.path = Path(path).resolve()
        self._existing_only = existing_only
        if not existing_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._pool_size = pool_size
        self._pool_lock = threading.Lock()
        self._writer_lock = threading.Lock()
        self._readers = []
        self._writer = None
        self._closed = False
        self._runtime = None
        self._room_listeners = []
        self._rooms = _SnapshotCache(96, 16 * 1024 * 1024)
        self._sections = _SnapshotCache(144, 64 * 1024 * 1024)
        self._campaign_views = _SnapshotCache(192, 48 * 1024 * 1024)
        try:
            if existing_only:
                # A destructive command's preview must neither create a site
                # nor migrate one merely because an operator supplied a path.
                with self.transaction() as con:
                    if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                        raise ValueError("数据库版本不匹配，请核对路径并先通过正常启动流程升级")
            else:
                self._enable_wal()
                self._initialize()
        except BaseException:
            self.close()
            raise

    def _initialize(self):
        with self.transaction(True) as con:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if not 0 <= version < SCHEMA_VERSION:
                raise RuntimeError(f"unsupported storage schema version: {version}")
            if version == 0:
                schema = """
                CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB);
                CREATE TABLE IF NOT EXISTS sessions(key TEXT PRIMARY KEY,user TEXT,expires INTEGER);
                CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY,invite TEXT UNIQUE,revision INTEGER,updated INTEGER,body TEXT);
                CREATE TABLE IF NOT EXISTS members(room TEXT,user TEXT,seat TEXT,PRIMARY KEY(room,user));
                CREATE INDEX IF NOT EXISTS members_user ON members(user);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,room TEXT,body TEXT);
                CREATE INDEX IF NOT EXISTS events_room ON events(room,id);
                CREATE TABLE IF NOT EXISTS corrections(event INTEGER,version INTEGER,body TEXT,PRIMARY KEY(event,version));
                CREATE TABLE IF NOT EXISTS keys(key TEXT PRIMARY KEY, room TEXT, seat TEXT, type TEXT, expires INTEGER);
                CREATE INDEX IF NOT EXISTS keys_seat ON keys(room,seat,type);
                CREATE TABLE IF NOT EXISTS agent_accounts(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, persona TEXT NOT NULL,
                    active_room TEXT, generation INTEGER NOT NULL DEFAULT 0, token_hash TEXT UNIQUE
                );
                CREATE INDEX IF NOT EXISTS agent_accounts_owner ON agent_accounts(owner);
                CREATE INDEX IF NOT EXISTS agent_accounts_room ON agent_accounts(active_room);
                CREATE TABLE IF NOT EXISTS agent_seats(
                    agent TEXT NOT NULL, room TEXT NOT NULL, seat TEXT NOT NULL,
                    PRIMARY KEY(agent,room), UNIQUE(room,seat)
                );
                CREATE TABLE IF NOT EXISTS agent_creations(
                    owner TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL, agent TEXT NOT NULL,
                    PRIMARY KEY(owner,request_id)
                );
                CREATE TABLE IF NOT EXISTS agent_pairs(
                    agent TEXT NOT NULL, request_id TEXT NOT NULL, code_hash TEXT UNIQUE, expires INTEGER NOT NULL,
                    PRIMARY KEY(agent,request_id)
                );
                CREATE TABLE IF NOT EXISTS audio_assets(room TEXT,key TEXT,mime TEXT,body BLOB, PRIMARY KEY(room,key));
                CREATE TABLE IF NOT EXISTS map_assets(room TEXT,key TEXT,body BLOB, PRIMARY KEY(room,key));
                CREATE TABLE IF NOT EXISTS receipts(room TEXT,seat TEXT,client_id TEXT,signature TEXT,result TEXT,
                    PRIMARY KEY(room,seat,client_id));
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user);
                CREATE TABLE IF NOT EXISTS platform_settings(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    site_name TEXT NOT NULL,
                    registrations_open INTEGER NOT NULL CHECK(registrations_open IN (0,1))
                );
                CREATE TABLE IF NOT EXISTS site_archives(room TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS admin_audit(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
                    actor_id TEXT, actor TEXT NOT NULL, action TEXT NOT NULL,
                    target_type TEXT NOT NULL, target_id TEXT NOT NULL, details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS password_resets(
                    user_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                    expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_issuances(
                    actor_id TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL,
                    PRIMARY KEY(actor_id,request_id)
                );
                """
                for statement in schema.strip().rstrip(";").split(";"):
                    con.execute(statement)
                columns = {c["name"] for c in con.execute("PRAGMA table_info(users)")}
                definitions = {
                    "site_role": "TEXT NOT NULL DEFAULT 'member' CHECK(site_role IN ('member','admin'))",
                    "disabled": "INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1))",
                    "reset_required": "INTEGER NOT NULL DEFAULT 0 CHECK(reset_required IN (0,1))",
                }
                for name, definition in definitions.items():
                    if name not in columns:
                        con.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
                con.execute(
                    "INSERT OR IGNORE INTO platform_settings VALUES(1,?,1)",
                    (DEFAULT_SITE_NAME,),
                )
                _migrate_rooms(con)
            if version < 2:
                _migrate_v2(con)
            if version < 3:
                _migrate_v3(con)
            if version < 4:
                con.execute("""CREATE TABLE IF NOT EXISTS helper_grants(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, room TEXT NOT NULL,
                    seat TEXT NOT NULL, name TEXT NOT NULL, reads TEXT NOT NULL,
                    actions TEXT NOT NULL, code_hash TEXT UNIQUE, token_hash TEXT UNIQUE,
                    expires INTEGER NOT NULL)""")
                con.execute("CREATE INDEX IF NOT EXISTS helper_owner ON helper_grants(owner)")
                con.execute("""CREATE TRIGGER IF NOT EXISTS helper_leave AFTER DELETE ON members
                    BEGIN DELETE FROM helper_grants WHERE room=OLD.room AND seat=OLD.seat;
                    END""")
            if version < 5:
                con.execute("""CREATE TABLE IF NOT EXISTS campaign_documents(
                    room TEXT NOT NULL, id TEXT NOT NULL, path TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'other', summary TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0, current INTEGER NOT NULL DEFAULT 0,
                    size INTEGER NOT NULL, chars INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(room,id), UNIQUE(room,path))""")
                con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS campaign_current
                               ON campaign_documents(room) WHERE current=1""")
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _enable_wal(self):
        deadline = time.monotonic() + BUSY_TIMEOUT
        with closing(
            sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
        ) as con:
            while True:
                try:
                    con.execute("PRAGMA journal_mode=WAL").fetchone()
                    return
                except sqlite3.OperationalError as exc:
                    # SQLite may bypass its busy handler during a journal-mode switch.
                    if (
                        exc.sqlite_errorcode
                        not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(0.05)

    def bind_runtime(self, runtime):
        with self._pool_lock:
            if self._closed:
                raise RuntimeError("storage is closed")
            if self._runtime is not None and self._runtime is not runtime:
                raise RuntimeError("storage already has a different room runtime")
            self._runtime = runtime

    def add_room_listener(self, callback):
        """Listen for committed room revision changes as callback(room, revision)."""
        with self._pool_lock:
            if self._closed:
                raise RuntimeError("storage is closed")
            if callback not in self._room_listeners:
                self._room_listeners.append(callback)

    def _checkout(self, write):
        with self._pool_lock:
            if self._closed:
                raise RuntimeError("storage is closed")
            if write:
                con, self._writer = self._writer, None
            else:
                con = self._readers.pop() if self._readers else None
        if con is None:
            target = self.path
            if self._existing_only:
                target = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
            con = sqlite3.connect(
                target,
                uri=self._existing_only,
                timeout=BUSY_TIMEOUT,
                isolation_level=None,
                check_same_thread=False,
            )
            con.row_factory = sqlite3.Row
            if not write:
                con.execute("PRAGMA query_only=ON")
        return con

    def _release(self, con, write, reusable):
        with self._pool_lock:
            if reusable and not self._closed and self._pool_size:
                if write:
                    self._writer = con
                    return
                if len(self._readers) < self._pool_size:
                    self._readers.append(con)
                    return
        con.close()

    def close(self):
        """Close idle connections and discard remaining checkouts on return."""
        with self._pool_lock:
            self._closed = True
            connections, self._readers = self._readers, []
            if self._writer is not None:
                connections.append(self._writer)
                self._writer = None
            self._room_listeners.clear()
        for con in connections:
            con.close()

    @contextmanager
    def transaction(self, write=False, *, runtime=None):
        guard = self._writer_lock if write and self._pool_size else nullcontext()
        bound_runtime = self._runtime
        if runtime is None:
            runtime = bound_runtime
        elif bound_runtime is not None and bound_runtime is not runtime:
            raise RuntimeError("storage already has a different room runtime")
        with guard:
            connection = self._checkout(write)
            runtime_tx = tx = None
            reusable = False
            try:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if runtime is not None:
                    runtime_tx = runtime.transaction(write=write)
                tx = _Transaction(connection, self, runtime_tx, write)
                yield tx
                connection.commit()
                if runtime_tx is not None:
                    runtime_tx.commit()
                reusable = True
            except BaseException:
                connection.rollback()
                reusable = True
                raise
            finally:
                try:
                    if runtime_tx is not None:
                        runtime_tx.close()
                finally:
                    if tx is not None:
                        tx._connection = None
                    self._release(connection, write, reusable)
        for callback in tx._callbacks:
            _publish(callback)
        for rid, revision in tx._notifications.items():
            for listener in tuple(self._room_listeners):
                _publish(listener, rid, revision)

    @staticmethod
    def session(con, user):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        con.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        con.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (digest(token), user, now + 30 * 86400),
        )
        return token

    def authenticate(self, name, password, register):
        name = account_name(name)
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise ValueError("账户名或口令长度无效")
        if register:
            salt, phash = new_password(password)
            user = uid()
            with self.transaction(True) as con:
                if not platform_settings(con)["registrationsOpen"]:
                    raise PermissionError("当前已关闭自助注册")
                try:
                    row = con.execute(
                        """INSERT INTO users(id,name,salt,password) VALUES(?,?,?,?)
                           RETURNING id,name,site_role""",
                        (user, name, salt, phash),
                    ).fetchone()
                except sqlite3.IntegrityError as exc:
                    raise ValueError("该账户名已被使用") from exc
                return self.session(con, user), public_user(row)
        with self.transaction() as con:
            row = con.execute(
                "SELECT id,salt,password FROM users WHERE name=?", (name,)
            ).fetchone()
        phash = password_hash(password, row["salt"] if row else bytes(16))
        if not row or not secrets.compare_digest(row["password"], phash):
            raise PermissionError("账户名或口令不正确")
        with self.transaction(True) as con:
            # Reset or disable may have committed while scrypt was running.
            current = con.execute(
                "SELECT id,name,site_role FROM users WHERE id=? AND salt=? AND password=? AND "
                + ACTIVE_ACCOUNT,
                (row["id"], row["salt"], phash),
            ).fetchone()
            if current is None:
                raise PermissionError("账户名或口令不正确")
            return self.session(con, current["id"]), public_user(current)

    def consume_password_reset(self, token, password):
        invalid = "重置码无效或已过期"
        if (
            not isinstance(token, str)
            or re.fullmatch("[a-zA-Z0-9_-]{43}", token) is None
        ):
            raise PermissionError(invalid)
        key = digest(token)
        query = """
            SELECT u.id,u.name FROM password_resets p
            JOIN users u ON u.id=p.user_id
            WHERE p.token_hash=? AND p.expires>? AND u.disabled=0
              AND u.reset_required=1 AND u.site_role='member'
        """
        with self.transaction() as con:
            if con.execute(query, (key, int(time.time()))).fetchone() is None:
                raise PermissionError(invalid)
        salt, phash = new_password(password)
        with self.transaction(True) as con:
            row = con.execute(query, (key, int(time.time()))).fetchone()
            if row is None:
                raise PermissionError(invalid)
            con.execute(
                "UPDATE users SET salt=?,password=?,reset_required=0 WHERE id=?",
                (salt, phash, row["id"]),
            )
            con.execute("DELETE FROM password_resets WHERE user_id=?", (row["id"],))
            audit(con, dict(row), "user.password_changed", "user", row["id"])


def _publish(callback, *arguments):
    try:
        callback(*arguments)
    except Exception:
        # A notification failure cannot undo a successful transaction.
        _LOG.exception("post-commit storage notification failed")


def _game_summary(value):
    from game import hot_summary

    return hot_summary(value if isinstance(value, dict) else {})


def _module_aliases(modules):
    if not isinstance(modules, dict):
        return []
    return [
        entry["name"]
        for entry in modules.values()
        if isinstance(entry, dict) and entry.get("kind") in ("npc", "monster")
    ]


def _hot_values(room):
    return {
        key: value
        for key, value in room.items()
        if key != "revision" and key not in _SECTION_BITS
    }


def _seat_rows(room):
    return {
        sid: tuple(
            seat.get(field)
            for field in ("name", "kind", "owner", "admin", "agentId", "role")
        )
        for sid, seat in room.get("seats", {}).items()
    }


def _room_columns(room, seats, sections, combat, aliases):
    return (
        encode(room),
        room.get("name"),
        room.get("kind") or "campaign",
        room.get("owner"),
        int(bool(room.get("archived"))),
        len(seats),
        sections,
        encode(combat),
        encode(aliases),
    )


def _update_seats(con, rid, before, after):
    removed = before.keys() - after.keys()
    if removed:
        con.executemany(
            "DELETE FROM room_seats WHERE room=? AND seat=?",
            ((rid, sid) for sid in removed),
        )
    changed = [(rid, sid, *row) for sid, row in after.items() if before.get(sid) != row]
    if changed:
        con.executemany(
            """INSERT INTO room_seats(room,seat,name,kind,owner,admin,agent_id,role)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(room,seat) DO UPDATE SET
                 name=excluded.name, kind=excluded.kind, owner=excluded.owner,
                 admin=excluded.admin, agent_id=excluded.agent_id, role=excluded.role""",
            changed,
        )


def _migrate_rooms(con):
    """Convert the historic room body and backfill indices in the startup transaction."""
    for definition in (
        "name TEXT",
        "kind TEXT NOT NULL DEFAULT 'campaign'",
        "owner TEXT",
        "archived INTEGER NOT NULL DEFAULT 0",
        "seat_count INTEGER NOT NULL DEFAULT 0",
        "sections INTEGER NOT NULL DEFAULT 0",
        "combat TEXT NOT NULL DEFAULT '{}'",
        "npc_aliases TEXT NOT NULL DEFAULT '[]'",
    ):
        con.execute("ALTER TABLE rooms ADD COLUMN " + definition)
    con.execute(
        """CREATE TABLE room_sections(
             room TEXT NOT NULL, section TEXT NOT NULL, revision INTEGER NOT NULL,
             body TEXT NOT NULL, PRIMARY KEY(room, section)
           )"""
    )
    con.execute(
        """CREATE TABLE room_seats(
             room TEXT NOT NULL, seat TEXT NOT NULL, name TEXT, kind TEXT,
             owner TEXT, admin TEXT, agent_id TEXT, role TEXT,
             PRIMARY KEY(room, seat)
           )"""
    )
    # Iterate the immutable room IDs while changing columns in each row.
    for row in con.execute("SELECT id FROM rooms ORDER BY id"):
        rid = row["id"]
        record = con.execute(
            "SELECT body,revision FROM rooms WHERE id=?", (rid,)
        ).fetchone()
        try:
            original = json.loads(record["body"])
            if not isinstance(original, dict):
                raise ValueError("room body must be a JSON object")
            seats = _seat_rows(original)
            sections = _section_mask(original)
            combat = _game_summary(original.get("game"))
            aliases = _module_aliases(original.get("modules"))
            con.execute(
                """UPDATE rooms SET body=?,name=?,kind=?,owner=?,archived=?,seat_count=?,
                                    sections=?,combat=?,npc_aliases=? WHERE id=?""",
                (
                    *_room_columns(
                        _hot_values(original), seats, sections, combat, aliases
                    ),
                    rid,
                ),
            )
            for name in _SECTION_BITS:
                if name in original:
                    con.execute(
                        "INSERT INTO room_sections(room,section,revision,body) VALUES(?,?,?,?)",
                        (rid, name, record["revision"], encode(original[name])),
                    )
            _update_seats(con, rid, {}, seats)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                f"cannot migrate room {rid}: invalid legacy state"
            ) from exc
    con.execute("CREATE INDEX rooms_updated ON rooms(updated DESC,id)")
    con.execute("CREATE INDEX room_seats_owner ON room_seats(owner,kind,admin,room)")
    con.execute("CREATE INDEX room_seats_admin ON room_seats(admin,room)")
    con.execute("DROP INDEX IF EXISTS events_revision")
    con.execute("ALTER TABLE events ADD COLUMN revision INTEGER")
    con.execute("UPDATE events SET revision=json_extract(body,'$.revision')")
    con.execute("CREATE INDEX events_revision ON events(room,revision,id)")


def _migrate_v2(con):
    """Add owner-scoped personal character library tables."""
    con.execute(
        """CREATE TABLE IF NOT EXISTS character_cards(
             id TEXT PRIMARY KEY,
             owner TEXT NOT NULL,
             name TEXT NOT NULL DEFAULT '',
             ruleset TEXT NOT NULL DEFAULT 'custom' CHECK(ruleset IN ('coc','dnd','custom')),
             rule TEXT NOT NULL DEFAULT '',
             status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','ready')),
             appearance TEXT NOT NULL DEFAULT '',
             core TEXT NOT NULL DEFAULT '{}',
             archive TEXT NOT NULL DEFAULT '{}',
             resource_keys TEXT NOT NULL DEFAULT '{}',
             raw_text TEXT NOT NULL DEFAULT '',
             version INTEGER NOT NULL DEFAULT 1,
             created_at INTEGER NOT NULL,
             updated_at INTEGER NOT NULL
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS character_cards_owner_updated
           ON character_cards(owner,updated_at DESC,id)"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS character_card_creations(
             owner TEXT NOT NULL,
             request_id TEXT NOT NULL,
             signature TEXT NOT NULL,
             card_id TEXT NOT NULL,
             PRIMARY KEY(owner,request_id)
           )"""
    )


def _migrate_v3(con):
    """Add chat image attachments, avatars, and per-campaign desktop backgrounds."""
    # Older hot summaries do not include NPCs or the proxy card. Refresh
    # derived data only, without touching events, revisions or cold sections.
    for row in con.execute("SELECT room,body FROM room_sections WHERE section='game'"):
        summary = _game_summary(json.loads(row["body"]))
        con.execute("UPDATE rooms SET combat=? WHERE id=?", (encode(summary), row["room"]))
    for table in ("users", "agent_accounts"):
        columns = {c["name"] for c in con.execute(f"PRAGMA table_info({table})")}
        if "avatar_id" not in columns:
            con.execute(f"ALTER TABLE {table} ADD COLUMN avatar_id TEXT")
    con.execute(
        """CREATE TABLE IF NOT EXISTS room_attachments(
             id TEXT PRIMARY KEY,
             room TEXT NOT NULL,
             event_id INTEGER,
             ord INTEGER NOT NULL DEFAULT 0,
             uploader_seat TEXT NOT NULL,
             uploader_user TEXT NOT NULL,
             request_id TEXT,
             filename TEXT NOT NULL DEFAULT '',
             mime TEXT NOT NULL,
             width INTEGER NOT NULL,
             height INTEGER NOT NULL,
             size INTEGER NOT NULL,
             sha256 TEXT NOT NULL,
             body BLOB NOT NULL,
             thumb_mime TEXT NOT NULL,
             thumb_body BLOB NOT NULL,
             created_at INTEGER NOT NULL
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS room_attachments_event
           ON room_attachments(room,event_id,ord)"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS room_attachments_staged
           ON room_attachments(room,uploader_seat,created_at)
           WHERE event_id IS NULL"""
    )
    con.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS room_attachments_req
           ON room_attachments(room,uploader_seat,request_id)
           WHERE request_id IS NOT NULL"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS avatar_assets(
             id TEXT PRIMARY KEY,
             owner_user TEXT NOT NULL DEFAULT '',
             scope TEXT NOT NULL CHECK(scope IN ('user','agent','npc')),
             scope_room TEXT,
             mime TEXT NOT NULL,
             width INTEGER NOT NULL,
             height INTEGER NOT NULL,
             size INTEGER NOT NULL,
             sha256 TEXT NOT NULL,
             body BLOB NOT NULL,
             created_at INTEGER NOT NULL
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS avatar_assets_owner
           ON avatar_assets(owner_user,scope)"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS avatar_assets_room
           ON avatar_assets(scope_room)
           WHERE scope_room IS NOT NULL"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS room_avatar_refs(
             room TEXT NOT NULL,
             avatar_id TEXT NOT NULL,
             exposed INTEGER NOT NULL DEFAULT 1 CHECK(exposed IN (0,1)),
             PRIMARY KEY(room,avatar_id)
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS room_avatar_refs_avatar
           ON room_avatar_refs(avatar_id)"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS background_assets(
             id TEXT PRIMARY KEY,
             room TEXT NOT NULL,
             owner_user TEXT NOT NULL DEFAULT '',
             mime TEXT NOT NULL,
             width INTEGER NOT NULL,
             height INTEGER NOT NULL,
             size INTEGER NOT NULL,
             sha256 TEXT NOT NULL,
             body BLOB NOT NULL,
             created_at INTEGER NOT NULL
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS background_assets_room_owner
           ON background_assets(room,owner_user)"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS room_backgrounds(
             room TEXT NOT NULL,
             user_id TEXT NOT NULL DEFAULT '',
             mode TEXT NOT NULL CHECK(mode IN ('inherit','custom','none')),
             asset_id TEXT,
             updated_at INTEGER NOT NULL,
             PRIMARY KEY(room,user_id)
           )"""
    )
    con.execute(
        """CREATE INDEX IF NOT EXISTS room_backgrounds_user
           ON room_backgrounds(user_id)"""
    )


def _section_mask(room):
    return sum(bit for name, bit in _SECTION_BITS.items() if name in room)


def _write_section(con, rid, name, revision, value):
    if value is _MISSING:
        con.execute("DELETE FROM room_sections WHERE room=? AND section=?", (rid, name))
    else:
        if name == "scenes" and isinstance(value, dict):
            _extract_map_assets(con, rid, value)
        con.execute(
            """INSERT INTO room_sections(room,section,revision,body) VALUES(?,?,?,?)
               ON CONFLICT(room,section) DO UPDATE SET revision=excluded.revision,body=excluded.body
               WHERE room_sections.body<>excluded.body""",
            (rid, name, revision, encode(value)),
        )


class _RoomState(MutableMapping):
    """Mutable room working copy, with campaign sections loaded in its SQL snapshot."""

    def __init__(self, con, snapshot, revision):
        hot, self._mask, combat, self._aliases, self._seats = snapshot
        self._con = con
        self._hot = copy.deepcopy(hot)
        self._hot["revision"] = revision
        self._combat = copy.deepcopy(combat)
        self._loaded = {}

    def combat_state(self):
        if "game" not in self._loaded:
            return self._combat
        return _game_summary(self.get("game"))

    def npc_aliases(self):
        if "modules" not in self._loaded:
            return list(self._aliases)
        return _module_aliases(self.get("modules"))

    def __contains__(self, key):
        if bit := _SECTION_BITS.get(key):
            return bool(self._mask & bit)
        return key in self._hot

    def __getitem__(self, key):
        if key not in _SECTION_BITS:
            return self._hot[key]
        if key not in self:
            raise KeyError(key)
        if key not in self._loaded:
            self._loaded[key] = copy.deepcopy(_load_section(self._con, self["id"], key))
        return self._loaded[key]

    def __setitem__(self, key, value):
        if bit := _SECTION_BITS.get(key):
            self._loaded[key] = value
            self._mask |= bit
        else:
            self._hot[key] = value

    def __delitem__(self, key):
        if bit := _SECTION_BITS.get(key):
            if key not in self:
                raise KeyError(key)
            self._loaded[key] = _MISSING
            self._mask &= ~bit
        else:
            del self._hot[key]

    def __iter__(self):
        yield from self._hot
        yield from (key for key in _SECTION_BITS if key in self)

    def __len__(self):
        return len(self._hot) + self._mask.bit_count()

    def __deepcopy__(self, memo):
        return copy.deepcopy(dict(self), memo)


def _load_section(con, rid, section):
    parameters = (rid, section)
    row = con.execute(
        "SELECT revision FROM room_sections WHERE room=? AND section=?", parameters
    ).fetchone()
    if row is None:
        raise RuntimeError(f"missing {section} section for room {rid}")
    cache = con._database._sections
    key = (rid, section, row["revision"])
    snapshot = con._cache_get(cache, key)
    if snapshot is _MISSING:
        body = con.execute(
            "SELECT body FROM room_sections WHERE room=? AND section=?", parameters
        ).fetchone()[0]
        snapshot = json.loads(body)
        con._cache_put(cache, key, snapshot, len(body) * 4)
    return snapshot


def _load_sqlite_room(con, rid):
    row = con.execute("SELECT revision FROM rooms WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise LookupError("房间不存在")
    revision = row["revision"]
    cache = con._database._rooms
    key = (rid, revision)
    snapshot = con._cache_get(cache, key)
    if snapshot is _MISSING:
        row = con.execute(
            "SELECT body,sections,combat,npc_aliases FROM rooms WHERE id=?", (rid,)
        ).fetchone()
        body = json.loads(row["body"])
        snapshot = (
            body,
            row["sections"],
            json.loads(row["combat"]),
            tuple(json.loads(row["npc_aliases"])),
            _seat_rows(body),
        )
        con._cache_put(
            cache,
            key,
            snapshot,
            (len(row["body"]) + len(row["combat"]) + len(row["npc_aliases"])) * 4,
        )
    return _RoomState(con, snapshot, revision)


def combat_state(room):
    """Access the small scheduling and chat projection without loading the campaign."""
    project = getattr(room, "combat_state", None)
    return _game_summary(room.get("game")) if project is None else project()


def npc_aliases(room):
    """Access NPC and monster aliases without loading the full module records."""
    project = getattr(room, "npc_aliases", None)
    return _module_aliases(room.get("modules")) if project is None else project()


def _cached_sqlite_campaign_projection(con, room, seat, build):
    if (
        not isinstance(room, _RoomState)
        or room._con is not con
        or con._write
        or "game" in room._loaded
        or "scenes" in room._loaded
    ):
        return build()
    rid = room["id"]
    versions = dict(
        con.execute(
            """SELECT section,revision FROM room_sections
               WHERE room=? AND section IN ('game','scenes')""",
            (rid,),
        )
    )
    key = (
        rid,
        versions.get("game"),
        versions.get("scenes"),
        room.get("accessRevision", 0),
        encode(seat),
        encode(room["settings"]),
    )
    cache = con._database._campaign_views
    snapshot = cache.get(key)
    if snapshot is not _MISSING:
        return json.loads(snapshot)
    projected = build()
    snapshot = encode(projected)
    cache.put(key, snapshot, sys.getsizeof(snapshot) + sys.getsizeof(key))
    return projected


def _insert_sqlite_room(con, room, invite):
    rid, revision = room["id"], room["revision"]
    hot, seats = _hot_values(room), _seat_rows(room)
    sections, combat = _section_mask(room), _game_summary(room.get("game"))
    aliases = npc_aliases(room)
    con.execute(
        """INSERT INTO rooms
           (id,invite,revision,updated,body,name,kind,owner,archived,seat_count,sections,combat,npc_aliases)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            rid,
            invite,
            revision,
            int(time.time()),
            *_room_columns(hot, seats, sections, combat, aliases),
        ),
    )
    for name in _SECTION_BITS:
        if name in room:
            _write_section(con, rid, name, revision, room[name])
    _update_seats(con, rid, {}, seats)
    con._room_changed(rid, revision)


def _save_sqlite_room(con, room, *, notify=True):
    rid, previous_revision = room["id"], room["revision"]
    if isinstance(room, _RoomState):
        if room._con is not con:
            raise RuntimeError("room was loaded in a different storage transaction")
        prior = room
        changes = room._loaded
        hot, mask = _hot_values(room._hot), room._mask
    else:
        prior = _load_sqlite_room(con, rid)
        changes = {key: room.get(key, _MISSING) for key in _SECTION_BITS}
        hot, mask = _hot_values(room), _section_mask(room)
    seats = _seat_rows(hot)
    combat = combat_state(room)
    aliases = npc_aliases(room)
    revision = previous_revision + 1
    cursor = con.execute(
        """UPDATE rooms SET revision=?,updated=?,body=?,name=?,kind=?,owner=?,archived=?,
                            seat_count=?,sections=?,combat=?,npc_aliases=? WHERE id=? AND revision=?""",
        (
            revision,
            int(time.time()),
            *_room_columns(hot, seats, mask, combat, aliases),
            rid,
            previous_revision,
        ),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("room was changed since it was loaded")
    for name, value in changes.items():
        _write_section(con, rid, name, revision, value)
    _update_seats(con, rid, prior._seats, seats)
    # Replace the index baseline in this working copy for repeated saves in one transaction.
    prior._seats = seats
    room["revision"] = revision
    con._room_changed(rid, revision, notify)


def _extract_map_assets(con, rid, scenes):
    for scene in scenes.get("items", []):
        image = scene.get("image")
        if not image or image.startswith("map:"):
            continue
        pixels = base64.b64decode(image, validate=True)
        key = hashlib.sha256(pixels).hexdigest()
        con.execute(
            "INSERT OR IGNORE INTO map_assets VALUES(?,?,?)", (rid, key, pixels)
        )
        scene["image"] = "map:" + key


def load_map_image(con, room, scene_id):
    """Hydrate a single image solely for the authorized raster projection."""
    scene = next(
        (
            entry
            for entry in room.get("scenes", {}).get("items", [])
            if entry["id"] == scene_id
        ),
        None,
    )
    if (
        scene
        and isinstance(scene.get("image"), str)
        and scene["image"].startswith("map:")
    ):
        blob = con.execute(
            "SELECT body FROM map_assets WHERE room=? AND key=?",
            (room["id"], scene["image"][4:]),
        ).fetchone()
        if not blob:
            raise LookupError("底图资源不存在")
        scene["image"] = base64.b64encode(blob[0]).decode("ascii")
