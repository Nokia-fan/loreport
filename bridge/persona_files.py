"""Bounded, read-only access to a selected persona card and its documents."""

import os
import re
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from unicodedata import normalize

MAX_CARD_BYTES = 24 * 1024
MAX_DOCUMENT_BYTES = 16 * 1024
MAX_DOCUMENT_TOTAL_BYTES = 48 * 1024
MAX_DOCUMENT_READS = 4

_EXTENSIONS = {".md", ".txt", ".json", ".yaml", ".yml"}
_SENSITIVE_DIRECTORIES = {
    "$recycle.bin",
    "appdata",
    "programdata",
    "system volume information",
}
_SYSTEM_ROOT_NAMES = {
    "bin",
    "boot",
    "dev",
    "etc",
    "lib",
    "lib64",
    "proc",
    "run",
    "sbin",
    "sys",
    "usr",
    "library",
    "recovery",
    "system",
    "windows",
    "program files",
    "program files (x86)",
}
_CREDENTIAL_NAMES = re.compile(
    r"(?:^|[._\s-])(?:credentials?|passwords?|passwd|"
    r"(?:api|client|app|auth|jwt|oauth|signing|webhook)[._\s-]*secrets?|"
    r"(?:access|refresh|auth|session|bearer|oauth|api)[._\s-]*tokens?|"
    r"(?:api|private|access|ssh|signing)[._\s-]*keys?|service[._\s-]*accounts?|"
    r"id[._\s-]*(?:rsa|dsa|ecdsa|ed25519)|密码|凭据|密钥|令牌)(?:$|[._\s-])",
    re.IGNORECASE,
)
_DEVICE_NAME = re.compile(
    r"(?:aux|con|conin\$|conout\$|nul|prn|(?:com|lpt)[0-9¹²³])", re.I
)
_UNSAFE_CHARACTERS = re.compile(r'[<>:"|?*\x00-\x1f\x7f]')
_BINARY_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_DRIVE_PREFIX = re.compile(r"[A-Za-z]:/")
_HIDDEN_ATTRIBUTES = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM

_INVALID_PATH = "请选择有效的本地文件路径。"
_INVALID_RELATIVE = (
    "请填写人格卡目录内的相对文件路径，不能使用盘符、绝对路径或上级目录。"
)
_INACCESSIBLE = "无法打开人格卡或文档，请确认文件存在且当前用户有读取权限。"
_LINK_ERROR = (
    "请使用普通本地文件和目录，禁止链接、联接和重解析点"
    "（若文件位于 Windows OneDrive 同步目录，请移至非 OneDrive 的普通本地文件夹）。"
)
_LOCATION_WARNING = (
    "人格卡位于通用或受保护的目录，仅可读取主卡。请将卡片和文档移到独立的普通子目录。"
)
_PRIVATE_ERROR = "此位置或文件受保护，请将所需内容另存为普通文档。"


class CardError(ValueError):
    """An actionable file error safe to return to a tool caller."""


class DocumentMissing(CardError):
    """A missing file can be reported to the model without relaxing access rules."""


@dataclass(frozen=True)
class Card:
    text: str = field(repr=False)
    warning: str
    path: Path = field(repr=False)
    _root_identity: tuple[int, int] = field(repr=False)
    _blocked_roots: tuple[tuple[str, ...], ...] = field(repr=False)

    @property
    def in_blocked_root(self):
        directory = _location_parts(self.path.parent)
        return any(directory[: len(root)] == root for root in self._blocked_roots)


def _validate_path(value, *, relative, directory=False):
    error = _INVALID_RELATIVE if relative else _INVALID_PATH
    if (
        not isinstance(value, str)
        or not value
        or (not directory and value.endswith(("/", "\\")))
    ):
        raise CardError(error)
    value = value.replace("\\", "/")
    drive = _DRIVE_PREFIX.match(value)
    if (
        value.startswith("//")
        or (relative and (drive or value.startswith("/")))
        or (drive and os.name != "nt")
        or (value.startswith("/") and os.name == "nt")
    ):
        raise CardError(error)
    parts = value[drive.end() :].split("/") if drive else value.split("/")
    if not directory and parts[-1] == ".":
        raise CardError(error)
    for part in parts:
        if part in ("", "."):
            continue
        if (
            part.endswith((".", " "))
            or _UNSAFE_CHARACTERS.search(part)
            or _DEVICE_NAME.fullmatch(part.partition(".")[0].rstrip())
        ):
            raise CardError(error)
    return Path(value)


def _local_path(value, *, directory=False):
    try:
        path = _validate_path(os.fspath(value), relative=False, directory=directory)
        return _validate_path(
            str(path.expanduser().absolute()), relative=False, directory=directory
        )
    except (OSError, TypeError, RuntimeError, ValueError):
        raise CardError(_INVALID_PATH) from None


def _private_name(name):
    return name.startswith(".") or bool(_CREDENTIAL_NAMES.search(name))


def _location_parts(path):
    # A case-insensitive or Unicode-normalizing filesystem may expose aliases.
    return tuple(normalize("NFC", part).casefold() for part in path.parts)


def _validate_filename(path):
    if _private_name(path.name):
        raise CardError(_PRIVATE_ERROR)
    if path.suffix.lower() not in _EXTENSIONS:
        raise CardError("请选择 Markdown、TXT、JSON 或 YAML 文本文件。")


def _protected_location(directory, blocked_roots, *, broad):
    location = _location_parts(directory)
    parts = location[1:]
    if parts and (parts[0] in _SYSTEM_ROOT_NAMES or parts[:2] == ("private", "etc")):
        return True
    if any(part in _SENSITIVE_DIRECTORIES or _private_name(part) for part in parts):
        return True
    if any(location[: len(root)] == root for root in blocked_roots):
        return True
    if not broad:
        return False
    return directory == directory.parent or location in _broad_locations(
        directory.anchor
    )


def _broad_locations(anchor):
    home = Path.home()
    common = ("Desktop", "Documents", "Downloads", "桌面", "文档", "下载")
    folders = [
        home.parent,
        home,
        *(root / name for root in (home, Path(anchor)) for name in common),
    ]
    if os.name == "nt":
        import winreg

        try:
            key = (
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            )
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as values:
                for name in (
                    "Desktop",
                    "Personal",
                    "{374DE290-123F-4565-9164-39C4925E467B}",
                ):
                    try:
                        value, _ = winreg.QueryValueEx(values, name)
                    except OSError:
                        continue
                    if isinstance(value, str):
                        folders.append(Path(os.path.expandvars(value)))
        except OSError:
            pass
    return {
        _location_parts(folder)
        for path in folders
        if path.is_absolute()
        for folder in (path, path.resolve(strict=False))
    }


def _read_bytes(fd, limit, size_error):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CardError("请使用只有一个硬链接的普通文本文件。")
    if info.st_size > limit:
        raise CardError(size_error)
    with open(fd, "rb", closefd=False) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise CardError(size_error)
    return data


def _decode(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CardError("请将文件保存为 UTF-8 文本，可带 BOM。") from None
    if _BINARY_CHARACTERS.search(text):
        raise CardError("文件含有二进制字符，请另存为 UTF-8 纯文本。")
    return text


@contextmanager
def _open_posix(path, root=None):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with ExitStack() as handles:
        parent = os.open(path.anchor, flags)
        handles.callback(os.close, parent)
        location = Path(path.anchor)
        parent_info = os.fstat(parent)
        for part in path.parts[1:-1]:
            info = os.stat(part, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise CardError(_LINK_ERROR)
            parent = os.open(part, flags, dir_fd=parent)
            handles.callback(os.close, parent)
            location /= part
            parent_info = os.fstat(parent)
            if (
                root
                and location == root.path
                and (parent_info.st_dev, parent_info.st_ino) != root.identity
            ):
                raise CardError(_LOCATION_WARNING)
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise CardError(_LINK_ERROR)
        if not stat.S_ISREG(info.st_mode):
            raise CardError("请选择普通文本文件。")
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
        handles.callback(os.close, fd)
        if not os.path.samestat(info, os.fstat(fd)):
            raise CardError(_INACCESSIBLE)
        yield fd, path, (parent_info.st_dev, parent_info.st_ino), False


if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _WindowsFileInfo(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("created", wintypes.FILETIME),
            ("accessed", wintypes.FILETIME),
            ("written", wintypes.FILETIME),
            ("volume_serial", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("link_count", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

        def identity(self):
            return self.volume_serial, (self.index_high << 32) | self.index_low

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    _kernel.GetDriveTypeW.restype = wintypes.UINT
    _kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL
    _kernel.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_WindowsFileInfo),
    ]
    _kernel.GetFileInformationByHandle.restype = wintypes.BOOL
    _kernel.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD

    _READ = 0x80000000
    _SHARE_READ_WRITE = 0x3
    _OPEN_EXISTING = 3
    _BACKUP_SEMANTICS = 0x02000000
    _OPEN_REPARSE_POINT = 0x00200000
    _LOCAL_PREFIX = "\\\\?\\"

    @contextmanager
    def _windows_handle(path):
        # Omitting FILE_SHARE_DELETE holds each opened directory at its name.
        handle = _kernel.CreateFileW(
            _LOCAL_PREFIX + str(path),
            _READ,
            _SHARE_READ_WRITE,
            None,
            _OPEN_EXISTING,
            _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            if ctypes.get_last_error() in (2, 3):  # File/path not found
                raise FileNotFoundError()
            raise CardError(_INACCESSIBLE)
        try:
            info = _WindowsFileInfo()
            if not _kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise CardError(_INACCESSIBLE)
            if info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise CardError(_LINK_ERROR)
            yield handle, info
        finally:
            _kernel.CloseHandle(handle)

    def _windows_final_path(handle):
        size = _kernel.GetFinalPathNameByHandleW(handle, None, 0, 0)
        if not size:
            raise CardError(_INACCESSIBLE)
        buffer = ctypes.create_unicode_buffer(size)
        length = _kernel.GetFinalPathNameByHandleW(handle, buffer, size, 0)
        if not 0 < length < size or not buffer.value.startswith(_LOCAL_PREFIX):
            raise CardError(_INACCESSIBLE)
        actual = buffer.value[len(_LOCAL_PREFIX) :]
        if not _DRIVE_PREFIX.match(actual.replace("\\", "/")):
            raise CardError(_INVALID_PATH)
        return Path(actual)

    @contextmanager
    def _open_windows(path, root=None):
        with ExitStack() as handles:
            location = Path(path.anchor)
            if _kernel.GetDriveTypeW(str(location)) == 4:  # DRIVE_REMOTE
                raise CardError(
                    "请把人格卡和资料放在本机目录，不要使用映射网络驱动器。"
                )
            handle, parent_info = handles.enter_context(_windows_handle(location))
            if _windows_final_path(handle) != location:
                raise CardError(_INVALID_PATH)
            hidden = False
            for part in path.parts[1:-1]:
                handle, parent_info = handles.enter_context(
                    _windows_handle(location / part)
                )
                if not parent_info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                    raise CardError("请选择普通目录中的文本文件。")
                actual = _windows_final_path(handle)
                if actual.parent != location:
                    raise CardError(_LINK_ERROR)
                location = actual
                hidden |= bool(parent_info.attributes & _HIDDEN_ATTRIBUTES)
                if (
                    root
                    and location == root.path
                    and parent_info.identity() != root.identity
                ):
                    raise CardError(_LOCATION_WARNING)
            handle, info = handles.enter_context(_windows_handle(location / path.name))
            if info.attributes & (stat.FILE_ATTRIBUTE_DIRECTORY | _HIDDEN_ATTRIBUTES):
                raise CardError(_PRIVATE_ERROR)
            if info.link_count != 1:
                raise CardError("请使用只有一个硬链接的普通文本文件。")
            actual = _windows_final_path(handle)
            if actual.parent != location:
                raise CardError(_LINK_ERROR)
            # Transfer ownership of a duplicate to the Python descriptor layer.
            import _winapi

            process = _winapi.GetCurrentProcess()
            duplicate = _winapi.DuplicateHandle(
                process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
            )
            try:
                fd = msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_BINARY)
            except OSError:
                _kernel.CloseHandle(duplicate)
                raise
            handles.callback(os.close, fd)
            yield fd, actual, parent_info.identity(), hidden


@dataclass(frozen=True)
class _DocumentRoot:
    path: Path
    identity: tuple[int, int]


def _open_checked(path, root=None):
    if os.name == "nt":
        return _open_windows(path, root)
    return _open_posix(path, root)


def load_card(path, *, blocked_roots=()):
    """Read the explicitly selected master card; do not resolve its references."""
    chosen = _local_path(path)
    _validate_filename(chosen)
    try:
        configured_roots = (_local_path(root, directory=True) for root in blocked_roots)
        # A configured protected root can have an alternate filesystem spelling.
        protected = tuple(
            _location_parts(candidate)
            for root in configured_roots
            for candidate in (root, root.resolve(strict=False))
        )
        with _open_checked(chosen) as (fd, actual, identity, hidden):
            _validate_filename(actual)
            denied = hidden or any(
                _protected_location(path.parent, protected, broad=True)
                for path in (chosen, actual)
            )
            data = _read_bytes(fd, MAX_CARD_BYTES, "主人格卡最多 24 KiB，请缩短正文。")
    except (OSError, RuntimeError, UnicodeError):
        raise CardError(_INACCESSIBLE) from None
    return Card(
        _decode(data), _LOCATION_WARNING if denied else "", actual, identity, protected
    )


class DocumentReader:
    """Use one reader per turn to enforce both the attempt and byte budgets."""

    def __init__(self, card: Card, *, used_bytes=0):
        self._card = card
        self._root = _DocumentRoot(card.path.parent, card._root_identity)
        self._lock = Lock()
        self._count = 0
        if (
            type(used_bytes) is not int
            or not 0 <= used_bytes <= MAX_DOCUMENT_TOTAL_BYTES
        ):
            raise CardError("资料读取额度无效，请重新领单。")
        self._bytes = used_bytes

    @property
    def count(self):
        return self._count

    @property
    def bytes_read(self):
        return self._bytes

    def read(self, relative: str):
        with self._lock:
            if self._count >= MAX_DOCUMENT_READS:
                raise CardError("本回合最多尝试读取 4 次文档，请在下一回合再试。")
            self._count += 1
            if self._card.warning:
                raise CardError(self._card.warning)
            parts = _validate_path(relative, relative=True)
            path = self._root.path / parts
            _validate_filename(path)
            blocked = self._card._blocked_roots
            if _protected_location(path.parent, blocked, broad=False):
                raise CardError(_PRIVATE_ERROR)
            remaining = MAX_DOCUMENT_TOTAL_BYTES - self._bytes
            budget_error = "本回合文档合计最多 48 KiB，请缩短文档或在下一回合再读。"
            if not remaining:
                raise CardError(budget_error)
            limit = min(remaining, MAX_DOCUMENT_BYTES)
            size_error = (
                budget_error
                if remaining < MAX_DOCUMENT_BYTES
                else "单份文档最多 16 KiB，请缩短正文。"
            )
            try:
                with _open_checked(path, self._root) as (fd, actual, _, hidden):
                    if (
                        hidden
                        or not actual.is_relative_to(self._root.path)
                        or _protected_location(actual.parent, blocked, broad=False)
                    ):
                        raise CardError(_PRIVATE_ERROR)
                    _validate_filename(actual)
                    data = _read_bytes(fd, limit, size_error)
            except FileNotFoundError:
                raise DocumentMissing(_INACCESSIBLE) from None
            except (OSError, RuntimeError, UnicodeError):
                raise CardError(_INACCESSIBLE) from None
            text = _decode(data)
            self._bytes += len(data)
            return text
