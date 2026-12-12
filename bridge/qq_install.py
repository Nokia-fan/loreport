"""Install the optional, version-checked QQ Bridge hooks without touching its live settings."""

from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
from importlib.resources import files

from . import client


EXPECTED_VERSION = "Derpyu520/qq-bridge 0.2.1-r1"


def install(root, *, check_only=False):
    resources = files("integrations").joinpath("deepseek_qq")
    module = resources.joinpath("host.mjs").read_bytes()
    patch = resources.joinpath("qq-bridge.patch").read_bytes()
    destination = root / "src/byoh-host.mjs"
    entry = root / "src/bridge.js"
    state = root / "state/byoh-config"
    client.check_path(entry, file=True)
    client.check_path(destination, file=True)
    includes = ["--include=src/bridge.js"]
    harness = root / "scripts/audit-bridge-harness.mjs"
    client.check_path(harness, file=True)
    if harness.is_file():
        includes.append("--include=scripts/audit-bridge-harness.mjs")
    # A portable QQ source tree can live below another Git checkout. Match patch paths
    # against this root even when it has no .git of its own.
    git_env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"):
        git_env.pop(key, None)
    git_env["GIT_CEILING_DIRECTORIES"] = str(root.parent)

    def has_hooks():
        marker = b"import { createTableHost }"
        return marker in entry.read_bytes() and (
            not harness.is_file() or marker in harness.read_bytes()
        )

    def git_apply(*options):
        try:
            return (
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(root),
                        "apply",
                        "--whitespace=nowarn",
                        *includes,
                        *options,
                        "-",
                    ],
                    input=patch,
                    env=git_env,
                    capture_output=True,
                    timeout=25,
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            raise client.BridgeError("QQ Bridge 适配安装需要可用的 Git。") from None

    with contextlib.nullcontext() if check_only else client.directory_lock(state):
        hooked = has_hooks() and git_apply("--reverse", "--check")
        if not hooked and not git_apply("--check"):
            raise client.BridgeError(
                f"此版本的 QQ Bridge 接口有变化（预期版本：{EXPECTED_VERSION}）；未应用适配补丁。"
            )
        fingerprint = hashlib.sha256(module).hexdigest()
        stamp = state / "host-sha256.json"
        previous = destination.read_bytes() if destination.is_file() else None
        if previous is not None and previous != module:
            if (
                client.load_json(stamp, limit=256)
                != hashlib.sha256(previous).hexdigest()
            ):
                raise client.BridgeError("本机 byoh-host.mjs 已修改，保留该文件。")
        if check_only:
            return {
                "ok": True,
                "compatible": True,
                "installed": hooked and previous == module,
                "expectedVersion": EXPECTED_VERSION,
            }
        if previous != module:
            with client.atomic_file(destination, binary=True) as f:
                f.write(module)
        if not hooked and not git_apply():
            if previous is None:
                client.remove_file(destination)
            elif previous != module:
                with client.atomic_file(destination, binary=True) as f:
                    f.write(previous)
            raise client.BridgeError("QQ Bridge 源文件已变化，适配补丁未写入。")
        if not has_hooks() or not git_apply("--reverse", "--check"):
            raise client.BridgeError("QQ Bridge 适配写入后未通过核对，请检查程序目录。")
        client.atomic_json(stamp, fingerprint)
        return {
            "ok": True,
            "installed": True,
            "changed": not hooked or previous != module,
        }
