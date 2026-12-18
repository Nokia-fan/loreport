"""Validate a whole virtual text upload in memory. No paths touch the host."""

import base64
import re
import stat
import struct
import unicodedata
import zlib

_MIB = 1024 * 1024
_INPUT = 6 * _MIB
_EXPANDED = 12 * _MIB
_FILES = 256
_RESERVED = re.compile(r"con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9]")
_EXTENSIONS = {"md", "txt", "json", "yaml", "yml", "csv"}
_BINARY = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]")


def _path(name, directory):
    if not isinstance(name, str) or not 0 < len(name) <= 240:
        raise ValueError("相对路径须为 1 至 240 个字符")
    name = unicodedata.normalize("NFC", name)
    parts = name.split("/")
    if len(parts) > 16 or len(name) > 240:
        raise ValueError("相对路径最多 16 层、240 个字符")
    for part in parts:
        safe = unicodedata.normalize("NFKC", part).casefold()
        if (
            not safe
            or safe != safe.strip()
            or safe.startswith(".")
            or safe.endswith(".")
            or any(c in r'<>:"/\|?*' or unicodedata.category(c).startswith("C") for c in safe)
            or _RESERVED.fullmatch(safe.partition(".")[0].rstrip())
            or safe in {"__macosx", "system volume information", "$recycle.bin"}
        ):
            raise ValueError("路径含隐藏项、保留名或非法字符，请使用 / 分隔的相对路径")
    if not directory and parts[-1].rpartition(".")[2].lower() not in _EXTENSIONS:
        raise ValueError("仅支持 .md、.txt、.json、.yaml、.yml 和 .csv 文本文件")
    if not directory and "." not in parts[-1]:
        raise ValueError("文本文件缺少扩展名")
    return name


class _Paths:
    def __init__(self):
        self.nodes = {}
        self.explicit = set()

    def add(self, name, directory=False):
        name = _path(name, directory)
        parent = ""
        for part in name.split("/"):
            parent = f"{parent}/{part}" if parent else part
            key = unicodedata.normalize("NFKC", parent).casefold()
            node = (parent, directory or parent != name)
            if self.nodes.setdefault(key, node) != node:
                raise ValueError("文件和目录冲突，或路径大小写、字符形式不一致")
        if name in self.explicit:
            raise ValueError("路径重复，请检查同名文件或目录")
        self.explicit.add(name)
        return name


def validate_paths(paths):
    """Validate file names together, including conflicts with implicit directories."""
    tree = _Paths()
    for name in paths:
        tree.add(name)


def _decode(value, limit):
    if not isinstance(value, str) or len(value) > 4 * ((limit + 2) // 3):
        raise ValueError("文件编码错误或超出大小限制（单文件 1 MiB，上传总计 6 MiB）")
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("上传内容不是有效的 Base64") from None
    if len(raw) > limit or base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("上传内容超出大小限制或 Base64 编码不规范")
    return raw


def _text(name, raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError(f"{name} 不是有效的 UTF-8 文本") from None
    # GIF image data contains control bytes. Its printable signature alone is prose too.
    if _BINARY.search(text) or re.match(r"%PDF-[0-9]\.[0-9](?:[\r\n]|\Z)|!<arch>\n", text):
        raise ValueError(f"{name} 含有二进制内容或控制字符")
    return text


def _folder(files):
    if not isinstance(files, list) or not 1 <= len(files) <= _FILES:
        raise ValueError("每次请上传 1 至 256 个文件")
    tree = _Paths()
    result = {}
    remaining = _INPUT
    for item in files:
        if not isinstance(item, dict) or item.keys() != {"path", "base64"}:
            raise ValueError("每个文件须提供相对路径和 Base64 内容")
        name = tree.add(item["path"])
        raw = _decode(item["base64"], min(_MIB, remaining))
        remaining -= len(raw)
        result[name] = _text(name, raw)
    return result


# Only classic single-volume ZIP. Inspect bounded records directly to avoid
# OS-dependent filename rewriting and truncation to untrusted declared sizes.
_END = struct.Struct("<4s4H2IH")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_LOCAL = struct.Struct("<4s5H3I2H")
_BAD = "ZIP 结构无效、记录冲突或使用了不支持的格式"


def _extra(data):
    # Timestamp and owner metadata only. No ZIP64, alternate paths or links.
    seen = set()
    if len(data) > 4096:
        raise ValueError(_BAD)
    pos = 0
    while pos < len(data):
        tag, length = struct.unpack_from("<HH", data, pos)
        pos += 4 + length
        if tag not in {0x000A, 0x5455, 0x7875, 0x7855} or tag in seen or pos > len(data):
            raise ValueError(_BAD)
        seen.add(tag)


def _inflate(payload, method, size, crc):
    if method == 8:
        stream = zlib.decompressobj(-15)
        raw = stream.decompress(payload, size + 1)
        if not stream.eof or stream.unused_data or stream.unconsumed_tail:
            raise ValueError(_BAD)
    else:
        raw = payload
    if len(raw) != size or zlib.crc32(raw) != crc:
        raise ValueError("ZIP 文件长度或校验和错误")
    return raw


def _archive(data):
    end = len(data) - _END.size
    signature, disk, start, entries, count, length, offset, comment = _END.unpack_from(data, end)
    if (
        signature != b"PK\x05\x06"
        or disk
        or start
        or comment
        or entries != count
        or not 1 <= count <= 512
        or length > 512 * 1024
        or offset + length != end
    ):
        raise ValueError("请上传无注释、未分卷的普通 ZIP，含目录最多 512 项，目录表最多 512 KiB")
    tree = _Paths()
    records = []
    total = files = 0
    pos = offset
    for _ in range(count):
        (
            sig,
            made,
            version,
            flags,
            method,
            time,
            date,
            crc,
            packed,
            size,
            n,
            extra,
            note,
            volume,
            internal,
            attrs,
            local,
        ) = _CENTRAL.unpack_from(data, pos)
        pos += _CENTRAL.size
        if (
            sig != b"PK\x01\x02"
            or volume
            or version > 20
            or method not in (0, 8)
            or flags & ~(0x808 | (6 if method == 8 else 0))
        ):
            raise ValueError("仅支持未加密的普通 ZIP（存储或 Deflate 压缩）")
        if not 1 <= n <= 964 or pos + n + extra + note > end:
            raise ValueError(_BAD)
        filename = data[pos : pos + n]
        _extra(data[pos + n : pos + n + extra])
        pos += n + extra + note
        directory = filename.endswith(b"/")
        mode = attrs >> 16
        kind = stat.S_IFMT(mode)
        if not directory and made >> 8 == 3 and mode & 0o111:
            raise ValueError("ZIP 中不得包含可执行文件")
        if (
            kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
            or attrs & 0x40E
            or (attrs & 0x10 and not directory)
            or (directory and size)
        ):
            raise ValueError("ZIP 中不得包含链接、隐藏项、系统文件或特殊文件")
        name = filename.decode("utf-8" if flags & 0x800 else "ascii")
        name = tree.add(name.removesuffix("/"), directory)
        if not directory:
            files += 1
            if files > _FILES:
                raise ValueError("每次最多上传 256 个文件")
        if method == 0 and packed != size:
            raise ValueError(_BAD)
        total += size
        if size > _MIB or total > _EXPANDED:
            raise ValueError("ZIP 解压后单文件最多 1 MiB，总计最多 12 MiB")
        records.append(
            (local, (version, flags, method, time, date), filename, (crc, packed, size), name, directory)
        )
    if pos != end:
        raise ValueError(_BAD)

    # Require exact coverage from byte zero to the central directory. This
    # excludes overlapping entries, prepended executables and unlisted data.
    records.sort(key=lambda record: record[0])
    pos = 0
    result = {}
    for local, header, filename, sizes, name, directory in records:
        if local != pos:
            raise ValueError(_BAD)
        fields = _LOCAL.unpack_from(data, local)
        pos += _LOCAL.size
        n, extra = fields[-2:]
        if fields[0] != b"PK\x03\x04" or fields[1:6] != header or data[pos : pos + n] != filename:
            raise ValueError(_BAD)
        _extra(data[pos + n : pos + n + extra])
        pos += n + extra
        crc, packed, size = sizes
        stop = pos + packed
        if stop > offset:
            raise ValueError(_BAD)
        payload = data[pos:stop]
        pos = stop
        if header[1] & 8:
            if fields[6:9] not in ((0, 0, 0), sizes):
                raise ValueError(_BAD)
            if data.startswith(b"PK\x07\x08", pos):
                pos += 4
            if struct.unpack_from("<III", data, pos) != sizes:
                raise ValueError(_BAD)
            pos += 12
        elif fields[6:9] != sizes:
            raise ValueError(_BAD)
        raw = _inflate(payload, header[2], size, crc)
        if not directory:
            result[name] = _text(name, raw)
    if pos != offset or not result:
        raise ValueError("ZIP 为空或文件记录不完整")
    return result


def parse_upload(data: dict) -> dict[str, str]:
    if isinstance(data, dict) and data.keys() == {"files"}:
        return _folder(data["files"])
    if isinstance(data, dict) and data.keys() == {"zip"}:
        try:
            return _archive(_decode(data["zip"], _INPUT))
        except (struct.error, UnicodeError, zlib.error):
            raise ValueError("ZIP 已损坏或文件名不是 UTF-8 编码") from None
    raise ValueError("请提供文件列表或一个 ZIP 压缩包")
