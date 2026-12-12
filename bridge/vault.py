"""OS-protected device credentials, scoped to one locked identity directory."""

import ctypes
import ctypes.util
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile

from .client import BridgeError, check_path

_ERROR = "secure credential storage unavailable"
_FALLBACK_HINT = "use --token-store memory as fallback"
_TOKEN = re.compile(r"at1_[A-Za-z0-9_-]{43}\Z", re.ASCII)
_IDENTITY = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class _VaultFailure(OSError):
    """A safe, redacted platform-level credential store error."""


def _valid(value):
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data):
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _Blob(len(data), buf), buf


class _Windows:
    def __init__(self, root, key):
        self.root, self.key = root, key.encode("ascii")

    def _crypt(self, value, decrypt=False):
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        src, srcbuf = _blob(value)
        entropy, entbuf = _blob(self.key)
        out = _Blob()
        func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
        func.argtypes = [
            ctypes.POINTER(_Blob),
            ctypes.c_void_p,
            ctypes.POINTER(_Blob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(_Blob),
        ]
        func.restype = ctypes.c_int
        if not func(
            ctypes.byref(src),
            None,
            ctypes.byref(entropy),
            None,
            None,
            1,
            ctypes.byref(out),
        ):
            raise _VaultFailure("DPAPI failed")
        try:
            return ctypes.string_at(out.data, out.size)
        finally:
            kernel.LocalFree(out.data)

    def _path(self, name):
        return self.root / ("credential" if name == "device" else ".probe-" + name)

    def save(self, name, value):
        encrypted = self._crypt(value.encode("ascii"))
        check_path(self._path(name), file=True)
        fd, path = tempfile.mkstemp(prefix=".vault-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self._path(name))
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def load(self, name):
        path = self._path(name)
        check_path(path, file=True)
        # Open the final component itself, never a substituted reparse target.
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.GetFileInformationByHandleEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        handle = kernel.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            if ctypes.get_last_error() in (2, 3):
                return None
            raise _VaultFailure("credential open failed")

        class _TagInfo(ctypes.Structure):
            _fields_ = [("attributes", ctypes.c_ulong), ("tag", ctypes.c_ulong)]

        info = _TagInfo()
        try:
            if (
                not kernel.GetFileInformationByHandleEx(
                    handle, 9, ctypes.byref(info), ctypes.sizeof(info)
                )
                or info.attributes & 0x400
            ):
                raise _VaultFailure("invalid credential file")
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            handle = None  # the descriptor now owns the handle
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_size > 65536
                ):
                    raise _VaultFailure("invalid credential file")
                value = stream.read(65537)
                if len(value) > 65536:
                    raise _VaultFailure("invalid credential file")
        finally:
            if handle is not None:
                kernel.CloseHandle(handle)
        return self._crypt(value, decrypt=True).decode("ascii")

    def delete(self, name):
        check_path(self._path(name), file=True)
        self._path(name).unlink(missing_ok=True)


class _Mac:
    def __init__(self, root, key):
        self.service = ("org.loreport.device." + key).encode("ascii")
        security = ctypes.util.find_library("Security")
        core = ctypes.util.find_library("CoreFoundation")
        if not security or not core:
            raise _VaultFailure("Keychain unavailable")
        self.lib = ctypes.CDLL(security)
        self.core = ctypes.CDLL(core)
        p = ctypes.c_void_p
        u = ctypes.c_uint32
        self.lib.SecKeychainFindGenericPassword.argtypes = [
            p,
            u,
            p,
            u,
            p,
            ctypes.POINTER(u),
            ctypes.POINTER(p),
            ctypes.POINTER(p),
        ]
        self.lib.SecKeychainFindGenericPassword.restype = ctypes.c_int32
        self.lib.SecKeychainAddGenericPassword.argtypes = [
            p,
            u,
            p,
            u,
            p,
            u,
            p,
            ctypes.POINTER(p),
        ]
        self.lib.SecKeychainAddGenericPassword.restype = ctypes.c_int32
        self.lib.SecKeychainItemModifyAttributesAndData.argtypes = [p, p, u, p]
        self.lib.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
        self.lib.SecKeychainItemDelete.argtypes = [p]
        self.lib.SecKeychainItemDelete.restype = ctypes.c_int32
        self.lib.SecKeychainItemFreeContent.argtypes = [p, p]
        self.lib.SecKeychainItemFreeContent.restype = ctypes.c_int32
        self.core.CFRelease.argtypes = [p]
        self.core.CFRelease.restype = None

    def _find(self, name):
        account = name.encode("ascii")
        size, data, item = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_void_p()
        status = self.lib.SecKeychainFindGenericPassword(
            None,
            len(self.service),
            self.service,
            len(account),
            account,
            ctypes.byref(size),
            ctypes.byref(data),
            ctypes.byref(item),
        )
        if status == -25300:
            return None, None
        if status:
            raise _VaultFailure("Keychain failed")
        try:
            value = ctypes.string_at(data, size.value).decode("ascii")
        except BaseException:
            if item:
                self.core.CFRelease(item)
            raise
        finally:
            self.lib.SecKeychainItemFreeContent(None, data)
        return item, value

    def load(self, name):
        item, value = self._find(name)
        if item:
            self.core.CFRelease(item)
        return value

    def save(self, name, value):
        item, _ = self._find(name)
        raw, account = value.encode("ascii"), name.encode("ascii")
        if item:
            try:
                status = self.lib.SecKeychainItemModifyAttributesAndData(
                    item, None, len(raw), raw
                )
            finally:
                self.core.CFRelease(item)
        else:
            status = self.lib.SecKeychainAddGenericPassword(
                None,
                len(self.service),
                self.service,
                len(account),
                account,
                len(raw),
                raw,
                None,
            )
        if status:
            raise _VaultFailure("Keychain failed")

    def delete(self, name):
        item, _ = self._find(name)
        if item:
            try:
                status = self.lib.SecKeychainItemDelete(item)
                if status and status != -25300:
                    raise _VaultFailure("Keychain failed")
            finally:
                self.core.CFRelease(item)


class _Linux:
    def __init__(self, root, key):
        self.key = key
        self.executable = shutil.which("secret-tool")
        if not self.executable:
            raise _VaultFailure("Secret Service unavailable (secret-tool not found)")

    def _run(self, operation, name, value=None):
        args = [self.executable, operation]
        if operation == "store":
            args += ["--label=Loreport device credential"]
        args += ["application", "loreport", "identity", self.key, "entry", name]
        return subprocess.run(
            args,
            input=value,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )

    def save(self, name, value):
        result = self._run("store", name, value.encode("ascii"))
        if result.returncode:
            raise _VaultFailure("Secret Service failed")

    def load(self, name):
        result = self._run("lookup", name)
        if result.returncode == 1 and not result.stderr and not result.stdout:
            # secret-tool uses status 1 for both a miss and some failures. Check
            # a fresh, separate item before accepting the miss as meaningful.
            check = "check-" + secrets.token_hex(32)
            value = "at1_" + secrets.token_urlsafe(32)
            try:
                self.save(check, value)
                found = self._run("lookup", check)
                if (
                    found.returncode
                    or found.stderr
                    or found.stdout.rstrip(b"\n") != value.encode("ascii")
                ):
                    raise _VaultFailure("Secret Service failed")
            finally:
                self.delete(check)
            return None
        if result.returncode or result.stderr:
            raise _VaultFailure("Secret Service failed")
        return result.stdout.rstrip(b"\n").decode("ascii")

    def delete(self, name):
        result = self._run("clear", name)
        if result.returncode or result.stderr:
            raise _VaultFailure("Secret Service failed")


class Store:
    """Store one device token. The caller holds the identity directory lock."""

    def __init__(self, root: Path):
        try:
            root = Path(os.path.abspath(root))
            if not _IDENTITY.fullmatch(root.name) or not root.is_dir():
                raise ValueError("invalid identity")
            # Include location as well as identity, so distinct installations cannot collide.
            normalized = os.path.normcase(os.path.realpath(root))
            key = hashlib.sha256(os.fsencode(normalized)).hexdigest()
            backend = (
                _Windows
                if sys.platform == "win32"
                else _Mac
                if sys.platform == "darwin"
                else _Linux
                if sys.platform.startswith("linux")
                else None
            )
            if backend is None:
                raise _VaultFailure("unsupported platform")
            self._backend = backend(root, key)
        except _VaultFailure as exc:
            raise BridgeError(f"{exc}; {_ERROR} ({_FALLBACK_HINT})") from None
        except Exception:
            raise BridgeError(_ERROR) from None

    def save(self, token: str):
        try:
            if not _valid(token):
                raise ValueError("invalid token")
            self._backend.save("device", token)
        except _VaultFailure as exc:
            raise BridgeError(f"{exc}; {_ERROR} ({_FALLBACK_HINT})") from None
        except Exception:
            raise BridgeError(_ERROR) from None

    def load(self) -> str | None:
        try:
            token = self._backend.load("device")
            if token is not None and not _valid(token):
                raise ValueError("invalid token")
            return token
        except _VaultFailure as exc:
            raise BridgeError(f"{exc}; {_ERROR} ({_FALLBACK_HINT})") from None
        except Exception:
            raise BridgeError(_ERROR) from None

    def delete(self):
        try:
            self._backend.delete("device")
        except _VaultFailure as exc:
            raise BridgeError(f"{exc}; {_ERROR} ({_FALLBACK_HINT})") from None
        except Exception:
            raise BridgeError(_ERROR) from None

    def probe(self):
        try:
            name = secrets.token_hex(32)
            value = "at1_" + secrets.token_urlsafe(32)
            try:
                self._backend.save(name, value)
                if self._backend.load(name) != value:
                    raise _VaultFailure("probe mismatch")
            finally:
                self._backend.delete(name)
            if self._backend.load(name) is not None:
                raise _VaultFailure("probe cleanup failed")
        except _VaultFailure as exc:
            raise BridgeError(f"{exc}; {_ERROR} ({_FALLBACK_HINT})") from None
        except Exception:
            raise BridgeError(_ERROR) from None
