"""Human-session command context and shared mutation policy."""
import hashlib
import sys
from uuid import uuid4

from .common import select
from .errors import CLIError
from .transport import Client, Profile


GROUPS = {
    "room": "settings archive leave",
    "invite": "rotate",
    "chat": "send",
    "thread": "create",
    "timeline": "edit",
    "seat": "add update key pair remove",
    "ai": "wake draft",
    "npc": "save delete",
    "module": "save delete",
    "audio": "set effect",
    "control": "request",
    "game": ("mode roll macro collect unit unit_batch initiative_auto initiative_roll contest "
             "unit_remove order next focus end_turn reaction proxy spawn_template card_create "
             "card_rename card_delete card_visibility st card_sync card_import change request request_cancel "
             "review share import settle"),
    "scene": "create tactical activate settings delete fog fog_reset token move approve draw undo_draw mark ping remove node edge",
}
OPS = {f"{category}.{op}" for category, names in GROUPS.items() for op in names.split()}
SENSITIVE = {"room.archive", "room.leave", "invite.rotate", "module.delete", "npc.delete", "timeline.edit",
             "scene.delete", "scene.remove", "scene.undo_draw", "scene.fog_reset",
             "game.unit_remove", "game.card_delete", "seat.key", "seat.pair", "seat.remove"}
CONTROL_WRITES = {"memory.write", "persona.rollback", "host.write", "host.delete"}


class Context:
    def __init__(self, options):
        self.options = options
        self.profile = Profile(options.profile, options.server)
        self.client = Client(self.profile, options.timeout)
        self._rooms = None
        self._action_id = options.action_id or str(uuid4())

    def me(self):
        result = self.client.get("/api/me")
        if not result.get("user"):
            raise CLIError("请先登录；当前人类会话未生效", 3)
        self._rooms = result["rooms"]
        return result

    def room_id(self, ref=None):
        if self._rooms is None:
            self.me()
        room = select(self._rooms, ref or self.options.room or self.profile.room, "房间")["id"]
        if ref and self.options.room_explicit and select(self._rooms, self.options.room, "房间")["id"] != room:
            raise CLIError("房间位置参数与 --room 不一致", 2)
        return room

    def view(self, ref=None):
        rid = self.room_id(ref)
        return self.client.get(f"/api/rooms/{rid}")

    def seat(self, view, ref):
        return select(view["seats"], ref, "席位")["id"]

    def confirm(self, reason):
        if self.options.yes:
            return
        if not sys.stdin.isatty():
            raise CLIError(f"{reason}需要确认；非交互运行请显式传 --yes", 4)
        print(f"确认执行{reason}？[y/N] ", end="", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes", "是"):
            raise CLIError("已取消", 4)

    def request_id(self, step=None):
        key = self._action_id
        if step is not None:
            return hashlib.sha256((step + "|" + key).encode("utf-8")).hexdigest()
        return key

    def post_idempotent(self, path, data, *, key="requestId", step=None):
        try:
            return self.client.post(path, dict(data, **{key: self.request_id(step)}))
        except CLIError as exc:
            if exc.retryable and not self.options.action_id:
                raise CLIError(f"{exc}；如需重试，请保留相同参数并传 --action-id {self._action_id}", exc.code) from exc
            raise

    def action(self, rid, op, data, *, step=None):
        if op not in OPS:
            raise CLIError("未知人类房间动作；用 ops 查看支持清单", 2)
        operation = data.get("operation")
        if op == "control.request" and not isinstance(operation, str):
            raise CLIError("control.request 需要字符串 operation", 2)
        sensitive = op in SENSITIVE or (op == "control.request" and operation in CONTROL_WRITES)
        if op == "seat.update" and {"admin", "permissions", "role"}.intersection(data):
            sensitive = True
        if op == "game.macro" and data.get("delete"):
            sensitive = True
        if op == "game.card_import" and data.get("replace"):
            sensitive = True
        if sensitive:
            self.confirm(f"{op}（房间 {rid}）")
        return self.post_idempotent(f"/api/rooms/{rid}/action", {"op": op, "data": data}, key="id", step=step)
