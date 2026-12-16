"""Origin-bound human sessions and HTTP transport for the Loreport CLI."""

import contextlib
import functools
import http.client
import ipaddress
import json
import math
import os
import queue
import re
import socket
import ssl
import stat
import tempfile
import threading
import time
from email.utils import parsedate_to_datetime
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .errors import CLIError


DEFAULT_SERVER = "http://127.0.0.1:18765"
AUTH_PATHS = {"/api/login", "/api/register"}
POST_PATHS = AUTH_PATHS | {
    "/api/logout", "/api/rooms", "/api/join", "/api/lounge", "/api/agents",
    "/api/password-reset",
}
ROOM_ID = r"[0-9a-f]{1,64}"
POST_ROUTE = re.compile(
    rf"/api/(?:rooms/{ROOM_ID}/(?:action|attachments)|agents/[0-9a-f]{{24}}/(?:pair|room|disconnect))"
)
GET_ROUTE = re.compile(
    rf"/api/rooms/{ROOM_ID}(?:/(?:export|maps/[0-9a-f]{{1,64}}|audio/[0-9a-f]{{64}}|attachments/[0-9a-f]{{24}}))?"
)
ROOM_DOCUMENT = re.compile(rf"/api/rooms/{ROOM_ID}(?:/export)?")
PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,512}")
STATE_FILE = "profiles.json"
LOCK_FILE = ".profiles.lock"
TEMP_FILE = re.compile(r"\.profiles-[a-z0-9_]+\.tmp")
CONFIG_LIMIT = 1024 * 1024
RESPONSE_LIMIT = 64 * 1024 * 1024
DOCUMENT_LIMIT = 256 * 1024 * 1024
_UNCAPTURED = object()
UNSAFE_PATH = "凭证目录须为独立的私人目录，不能位于 Git 工作树、交换或记忆目录内"
UNSAFE_FILE = "凭证文件必须是当前用户的私人普通文件"


def _origin(value):
    if (
        not isinstance(value, str)
        or any(ord(c) <= 32 or ord(c) == 127 for c in value)
        or any(c in value for c in "\\?#@%")
    ):
        raise CLIError("服务器地址无效，请提供无路径的 HTTP 或 HTTPS 地址", 2)
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
        if (
            url.scheme not in ("http", "https") or not host
            or url.path not in ("", "/") or url.netloc.endswith(":") or port == 0
        ):
            raise ValueError
        if url.netloc.startswith("["):
            authority = re.fullmatch(r"\[([^\]]+)\](?::[0-9]+)?", url.netloc)
            if authority is None:
                raise ValueError
            host = ipaddress.IPv6Address(host).compressed
            if url.scheme == "http" and authority[1] != "::1":
                raise CLIError("HTTP 服务器仅允许 127.0.0.1 或 [::1]，远程服务器须使用 HTTPS", 2)
            host = f"[{host}]"
        else:
            if url.scheme == "http" and host != "127.0.0.1":
                raise CLIError("HTTP 服务器仅允许 127.0.0.1 或 [::1]，远程服务器须使用 HTTPS", 2)
            host = host.encode("idna").decode("ascii").lower()
            labels = host.removesuffix(".").split(".")
            if len(host) > 254 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            ):
                raise ValueError
    except (ValueError, UnicodeError):
        raise CLIError("服务器地址无效，请提供无路径的 HTTP 或 HTTPS 地址", 2) from None
    default_port = 443 if url.scheme == "https" else 80
    authority = f"{host}:{port}" if port is not None and port != default_port else host
    return f"{url.scheme}://{authority}"


def _lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _chain(path):
    return [*reversed(path.parents), path]


def _windows_reserved(part):
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return Path(part).is_reserved()  # Python 3.11 and 3.12


def _config_path():
    override = os.environ.get("LOREPORT_CONFIG_DIR")
    create_parent = False
    if override is not None:
        if not override:
            raise CLIError(UNSAFE_PATH, 2)
        try:
            path = Path(override).expanduser()
        except (OSError, RuntimeError, ValueError):
            raise CLIError(UNSAFE_PATH, 2) from None
    elif os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise CLIError("无法定位 APPDATA 凭证目录", 2)
        path = Path(appdata) / "loreport-cli"
    else:
        path = Path.home() / ".config" / "loreport-cli"
        create_parent = True
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        raise CLIError(UNSAFE_PATH, 2)
    if os.name == "nt" and (
        not re.fullmatch(r"[A-Za-z]:\\", path.anchor)
        or any(
            _windows_reserved(part) or part.endswith((".", " "))
            or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
            for part in path.parts[1:]
        )
    ):
        raise CLIError(UNSAFE_PATH, 2)
    reserved = [Path.home(), Path.cwd()]
    if os.name == "nt":
        reserved.append(Path.home() / "AppData" / "Local" / "Temp")
    else:
        reserved.extend((Path("/tmp"), Path("/var/tmp")))
    reserved.extend(Path(os.environ[key]) for key in ("TMPDIR", "TEMP", "TMP") if os.environ.get(key))
    if os.name == "nt" and os.environ.get("APPDATA"):
        reserved.append(Path(os.environ["APPDATA"]))
    if any(item.is_relative_to(path) for item in reserved):
        raise CLIError(UNSAFE_PATH, 2)
    return path, create_parent


def _check_directory(path, info):
    if _link(info) or not stat.S_ISDIR(info.st_mode):
        raise CLIError(UNSAFE_PATH, 2)
    if os.name != "nt" and (
        info.st_uid not in (0, os.geteuid())
        or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
    ):
        raise CLIError(UNSAFE_PATH, 2)
    if path.name.casefold() in {".git", "exchange", "exchanges", "memory", "memories"}:
        raise CLIError(UNSAFE_PATH, 2)
    # Worktrees and submodules can have a .git file instead of a directory.
    if any(_lstat(path / name) is not None for name in (".git", ".bridge.lock")):
        raise CLIError(UNSAFE_PATH, 2)
    if all(_lstat(path / name) is not None for name in ("HEAD", "objects", "refs")):
        raise CLIError(UNSAFE_PATH, 2)
    if any(
        all(_lstat(path / name) is not None for name in markers)
        for markers in (("manifest.json", "snapshot.json"), ("persona-owner.json", "persona.json"))
    ):
        raise CLIError(UNSAFE_PATH, 2)


def _private(path, info, directory=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    error = UNSAFE_PATH if directory else UNSAFE_FILE
    if _link(info) or not expected(info.st_mode) or (not directory and info.st_nlink != 1):
        raise CLIError(error, 2)
    if os.name == "nt":
        if not _windows_security().private(path):
            raise CLIError(error, 2)
    else:
        mode = 0o700 if directory else 0o600
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode:
            raise CLIError(error, 2)


@functools.lru_cache(maxsize=1)
def _windows_security():
    return _WindowsSecurity()


class _WindowsSecurity:
    """Use Windows SIDs and ACLs directly, independent of locale and shell."""

    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w

        advapi = c.WinDLL("advapi32", use_last_error=True)
        kernel = c.WinDLL("kernel32", use_last_error=True)
        ptr = c.c_void_p
        ptr_ref, dword_ref = c.POINTER(ptr), c.POINTER(w.DWORD)

        class SecurityAttributes(c.Structure):
            _fields_ = [("length", w.DWORD), ("descriptor", ptr), ("inheritable", w.BOOL)]

        class AclSize(c.Structure):
            _fields_ = [("count", w.DWORD), ("used", w.DWORD), ("free", w.DWORD)]

        self.c, self.w = c, w
        self.SecurityAttributes, self.AclSize = SecurityAttributes, AclSize
        self.close = self._bind(kernel.CloseHandle, w.BOOL, w.HANDLE)
        self.free = self._bind(kernel.LocalFree, ptr, ptr)
        self.drive_type = self._bind(kernel.GetDriveTypeW, w.UINT, w.LPCWSTR)
        self.mkdir = self._bind(kernel.CreateDirectoryW, w.BOOL, w.LPCWSTR,
                                c.POINTER(SecurityAttributes))
        self.open = self._bind(kernel.CreateFileW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                               c.POINTER(SecurityAttributes), w.DWORD, w.DWORD, w.HANDLE)
        self.open_token = self._bind(advapi.OpenProcessToken, w.BOOL, w.HANDLE, w.DWORD, ptr_ref)
        self.token_info = self._bind(advapi.GetTokenInformation, w.BOOL, w.HANDLE, c.c_int,
                                     ptr, w.DWORD, dword_ref)
        self.sid_string = self._bind(advapi.ConvertSidToStringSidW, w.BOOL, ptr, ptr_ref)
        self.make_sd = self._bind(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW,
                                  w.BOOL, w.LPCWSTR, w.DWORD, ptr_ref, dword_ref)
        self.security_info = self._bind(advapi.GetNamedSecurityInfoW, w.DWORD, w.LPCWSTR,
                                        c.c_int, w.DWORD, ptr_ref, ptr_ref, ptr_ref, ptr_ref,
                                        ptr_ref)
        self.set_security_info = self._bind(advapi.SetNamedSecurityInfoW, w.DWORD, w.LPCWSTR,
                                            c.c_int, w.DWORD, ptr, ptr, ptr, ptr)
        self.descriptor_control = self._bind(advapi.GetSecurityDescriptorControl, w.BOOL, ptr,
                                             c.POINTER(w.WORD), dword_ref)
        self.acl_info = self._bind(advapi.GetAclInformation, w.BOOL, ptr, ptr, w.DWORD, c.c_int)
        self.get_ace = self._bind(advapi.GetAce, w.BOOL, ptr, w.DWORD, ptr_ref)
        current = self._bind(kernel.GetCurrentProcess, w.HANDLE)
        token = ptr()
        if not self.open_token(current(), 0x0008, c.byref(token)):  # TOKEN_QUERY
            raise c.WinError(c.get_last_error())
        try:
            size = w.DWORD()
            self.token_info(token, 1, None, 0, c.byref(size))  # TokenUser
            buffer = c.create_string_buffer(size.value)
            if not self.token_info(token, 1, buffer, size, c.byref(size)):
                raise c.WinError(c.get_last_error())
            self.user = self._sid(c.cast(buffer, ptr_ref)[0])
        finally:
            self.close(token)

    @staticmethod
    def _bind(function, result, *args):
        function.restype, function.argtypes = result, args
        return function

    def _sid(self, pointer):
        c = self.c
        value = c.c_void_p()
        if not self.sid_string(pointer, c.byref(value)):
            raise c.WinError(c.get_last_error())
        try:
            return c.wstring_at(value)
        finally:
            self.free(value)

    def create(self, path):
        c = self.c
        descriptor = c.c_void_p()
        sddl = f"O:{self.user}D:P(A;OICI;FA;;;{self.user})"
        if not self.make_sd(sddl, 1, c.byref(descriptor), None):
            raise c.WinError(c.get_last_error())
        try:
            attrs = self.SecurityAttributes(c.sizeof(self.SecurityAttributes), descriptor, False)
            if not self.mkdir(str(path), c.byref(attrs)) and c.get_last_error() != 183:
                raise c.WinError(c.get_last_error())
        finally:
            self.free(descriptor)

    def private(self, path, *, protect=False):
        c = self.c
        owner, acl, descriptor = c.c_void_p(), c.c_void_p(), c.c_void_p()
        status = self.security_info(
            str(path), 1, 0x5, c.byref(owner), None, c.byref(acl), None, c.byref(descriptor)
        )  # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
        if status:
            raise c.WinError(status)
        try:
            allowed = {self.user, "S-1-5-18", "S-1-5-32-544"}  # user, SYSTEM, Administrators
            if not owner or self._sid(owner) not in allowed or not acl:
                return False
            size = self.AclSize()
            if not self.acl_info(acl, c.byref(size), c.sizeof(size), 2):  # AclSizeInformation
                raise c.WinError(c.get_last_error())
            for index in range(size.count):
                ace = c.c_void_p()
                if not self.get_ace(acl, index, c.byref(ace)):
                    raise c.WinError(c.get_last_error())
                ace_type = c.c_ubyte.from_address(ace.value).value
                if ace_type == 1:  # ACCESS_DENIED_ACE_TYPE
                    continue
                # ACCESS_ALLOWED_ACE layout is a four-byte header, mask, then SID.
                if ace_type != 0 or self._sid(ace.value + 8) not in allowed:
                    return False
            if protect:
                control, revision = self.w.WORD(), self.w.DWORD()
                if not self.descriptor_control(descriptor, c.byref(control), c.byref(revision)):
                    raise c.WinError(c.get_last_error())
                if not control.value & 0x1000:  # SE_DACL_PROTECTED
                    status = self.set_security_info(
                        str(path), 1, 0x80000004, None, None, acl, None
                    )  # PROTECTED_DACL_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
                    if status:
                        raise c.WinError(status)
            return True
        finally:
            self.free(descriptor)

    def pin(self, path):
        # Open only for metadata, without FILE_SHARE_DELETE, and never follow links.
        handle = self.open(str(path), 0x80, 3, None, 3, 0x02200000, None)
        if handle == self.c.c_void_p(-1).value:
            raise self.c.WinError(self.c.get_last_error())
        return handle


@contextlib.contextmanager
def _config_directory(path, create_parent):
    with contextlib.ExitStack() as pins:
        if os.name == "nt" and _windows_security().drive_type(path.anchor) not in (2, 3, 6):
            raise CLIError(UNSAFE_PATH, 2)
        for item in _chain(path):
            info = _lstat(item)
            if info is None:
                if item != path and not (create_parent and item == path.parent):
                    raise CLIError("凭证目录的上级目录须已存在", 2)
                if os.name == "nt":
                    _windows_security().create(item)
                else:
                    item.mkdir(mode=0o700, exist_ok=True)
            if os.name == "nt" and item != Path(item.anchor):
                native = _windows_security()
                pins.callback(native.close, native.pin(item))
            _check_directory(item, item.lstat())
        _private(path, path.lstat(), directory=True)
        for item in path.iterdir():
            if item.name not in {STATE_FILE, LOCK_FILE} and TEMP_FILE.fullmatch(item.name) is None:
                raise CLIError(UNSAFE_PATH, 2)
            if item.name == LOCK_FILE:
                _private(item, item.lstat())
        yield


@contextlib.contextmanager
def _locked(path):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        _private(path, os.fstat(descriptor))
        if os.name == "nt":
            import msvcrt

            # Windows byte-range locks can lock beyond end of file.
            deadline = time.monotonic() + 5
            while True:
                try:
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise CLIError("凭证目录正忙，请重试") from None
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)  # Releases the OS lock even after a failed update.


def _load(path):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return {"version": 1, "profiles": {}}
    with os.fdopen(fd, "rb") as file:
        _private(path, os.fstat(file.fileno()))
        body = file.read(CONFIG_LIMIT + 1)
    try:
        if len(body) > CONFIG_LIMIT:
            raise ValueError
        state = json.loads(body)
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError
        profiles = state.get("profiles")
        if not isinstance(profiles, dict):
            raise ValueError
        for name, profile in profiles.items():
            if not PROFILE_NAME.fullmatch(name) or not isinstance(profile, dict):
                raise ValueError
            contexts = profile.get("origins")
            if not isinstance(contexts, dict) or profile.get("origin") not in contexts:
                raise ValueError
            for origin, context in contexts.items():
                if _origin(origin) != origin or not isinstance(context, dict):
                    raise ValueError
                room, token, expires = (context.get(key) for key in ("room", "token", "expires"))
                if room is not None and (not isinstance(room, str) or not re.fullmatch(ROOM_ID, room)):
                    raise ValueError
                if token is not None and (not isinstance(token, str) or not TOKEN.fullmatch(token)):
                    raise ValueError
                if token is not None and (type(expires) is not int or expires <= 0):
                    raise ValueError
                account = context.get("account")
                if account is not None and (not isinstance(account, str) or not re.fullmatch(ROOM_ID, account)):
                    raise ValueError
        return state
    except (ValueError, TypeError, RecursionError, CLIError):
        raise CLIError("凭证配置损坏或格式不受支持", 2) from None


def _save(path, state):
    data = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > CONFIG_LIMIT:
        raise CLIError("凭证配置超过大小限制")
    fd, name = tempfile.mkstemp(prefix=".profiles-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as file:
            _private(temporary, os.fstat(file.fileno()))
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError as error:
                # Windows file scanners can briefly hold a handle without delete sharing.
                if getattr(error, "winerror", None) not in (5, 32, 33) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
    finally:
        temporary.unlink(missing_ok=True)


class Profile:
    """One named local account, with separate state for each canonical origin."""

    def __init__(self, name, server=None):
        if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
            raise CLIError("配置名称须为 1–64 个字母、数字、点、下划线或连字符，首位须为字母或数字", 2)
        self.name = name
        override = server if server is not None else os.environ.get("LOREPORT_SERVER")
        explicit = _origin(override) if override is not None else None
        self._directory, self._create_parent = _config_path()
        with self._state() as state:
            saved = state["profiles"].get(self.name, {}).get("origin")
            self._origin = explicit or saved or DEFAULT_SERVER
            self._account = self._context(state).get("account")

    @property
    def origin(self):
        return self._origin

    @contextlib.contextmanager
    def _state(self):
        path = self._directory / STATE_FILE
        try:
            with _config_directory(self._directory, self._create_parent):
                with _locked(self._directory / LOCK_FILE):
                    for item in self._directory.iterdir():
                        if item.name == STATE_FILE or TEMP_FILE.fullmatch(item.name):
                            _private(item, item.lstat())
                    if os.name == "nt" and not _windows_security().private(self._directory, protect=True):
                        raise CLIError(UNSAFE_PATH, 2)
                    yield _load(path)
        except OSError:
            raise CLIError("无法安全访问本地凭证配置") from None

    def _context(self, state, *, create=False):
        if not create:
            return state["profiles"].get(self.name, {}).get("origins", {}).get(self.origin, {})
        profile = state["profiles"].setdefault(self.name, {"origin": self.origin, "origins": {}})
        profile["origin"] = self.origin
        return profile["origins"].setdefault(self.origin, {})

    @property
    def room(self):
        with self._state() as state:
            context = self._context(state)
            if context.get("account") == self._account:
                return context.get("room")
            return None

    def set_room(self, room):
        if not isinstance(room, str) or not re.fullmatch(ROOM_ID, room):
            raise CLIError("房间 ID 无效", 2)
        with self._state() as state:
            if self._context(state).get("account") != self._account:
                raise CLIError("配置的登录账号已变化，无法保存默认房间", 3)
            self._context(state, create=True)["room"] = room
            _save(self._directory / STATE_FILE, state)

    def _session(self):
        with self._state() as state:
            context = self._context(state)
            if context.get("account") != self._account:
                raise CLIError("配置的登录账号已变化，请重新运行命令", 3)
            token = context.get("token")
            if token is not None and context["expires"] <= time.time():
                self._remove_session(state, context)
                return None
            return token

    def _set_session(self, account, token, expires):
        with self._state() as state:
            context = self._context(state, create=True)
            if context.get("account") not in (None, account):
                context.pop("room", None)
            context.update(account=account, token=token, expires=expires)
            _save(self._directory / STATE_FILE, state)
            self._account = account

    def _remove_session(self, state, context):
        if "token" in context:
            del context["token"]
            context.pop("expires", None)
            _save(self._directory / STATE_FILE, state)

    def clear_session(self):
        with self._state() as state:
            self._remove_session(state, self._context(state))

    def _clear_sent_session(self, token):
        if token is not None:
            with self._state() as state:
                context = self._context(state)
                if context.get("token") == token:
                    self._remove_session(state, context)


def _cookie(headers, secure):
    cookies = []
    for value in headers.get_all("Set-Cookie", []):
        jar = SimpleCookie()
        try:
            jar.load(value)
        except CookieError:
            continue
        if "byoh" in jar:
            cookies.append(jar["byoh"])
    if len(cookies) != 1:
        raise CLIError("服务器未返回有效的登录会话")
    cookie = cookies[0]
    if (
        not TOKEN.fullmatch(cookie.value) or cookie["domain"] or cookie["path"] not in ("", "/")
        or (cookie["secure"] and not secure)
    ):
        raise CLIError("服务器未返回有效的登录会话")
    now = int(time.time())
    try:
        if cookie["max-age"]:
            expires = now + int(cookie["max-age"])
        elif cookie["expires"]:
            expires = int(parsedate_to_datetime(cookie["expires"]).timestamp())
        else:
            expires = now + 2592000
    except (ValueError, TypeError, OverflowError, OSError):
        raise CLIError("服务器返回的登录会话有效期无效") from None
    if expires <= now:
        raise CLIError("服务器返回的登录会话已过期")
    return cookie.value, min(expires, now + 2592000)


def _http_error(status, path):
    reasons = {
        400: "请求参数或当前状态不符合要求", 401: "请重新登录", 403: "服务器拒绝该操作",
        404: "未找到所请求的资源", 409: "服务器状态已变化", 429: "请求过于频繁，请稍后重试",
    }
    if 300 <= status < 400:
        return CLIError(f"服务器返回重定向，已停止请求（HTTP {status}）")
    if status == 403 and path == "/api/login":
        return CLIError("无法登录，请检查账户名、口令及账号状态（HTTP 403）", 3)
    return CLIError(f"{reasons.get(status, '服务器请求失败')}（HTTP {status}）", 3 if status == 401 else 1)


class _Deadline:
    def __init__(self):
        self.cancelled = threading.Event()
        self.socket = None

    def connected(self, connection):
        self.socket = connection
        if self.cancelled.is_set():
            raise TimeoutError

    def cancel(self):
        self.cancelled.set()
        if self.socket is not None:
            with contextlib.suppress(OSError):
                self.socket.shutdown(socket.SHUT_RDWR)


class _TrackedConnection:
    def __init__(self, host, timeout, deadline):
        super().__init__(host, timeout=timeout)
        self.deadline = deadline

    def connect(self):
        super().connect()
        self.deadline.connected(self.sock)


class _TrackedHTTP(_TrackedConnection, http.client.HTTPConnection):
    pass


class _TrackedHTTPS(_TrackedConnection, http.client.HTTPSConnection):
    pass


def _network(origin, method, target, body, headers, timeout, deadline=None):
    secure = origin.scheme == "https"
    if deadline is None:
        connect = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        connection = connect(origin.netloc, timeout=timeout)
    else:
        tracked = _TrackedHTTPS if secure else _TrackedHTTP
        connection = tracked(origin.netloc, timeout, deadline)
    # Direct HTTP connections have no proxy, redirect or cookie handling.
    try:
        connection.request(method, target, body=body, headers=headers)
        with connection.getresponse() as response:
            status = response.status
            content = b""
            if 200 <= status < 300:
                document = method == "GET" and ROOM_DOCUMENT.fullmatch(target.partition("?")[0])
                limit = DOCUMENT_LIMIT if document else RESPONSE_LIMIT
                if document and response.length is None and not response.chunked:
                    raise CLIError("服务器未提供房间快照或战报的完整响应边界")
                if response.length is not None and response.length > limit:
                    raise CLIError("服务器响应超过大小限制")
                content = response.read(limit + 1)
                if len(content) > limit:
                    raise CLIError("服务器响应超过大小限制")
                if response.length:
                    raise http.client.IncompleteRead(content, response.length)
            return status, response.headers, content
    except TimeoutError:
        raise CLIError("服务器请求超时", retryable=True) from None
    except http.client.IncompleteRead:
        raise CLIError("服务器响应不完整，请重试请求", retryable=True) from None
    except ssl.SSLError:
        raise CLIError("TLS 连接失败，请检查服务器证书") from None
    except (ConnectionError, socket.gaierror):
        raise CLIError("服务器连接中断或暂不可用", retryable=True) from None
    except (OSError, ValueError, OverflowError, http.client.HTTPException):
        raise CLIError("无法完成服务器请求，请检查地址、连接与 TLS 证书") from None
    finally:
        connection.close()


def _network_deadline(origin, method, target, body, headers, timeout):
    deadline = _Deadline()
    result = queue.Queue(maxsize=1)

    def send():
        try:
            result.put(_network(origin, method, target, body, headers, timeout, deadline))
        except Exception as error:
            result.put(error)

    worker = threading.Thread(target=send, daemon=True)
    worker.start()
    try:
        response = result.get(timeout=timeout)
    except queue.Empty:
        raise CLIError("服务器请求超时") from None
    finally:
        deadline.cancel()
    if isinstance(response, Exception):
        raise response
    return response


class Client:
    def __init__(self, profile, timeout=30):
        self.profile = profile
        self._token = _UNCAPTURED
        self._session_lock = threading.Lock()
        try:
            self.timeout = float(timeout)
            if not math.isfinite(self.timeout) or self.timeout <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise CLIError("HTTP 超时须为正数", 2) from None

    def get(self, path, query=None, *, timeout=None):
        return self._request("GET", path, query=query, timeout=timeout)

    def get_bytes(self, path, query=None):
        return self._request("GET", path, query=query, binary=True)

    def post(self, path, data):
        return self._request("POST", path, data=data)

    def post_bytes(self, path, body, *, content_type="application/octet-stream", extra_headers=None, timeout=None):
        return self._request(
            "POST",
            path,
            raw_body=body,
            content_type=content_type,
            extra_headers=extra_headers,
            timeout=timeout,
        )

    def _session(self):
        with self._session_lock:
            if self._token is _UNCAPTURED:
                self._token = self.profile._session()
            return self._token

    def _forget(self, token):
        with self._session_lock:
            if self._token == token:
                self._token = None
            self.profile._clear_sent_session(token)

    def _remember(self, account, token, expires):
        with self._session_lock:
            self.profile._set_session(account, token, expires)
            self._token = token

    def _request(
        self,
        method,
        path,
        *,
        query=None,
        data=None,
        raw_body=None,
        content_type=None,
        extra_headers=None,
        binary=False,
        timeout=None,
    ):
        if not isinstance(path, str):
            raise CLIError("不支持该人类接口路径", 2)
        if method == "GET":
            allowed = path in {"/api/me", "/api/agents"} or GET_ROUTE.fullmatch(path)
        else:
            allowed = path in POST_PATHS or POST_ROUTE.fullmatch(path)
        if not allowed:
            raise CLIError("不支持该人类接口路径", 2)
        try:
            if timeout is not None:
                timeout = float(timeout)
                if not math.isfinite(timeout) or timeout <= 0:
                    raise ValueError
                timeout = min(timeout, self.timeout)
            target = path + ("?" + urlencode(query, doseq=True) if query else "")
            body = None
            if method == "POST":
                if raw_body is not None:
                    if not isinstance(raw_body, (bytes, bytearray)):
                        raise ValueError
                    body = bytes(raw_body)
                else:
                    if not isinstance(data, dict):
                        raise ValueError
                    body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            raise CLIError("HTTP 请求参数无效", 2) from None
        token = None if path in AUTH_PATHS or path == "/api/password-reset" else self._session()
        headers = {"Accept": "*/*" if binary else "application/json", "Connection": "close"}
        if method == "POST":
            headers.update({
                "Content-Type": content_type if raw_body is not None else "application/json",
                "Origin": self.profile.origin,
            })
        if isinstance(extra_headers, dict):
            for key, value in extra_headers.items():
                if (
                    not isinstance(key, str)
                    or not isinstance(value, str)
                    or any(ch in key or ch in value for ch in ("\r", "\n"))
                ):
                    raise CLIError("HTTP 请求头无效", 2)
                headers[key] = value
        if token is not None:
            headers["Cookie"] = f"byoh={token}"
        origin = urlsplit(self.profile.origin)
        if timeout is None:
            status, response_headers, content = _network(origin, method, target, body, headers, self.timeout)
        else:
            status, response_headers, content = _network_deadline(origin, method, target, body, headers, timeout)
        if status == 401 or (path == "/api/logout" and 200 <= status < 300):
            self._forget(token)
        if not 200 <= status < 300:
            raise _http_error(status, path)
        if binary:
            return content
        try:
            result = json.loads(content.decode("utf-8"))
        except (ValueError, RecursionError):
            raise CLIError("服务器返回了无效的 JSON") from None
        if not isinstance(result, dict):
            raise CLIError("服务器响应须为 JSON 对象")
        if path in AUTH_PATHS:
            user = result.get("user")
            account = user.get("id") if isinstance(user, dict) else None
            if not isinstance(account, str) or not re.fullmatch(ROOM_ID, account):
                raise CLIError("服务器未返回有效的登录账号")
            self._remember(account, *_cookie(response_headers, origin.scheme == "https"))
        elif path == "/api/me" and "user" in result and result["user"] is None:
            self._forget(token)
        return result
