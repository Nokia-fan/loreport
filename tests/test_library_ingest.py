import base64
import io
import stat
import struct
import unittest
import zipfile

from library_ingest import parse_upload, validate_paths


def encoded(raw):
    return base64.b64encode(raw).decode()


def file(name="a.md", raw=b"text"):
    return {"path": name, "base64": encoded(raw)}


class Stream(io.BytesIO):
    def seek(self, *args):
        raise io.UnsupportedOperation()


def archive(*items, compression=zipfile.ZIP_DEFLATED, stream=False):
    buf = Stream() if stream else io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for name, raw in items:
            z.writestr(name, raw)
    return buf.getvalue()


def upload(data):
    return parse_upload({"zip": encoded(data)})


class UploadTests(unittest.TestCase):
    def test_utf8(self):
        name = "资料/e\u0301.MD"
        text = "中文\n\t<script>alert(1)</script>\r\n"
        raw = text.encode("utf-8-sig")
        expected = {"资料/é.MD": text}
        self.assertEqual(parse_upload({"files": [file(name, raw)]}), expected)
        for mode in (0, 8):
            for stream in (False, True):
                data = archive((name, raw), ("资料/", b""), compression=mode, stream=stream)
                self.assertEqual(upload(data), expected)

    def test_inert_formats(self):
        files = [file("x." + ext, b"not: [parsed") for ext in ("txt", "json", "yaml", "yml", "csv")]
        self.assertEqual(len(parse_upload({"files": files})), 5)

    def test_request(self):
        for data in (
            None,
            [],
            {},
            {"files": []},
            {"files": [None]},
            {"files": [file()], "zip": ""},
            {"files": [dict(file(), url="")]},
            {"files": [dict(file(), base64="YQ==\n")]},
            {"files": [file(None)]},
            {"zip": []},
            {"zip": "abc"},
            {"zip": ""},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_upload(data)

    def test_paths(self):
        for path in (
            "../a.md",
            "a/../b.txt",
            "./a.txt",
            "/a.txt",
            "a\b.txt",
            "C:/a.md",
            "a:b.md",
            "a//b.txt",
            "a/.hidden/b.md",
            "AUX.TXT",
            "prn .csv",
            "LPT².txt",
            "__MACOSX/a.md",
            "a./b.md",
            "a/\x00.md",
            "a\u202e.md",
            "a／b.txt",
            "a\n.txt",
            "b.zip",
            "txt",
            "b.py",
            "a/" * 16 + "b.md",
            "a" * 238 + ".md",
            "\udfff.txt",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                parse_upload({"files": [file(), file(path)]})

    def test_collisions(self):
        for names in (
            ["a.md", "A.MD"],
            ["a.md", "ａ.md"],
            ["é.md", "e\u0301.md"],
            ["a.md", "a.md/b.txt"],
            ["a.md/b.txt", "A.md"],
            ["a/b.txt", "A/c.txt"],
        ):
            with self.subTest(names=names), self.assertRaises(ValueError):
                validate_paths(names)
            with self.assertRaises(ValueError):
                upload(archive(*[(name, b"") for name in names]))
        with self.assertRaises(ValueError):
            upload(archive(("a.md/", b""), ("a.md", b"")))

    def test_printable_format_notes(self):
        for raw in (b"GIF89a is a format", b"%PDF-1.4 notes"):
            expected = {"a.md": raw.decode()}
            self.assertEqual(parse_upload({"files": [file(raw=raw)]}), expected)
            self.assertEqual(upload(archive(("a.md", raw))), expected)

    def test_unix_execute_bits(self):
        folder = zipfile.ZipInfo("dir/")
        folder.create_system = 3
        folder.external_attr = (stat.S_IFDIR | 0o755) << 16
        self.assertEqual(upload(archive((folder, b""), ("dir/a.md", b"ok"))), {"dir/a.md": "ok"})
        info = zipfile.ZipInfo("a.md")
        info.create_system = 3
        for bit in (0o100, 0o010, 0o001):
            info.external_attr = (stat.S_IFREG | 0o644 | bit) << 16
            with self.assertRaises(ValueError):
                upload(archive((info, b"notes")))

    def test_binary(self):
        for raw in (b"\xff", b"null\x00", b"\x1b", b"%PDF-1.0", b"%PDF-1.4\n%%EOF", b"GIF89a\x01\x00", archive(("a.md", b""))):
            with self.assertRaises(ValueError):
                parse_upload({"files": [file(), file("bad.txt", raw)]})
            with self.assertRaises(ValueError):
                upload(archive(("bad.txt", raw)))

    def test_metadata(self):
        for attr in (stat.S_IFLNK << 16, stat.S_IFIFO << 16, 2, 4, 0x400, 0x10):
            info = zipfile.ZipInfo("a.md")
            info.external_attr = attr
            with self.assertRaises(ValueError):
                upload(archive((info, b"link")))
        info = zipfile.ZipInfo("a.md")
        info.extra = struct.pack("<HH", 0x7075, 0)
        with self.assertRaises(ValueError):
            upload(archive((info, b"")))

    def test_structure(self):
        data = archive(("a.md", b"abcd"), ("b.md", b"efgh"), compression=0)
        central = data.index(b"PK\x01\x02")
        second = data.index(b"PK\x01\x02", central + 1)
        for pos, value in (
            (central + 8, 1),
            (central + 10, 12),
            (second + 42, 0),
            (30, 98),
            (34, 65),
            (central + 46, 0),
            (6, 1),
        ):
            altered = bytearray(data)
            altered[pos] = value
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                upload(altered)
        for invalid in (data[:-1], data + b"!", b"MZ" + data, archive(("dir/", b"")), archive()):
            with self.assertRaises(ValueError):
                upload(invalid)

    def test_false_size(self):
        data = bytearray(archive(("a.md", b"a" * 100000)))
        pos = data.index(b"PK\x01\x02")
        for offset in (14, pos + 16):
            struct.pack_into("<I", data, offset, 0)
            struct.pack_into("<I", data, offset + 8, 0)
        with self.assertRaises(ValueError):
            upload(data)

    def test_limits(self):
        block = b"x" * 1048576
        files = [file(str(i) + ".md", block) for i in range(6)]
        self.assertEqual(len(parse_upload({"files": files})), 6)
        for batch in (
            files + [file()],
            [file("a.txt", block + b"x")],
            [file(f"{i}.md") for i in range(257)],
        ):
            with self.assertRaises(ValueError):
                parse_upload({"files": batch})
        with self.assertRaises(ValueError):
            upload(archive(*[(f"{i}.md", block) for i in range(13)]))
        with self.assertRaises(ValueError):
            upload(archive(("a.txt", block + b"x")))
        with self.assertRaises(ValueError):
            upload(archive(*[(f"{i}.md", b"") for i in range(257)]))
