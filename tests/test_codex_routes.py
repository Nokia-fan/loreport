import contextlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from bridge import wake_transports as wake


THREAD = "841229ca-04cf-4fee-a3f2-8dcd528bb984"


def state_database(directory, model="test-model", provider="openai"):
    database = directory / "state_10.sqlite"
    with contextlib.closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE threads (id TEXT, model TEXT, model_provider TEXT)")
        db.execute("INSERT INTO threads VALUES (?, ?, ?)", (THREAD, model, provider))
        db.commit()
    return database


def directory_alias(alias, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(alias))
    else:
        alias.symlink_to(target, target_is_directory=True)


class CodexRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "codex"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "CODEX_HOME": str(self.home), "CODEX_THREAD_ID": THREAD,
        }, clear=True))

    def test_active_model_through_home_alias_and_normalized_preflight(self):
        directory_alias(self.root / "alias", self.root / "codex")
        alias = self.root / "alias"
        state_database(self.home)
        (self.home / "config.toml").write_text('model = "config-model"\n', encoding="utf-8")
        os.environ["CODEX_HOME"] = str(alias)
        self.assertEqual(wake.codex_session_model(), {"model": "test-model", "provider": "openai"})
        self.assertEqual(wake.codex_home(), self.home)
        with (
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", return_value=(0, b"", b"")) as child,
        ):
            route = wake.preflight({"agent": "codex", "home": str(alias), "model": "test-model"})
        self.assertEqual(route["home"], str(self.home))
        self.assertEqual(child.call_args.kwargs["codex_home"], str(self.home))
        self.assertEqual(wake._codex_route({"home": str(alias)}), (None, "config-model"))

    def test_active_model_through_trusted_sqlite_root_alias(self):
        storage = self.root / "storage"
        storage.mkdir()
        database_directory = storage / "db"
        database_directory.mkdir()
        state_database(database_directory)
        directory_alias(self.root / "alias", storage)
        sqlite_home = self.root / "alias" / "db"
        config = self.home / "config.toml"
        config.write_text(f"sqlite_home = {json.dumps(str(sqlite_home))}\n", encoding="utf-8")
        os.environ["CODEX_SQLITE_HOME"] = str(self.root / "not-selected")
        self.assertEqual(wake.codex_session_model(), {"model": "test-model", "provider": "openai"})
        config.unlink()
        os.environ["CODEX_SQLITE_HOME"] = str(sqlite_home)
        self.assertEqual(wake.codex_session_model(), {"model": "test-model", "provider": "openai"})

    def test_relative_sqlite_home_rejects_alias_and_parent_traversal(self):
        database_directory = self.root / "db"
        database_directory.mkdir()
        state_database(database_directory)
        directory_alias(self.home / "db-alias", database_directory)
        config = self.home / "config.toml"
        for location in ("db-alias", "../db"):
            with self.subTest(location=location):
                config.write_text(f"sqlite_home = {json.dumps(location)}\n", encoding="utf-8")
                self.assertIsNone(wake.codex_session_model())

    def test_metadata_rejects_nonlocal_roots_before_probing(self):
        nonlocal_root = r"\\loreport-test.invalid\share" if os.name == "nt" else "//loreport-test.invalid/share"
        with patch.object(Path, "resolve", wraps=Path.resolve) as resolve:
            os.environ["CODEX_HOME"] = nonlocal_root
            self.assertIsNone(wake.codex_session_model())
            resolve.assert_not_called()
        with (
            patch.dict(os.environ, {"CODEX_HOME": str(self.home)}),
            patch.object(Path, "resolve", return_value=Path(nonlocal_root)),
            patch.object(Path, "lstat") as inspect_leaf,
        ):
            self.assertIsNone(wake.codex_session_model())
            inspect_leaf.assert_not_called()
        with (
            patch.dict(os.environ, {"CODEX_HOME": str(self.home), "CODEX_SQLITE_HOME": nonlocal_root}),
            patch.object(Path, "glob") as find_databases,
        ):
            self.assertIsNone(wake.codex_session_model())
            find_databases.assert_not_called()

    def test_metadata_rejects_hard_linked_file_leaves(self):
        for leaf in ("config.toml", "state_10.sqlite", "state_10.sqlite-wal"):
            with self.subTest(leaf=leaf):
                fixture_home = self.root / leaf.replace(".", "-")
                fixture_home.mkdir()
                state_database(fixture_home)
                path = fixture_home / leaf
                if not path.exists():
                    path.write_bytes(b"")
                os.link(path, self.root / leaf)
                os.environ["CODEX_HOME"] = str(fixture_home)
                with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
                    self.assertIsNone(wake.codex_session_model())
                    connect.assert_not_called()

    def test_model_context_suffix_works_in_current_config_and_explicit_routes(self):
        model = "kimi/k3[1m]"
        state_database(self.home, model)
        (self.home / "config.toml").write_text(f"model = {json.dumps(model)}\n", encoding="utf-8")
        self.assertEqual(wake.codex_session_model(), {"model": model, "provider": "openai"})
        self.assertEqual(wake._codex_route({"agent": "codex"}), (None, model))
        wake.validate_config({"agent": "codex", "model": model, "provider": "openai"})
        with self.assertRaises(wake.WakeTransportError):
            wake.validate_config({"agent": "codex", "model": model, "provider": "kimi[1m]"})

    def test_model_rejects_unsafe_or_malformed_suffix_and_path_components(self):
        for model in (
            "kimi/k3[1m", "kimi/k3[]", "kimi/k3[1m][2m]", "kimi/k3[1*]",
            "kimi/k3[1 m]", "kimi/k3[1\nm]", "kimi/k3[1m]/other", "kimi/k3[1/m]",
            "kimi/../k3[1m]", "kimi/../k3", "kimi/./k3", "kimi//k3", "kimi/k3/",
        ):
            with self.subTest(model=model), self.assertRaises(wake.WakeTransportError):
                wake.validate_config({"agent": "codex", "model": model})

    def test_provider_rejects_unsafe_env_keys_and_preserves_ascii_aliases(self):
        settings = {"model_provider": "custom", "model_providers": {"custom": {}}}
        provider = settings["model_providers"]["custom"]
        for key in (
            "PATH", "home", "CODEX_HOME", "HTTP_PROXY", "Node_Options", "NODE_PATH",
            "PYTHONPATH", "BASH_ENV", "ENV", "LD_PRELOAD", "DyLd_LIBRARY_PATH",
            "GCONV_PATH", "my_kéy", "TOKEN=1", "TOKEN\n", "TOKEN-WITH-DASH",
        ):
            provider["env_key"] = key
            with self.subTest(key=key), self.assertRaises(wake.WakeTransportError):
                wake._codex_custom_provider(settings)
        provider["env_key"] = "VendorCredential_1"
        self.assertEqual(wake._codex_custom_provider(settings)["env_key"], "VendorCredential_1")

    @unittest.skipIf(os.name == "nt", "Windows environment keys are case-insensitive")
    def test_child_env_copies_only_named_posix_credential(self):
        with patch.dict(os.environ, {"VendorCredential": "named", "VENDORCREDENTIAL": "other"}):
            self.assertEqual(wake._child_env(("VendorCredential",))["VendorCredential"], "named")
            self.assertNotIn("VENDORCREDENTIAL", wake._child_env(("VendorCredential",)))
