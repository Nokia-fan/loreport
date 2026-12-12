import os
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from bridge import persona_files as files


def _ordinary_temp_parent():
    if os.name != "nt":
        return None
    repo = Path(__file__).resolve().parents[1]
    if not any(part.startswith(".") or part.lower() == "appdata" for part in repo.parts):
        return repo
    home = Path.home()
    if not any(part.startswith(".") or part.lower() == "appdata" for part in home.parts):
        return home
    return repo


class PersonaFilesTests(unittest.TestCase):
    def setUp(self):
        # The Windows default temp directory is inside the protected AppData tree.
        ordinary_parent = _ordinary_temp_parent()
        temporary = tempfile.TemporaryDirectory(dir=ordinary_parent)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / "home"
        self.directory = self.home / "Documents" / "character"
        self.master = self.put(self.directory / "人物.md", b"master")
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def rejected(self, operation, match=None):
        with self.assertRaises(files.CardError) as caught:
            operation()
        self.assertNotIn(str(self.base), str(caught.exception))
        if match:
            self.assertIn(match, str(caught.exception))

    def test_card_is_literal_and_readers_have_independent_budgets(self):
        content = "引用[缺失或受保护文件](../unreadable.txt)\r\n人物设定\r\n"
        self.master.write_bytes(content.encode("utf-8-sig"))
        card = files.load_card(self.master)
        self.assertEqual(card.text, content)
        self.assertEqual(card.warning, "")
        self.assertEqual(card.path, self.master)
        self.assertTrue(card.path.is_absolute())

        for relative, data in (
            ("note/Tone.MD", "语气\r\n"),
            ("note/a.txt", "txt"),
            ("note/setting.json", "invalid JSON remains literal"),
            ("note/story.yaml", "literal YAML"),
            ("note/scene.yml", "scene"),
        ):
            with self.subTest(relative=relative):
                self.put(self.directory / relative, data.encode("utf-8-sig"))
                reader = files.DocumentReader(card)
                self.assertEqual(reader.read("./" + relative.replace("/", "\\")), data)
                self.assertEqual(reader.count, 1)

    def test_general_and_sensitive_locations_read_only_master(self):
        blocked = self.home / "Documents" / "state"
        for parent in (
            self.home,
            self.home / "Desktop",
            self.home / "Documents",
            self.home / "Downloads",
            self.home / "文档",
            self.home / ".dsh",
            self.home / ".byoh" / "room",
            self.home / ".byoh-agents" / "room",
            self.home / "AppData" / "Local",
            blocked,
            blocked / "seat",
        ):
            with self.subTest(parent=parent):
                path = self.put(parent / "master.md", b"master")
                self.put(parent / "notes.md", b"private sibling")
                card = files.load_card(path, blocked_roots=(str(blocked) + os.sep,))
                self.assertEqual(card.text, "master")
                self.assertIn("仅可读取主卡", card.warning)
                reader = files.DocumentReader(card)
                self.rejected(lambda: reader.read("notes.md"), "移到独立")
                self.assertEqual(reader.count, 1)

        root = Path(self.base.anchor)
        self.assertTrue(files._protected_location(root, (), broad=True))
        self.assertIn(
            "仅可读取主卡", files.load_card(self.master, blocked_roots=(root,)).warning
        )
        self.assertEqual(files.load_card(self.master).warning, "")

    def test_dedicated_subdirectory_can_be_named_documents(self):
        for name in ("文档", "Documents"):
            nested = self.directory / name
            card = files.load_card(self.put(nested / "master.md", b"master"))
            self.put(nested / "notes.md", b"attached")
            self.assertFalse(card.warning)
            self.assertEqual(files.DocumentReader(card).read("notes.md"), "attached")
        shallow = Path(self.base.anchor) / "Downloads"
        self.assertTrue(files._protected_location(shallow, (), broad=True))

    def test_document_paths_cannot_enter_restricted_subtrees(self):
        blocked = self.directory / "runtime"
        card = files.load_card(self.master, blocked_roots=(blocked,))
        for relative in (
            "runtime/sub/inner.md",
            ".hidden/rules.txt",
            "docs/.env.yml",
            "docs/credentials.backup.txt",
            "docs/API_KEY.txt",
            "docs/Private Keys/key.txt",
            "AppData/note.txt",
        ):
            with self.subTest(relative=relative):
                self.put(self.directory / relative, b"private")
                reader = files.DocumentReader(card)
                self.rejected(lambda: reader.read(relative), "受保护")
                self.assertEqual(reader.count, 1)

        for name in (".hidden.md", "credential.json", "passwords.yaml", "passwd.txt"):
            self.rejected(
                lambda: files.load_card(self.put(self.directory / name, b"private")),
                "受保护",
            )

    def test_rejects_escape_forms_and_unsafe_filenames(self):
        for relative in (
            "../outside.md",
            "note/../inside.md",
            "note\\..\\outside.md",
            "/outside.md",
            "\\outside.md",
            "C:outside.md",
            "C:/outside.md",
            r"C:\outside.md",
            r"\\server\share\outside.md",
            r"\\?\C:\outside.md",
            r"\\.\C:\outside.md",
            "note.md:stream.txt",
            "nul.txt",
            "LPT¹.log.txt",
            "COM1/file.txt",
            "note.txt/",
            "note. /file.txt",
            "note.txt/.",
            "\x00.txt",
            "",
            None,
        ):
            with self.subTest(relative=relative):
                reader = files.DocumentReader(files.load_card(self.master))
                self.rejected(lambda: reader.read(relative), "相对文件路径")

        for name in (
            r"\\server\share\master.md",
            "C:master.md",
            "x.md:stream.txt",
            "nul.md",
            "../x.md",
        ):
            with self.subTest(name=name):
                self.rejected(lambda: files.load_card(name), "本地文件路径")

    def test_byte_limits_include_bom_and_count_denied_attempts(self):
        self.master.write_bytes(b"x" * files.MAX_CARD_BYTES)
        self.assertEqual(len(files.load_card(self.master).text), files.MAX_CARD_BYTES)
        self.master.write_bytes(b"x" * (files.MAX_CARD_BYTES + 1))
        self.rejected(lambda: files.load_card(self.master), "24 KiB")

        self.master.write_bytes(b"master")
        doc = self.put(self.directory / "full.md", b"x" * files.MAX_DOCUMENT_BYTES)
        card = files.load_card(self.master)
        reader = files.DocumentReader(card)
        for _ in range(3):
            self.assertEqual(len(reader.read(doc.name)), files.MAX_DOCUMENT_BYTES)
        self.rejected(lambda: reader.read(doc.name), "48 KiB")
        self.rejected(lambda: reader.read(doc.name), "最多尝试读取 4 次")
        self.assertEqual(reader.count, files.MAX_DOCUMENT_READS)

        reader = files.DocumentReader(card)
        self.rejected(lambda: reader.read("missing.md"), "确认文件存在")
        self.rejected(lambda: reader.read("credential.json"), "受保护")
        doc.write_bytes(b"\xef\xbb\xbf" + b"x" * (files.MAX_DOCUMENT_BYTES - 2))
        self.rejected(lambda: reader.read(doc.name), "16 KiB")
        doc.write_bytes(b"\xef\xbb\xbf" + b"x" * (files.MAX_DOCUMENT_BYTES - 3))
        self.assertEqual(len(reader.read(doc.name)), files.MAX_DOCUMENT_BYTES - 3)
        self.rejected(lambda: reader.read(doc.name), "最多尝试读取 4 次")

        reader = files.DocumentReader(card)
        for _ in range(3):
            reader.read(doc.name)
        small = self.put(self.directory / "small.md", b"x" * 10)
        self.rejected(lambda: reader.read(small.name), "48 KiB")

    def test_only_plain_utf8_text_with_supported_extensions(self):
        card = files.load_card(self.master)
        for name, content, error in (
            ("invalid.txt", b"\xff", "UTF-8"),
            ("binary.md", b"a\x00b", "二进制"),
            ("wrong.exe", b"a", "文本文件"),
        ):
            with self.subTest(name=name):
                path = self.put(self.directory / name, content)
                self.rejected(lambda: files.load_card(path), error)
                self.rejected(lambda: files.DocumentReader(card).read(name), error)
        (self.directory / "folder.md").mkdir()
        self.rejected(lambda: files.DocumentReader(card).read("folder.md"))

    def test_hard_links_do_not_open_as_master_or_documents(self):
        card = files.load_card(self.master)
        outside = self.put(self.base / "outside.md", b"private")
        alias = self.directory / "alias.md"
        try:
            os.link(outside, alias)
        except OSError as error:
            self.skipTest(f"hard links unavailable ({error.errno})")
        self.rejected(lambda: files.load_card(alias), "硬链接")
        self.rejected(lambda: files.DocumentReader(card).read(alias.name), "硬链接")

    def test_symlinked_file_and_parents_do_not_open(self):
        card = files.load_card(self.master)
        outside = self.put(self.base / "outside" / "document.md", b"private")
        file_alias = self.directory / "alias.md"
        directory_alias = self.directory / "alias"
        try:
            file_alias.symlink_to(outside)
            directory_alias.symlink_to(outside.parent, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"symlinks unavailable ({error.errno})")
        for path in (file_alias, directory_alias / outside.name):
            self.rejected(lambda: files.load_card(path), "链接")
            self.rejected(
                lambda: files.DocumentReader(card).read(
                    path.relative_to(self.directory).as_posix()
                ),
                "链接",
            )

    @unittest.skipUnless(os.name == "nt", "Windows reparse point")
    def test_windows_junction_parent_is_rejected(self):
        import _winapi

        card = files.load_card(self.master)
        outside = self.put(self.base / "outside" / "document.md", b"private")
        junction = self.directory / "junction"
        try:
            _winapi.CreateJunction(str(outside.parent), str(junction))
        except OSError as error:
            self.skipTest(f"junction unavailable ({error.errno})")
        self.addCleanup(junction.rmdir)
        self.rejected(lambda: files.load_card(junction / outside.name), "重解析点")
        self.rejected(
            lambda: files.DocumentReader(card).read("junction/document.md"), "重解析点"
        )

    @unittest.skipUnless(os.name == "nt", "Windows filesystem attributes")
    def test_windows_hidden_files_and_directories(self):
        import ctypes

        kernel = ctypes.windll.kernel32
        hidden_file = self.put(self.directory / "hidden.md", b"private")
        hidden_dir = self.put(
            self.directory / "hidden" / "master.md", b"configured master"
        )
        self.assertTrue(
            kernel.SetFileAttributesW(str(hidden_file), stat.FILE_ATTRIBUTE_HIDDEN)
        )
        self.assertTrue(
            kernel.SetFileAttributesW(
                str(hidden_dir.parent), stat.FILE_ATTRIBUTE_HIDDEN
            )
        )
        card = files.load_card(self.master)
        self.rejected(
            lambda: files.DocumentReader(card).read(hidden_file.name), "受保护"
        )
        self.rejected(
            lambda: files.DocumentReader(card).read("hidden/master.md"), "受保护"
        )
        self.rejected(lambda: files.load_card(hidden_file), "受保护")
        self.assertIn("仅可读取主卡", files.load_card(hidden_dir).warning)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX special files")
    def test_fifo_does_not_block(self):
        fifo = self.directory / "pipe.txt"
        os.mkfifo(fifo)
        self.rejected(lambda: files.load_card(fifo), "普通文本文件")

    def test_replacing_master_parent_revokes_reader(self):
        card = files.load_card(self.master)
        self.directory.rename(self.directory.with_name("old-character"))
        self.put(self.directory / "note.md", b"replacement root")
        self.rejected(
            lambda: files.DocumentReader(card).read("note.md"), "仅可读取主卡"
        )

    def test_concurrent_calls_share_turn_limits(self):
        reader = files.DocumentReader(files.load_card(self.master))
        note = self.put(self.directory / "note.md", b"x" * files.MAX_DOCUMENT_BYTES)

        def read():
            try:
                return reader.read(note.name)
            except files.CardError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(lambda _: read(), range(6)))
        self.assertEqual(
            sum(len(value) == files.MAX_DOCUMENT_BYTES for value in outcomes), 3
        )
        self.assertEqual(sum("48 KiB" in value for value in outcomes), 1)
        self.assertEqual(sum("最多尝试读取 4 次" in value for value in outcomes), 2)
