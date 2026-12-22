"""Check the anonymous installation instructions against the deployed client package."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from zipfile import ZipFile

from server import make_server
from test_room import Player


class AgentDownloadTest(unittest.TestCase):
    def test_guide_installs_the_source_only_package_in_a_clean_home(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "agent home 猫🐱"
            home.mkdir()
            with make_server("127.0.0.1", 0, root / "site.sqlite3") as site:
                thread = threading.Thread(target=site.serve_forever, daemon=True)
                thread.start()
                try:
                    origin = f"http://127.0.0.1:{site.server_port}"
                    guest = Player(origin)
                    guide = guest.api("/agent/setup.md").decode()
                    manifest = guest.api("/agent/manifest.json")
                    self.assertIn(manifest["package"], guide)
                    script = re.search(
                        r"```python\n(.+?)\n```", guide.replace("\r\n", "\n"), re.S
                    )
                    self.assertIsNotNone(script)
                    installer = home / "download.py"
                    installer.write_text(
                        'import sys\nsys.stdout.reconfigure(encoding="gbk")\n' + script[1],
                        encoding="utf-8",
                    )
                    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
                    env.update(http_proxy="http://127.0.0.1:1", no_proxy="")
                    run = subprocess.run(
                        [sys.executable, "-I", installer, origin],
                        env=env,
                        cwd=home,
                        encoding="utf-8",
                        capture_output=True,
                        check=True,
                        timeout=20,
                    )
                finally:
                    site.shutdown()
                    thread.join()
            package = Path(run.stdout.strip())
            self.assertTrue(package.is_relative_to(home))
            self.assertEqual(
                hashlib.sha256(package.read_bytes()).hexdigest(), manifest["sha256"]
            )
            launch = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", package, "--help"],
                env=env,
                cwd=home,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(launch.returncode, 0, launch.stderr)
            with ZipFile(package) as archive:
                self.assertIsNone(archive.testzip())
                source = Path(__file__).resolve().parents[1]
                for name in archive.namelist():
                    if name not in ("__main__.py", "integrations/__init__.py"):
                        self.assertEqual(
                            archive.read(name), (source / name).read_bytes(), name
                        )
                self.assertEqual(
                    set(archive.namelist()),
                    {
                        "__main__.py",
                        "bridge/__init__.py",
                        "bridge/agent_setup.py",
                        "bridge/portable.py",
                        "bridge/wake.py",
                        "bridge/wake_transports.py",
                        "bridge/turn_context.py",
                        "bridge/encounter_guide.py",
                        "bridge/player_cards.py",
                        "bridge/story.py",
                        "bridge/story_digest.py",
                        "bridge/persona.py",
                        "bridge/persona_files.py",
                        "bridge/dsh.py",
                        "bridge/login.py",
                        "bridge/device.py",
                        "bridge/vault.py",
                        "bridge/deepseek_qq.py",
                        "bridge/qq_install.py",
                        "integrations/deepseek_qq/host.mjs",
                        "integrations/deepseek_qq/qq-bridge.patch",
                        "bridge/client.py",
                        "bridge/media.py",
                        "integrations/__init__.py",
                        "integrations/mcp_stdio.py",
                    },
                )
