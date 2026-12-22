"""Colab CLI notebook-kernel entry point for a source-only dual-seat acceptance."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


def run():
    content = Path("/content")
    if not content.is_dir() or not (
        os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU")
    ):
        raise RuntimeError("请在 Google Colab 托管 GPU 会话中运行")

    mode = os.environ.get("BYOH_TABLE_MODE", "open")
    modules = {"guided": "tests.campaign_colab", "open": "tests.open_table_colab"}
    if mode not in modules:
        raise ValueError("BYOH_TABLE_MODE 仅支持 guided 或 open")
    names = {
        "requirements.txt",
        "async_http.py",
        "runtime_bus.py",
        "room_runtime.py",
        "admin.py",
        "agent_accounts.py",
        "helpers.py",
        "campaign_library.py",
        "library_ingest.py",
        "media.py",
        "character_library.py",
        "bridge/media.py",
        "loreport_cli/__init__.py",
        "loreport_cli/helper.py",
        "loreport_cli/encounter.py",
        "loreport_cli/errors.py",
        "loreport_cli/transport.py",
        "server.py",
        "room.py",
        "storage.py",
        "game.py",
        "scenes.py",
        "tactical.py",
        "tactical_assets.py",
        "battle_rules.py",
        "encounters.py",
        "battle_effects.py",
        "encounter_reviews.py",
        "encounter_runtime.py",
        "scheduler.py",
        "bridge/__init__.py",
        "bridge/client.py",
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
        "web/agent-setup.md",
        "integrations/mcp_stdio.py",
        "tests/__init__.py",
        "tests/acceptance_external.py",
        "tests/campaign_colab.py",
    }
    if mode == "open":
        names.add("tests/open_table_colab.py")
    bundle = content / "byoh-campaign-source.zip"
    result = content / "byoh-campaign-results.zip"
    with tempfile.TemporaryDirectory(prefix="byoh-campaign-", dir=content) as temp:
        root = Path(temp)
        source, output = root / "source", root / "result"
        with ZipFile(bundle) as archive:
            members = archive.namelist()
            if (
                set(members) != names
                or len(members) != len(names)
                or archive.read("tests/__init__.py")
            ):
                raise ValueError(
                    "上传包内容与运行模式不符，请使用 tests/pack_colab.py 重新打包"
                )
            archive.extractall(source)
        output.mkdir()
        env = dict(
            os.environ, HF_HUB_DISABLE_IMPLICIT_TOKEN="1", PYTHONIOENCODING="utf-8"
        )
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
            cwd=source, env=env, check=True,
        )
        run = subprocess.run(
            [sys.executable, "-u", "-m", modules[mode], "--out", str(output)],
            cwd=source,
            env=env,
        )
        manifest = {
            "mode": mode,
            "source_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
            "exit_code": run.returncode,
        }
        with ZipFile(result, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            for name in (
                "full.html",
                "story.html",
                "summary.json",
                "trace.json",
                "transcript-public.json",
                "transcript-kp.json",
                "transcript-pl.json",
            ):
                if (output / name).is_file():
                    archive.write(output / name, name)
        print(f"云端导出文件 {result}", flush=True)
        run.check_returncode()


if __name__ == "__main__":
    run()
