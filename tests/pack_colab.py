"""Pack the source-only test payload for the hosted Colab acceptance notebook."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


FILES = (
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
    "tests/acceptance_external.py",
)


def pack(output, campaign=False, open_table=False):
    root = Path(__file__).resolve().parents[1]
    names = (*FILES, "tests/campaign_colab.py") if campaign or open_table else FILES
    if open_table:
        names = (*names, "tests/open_table_colab.py")
    paths = [root / name for name in names]
    if any(not path.is_file() or path.resolve() != path for path in paths):
        raise ValueError(
            "The acceptance sources must be regular files in this repository"
        )
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        for name, path in zip(names, paths):
            archive.write(path, name)
        archive.writestr("tests/__init__.py", "")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="Path to a new ZIP file"
    )
    parser.add_argument(
        "--campaign", action="store_true", help="Add the dual-seat campaign driver"
    )
    parser.add_argument(
        "--open-table",
        action="store_true",
        help="Add the open-ended dual-seat table driver",
    )
    args = parser.parse_args()
    pack(args.output, args.campaign, args.open_table)
    print(args.output.resolve())
