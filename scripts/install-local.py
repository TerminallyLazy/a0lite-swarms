#!/usr/bin/env python3
"""Copy the plugin to Lite's personal config without overwriting an existing install."""

import json
import os
import shutil
import tempfile
from pathlib import Path


def main():
    source = Path(__file__).resolve().parents[1]
    manifest = json.loads((source / "plugin.json").read_text(encoding="utf-8"))
    home = Path(os.environ.get("A0LITE_HOME") or Path.home() / ".a0lite")
    target = home / "config/.a0lite/plugins/terminallylazy/a0lite_swarms"
    if target.exists() or target.is_symlink():
        raise SystemExit(f"Already present, left untouched: {target}")
    legacy = target.with_name("pi_swarm")
    if legacy.exists() or legacy.is_symlink():
        raise SystemExit(f"An earlier installation also provides /swarm. Finish active teams and remove {legacy} before installing.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent.parent.parent) as staging:
        folder = Path(staging) / target.name
        folder.mkdir(mode=0o700)
        for name in ("plugin.json", "LICENSE", "NOTICE", "README.md", "CONTRIBUTING.md"):
            shutil.copyfile(source / name, folder / name)
        for name in ("extensions", "swarm", "prompts", "examples", "docs"):
            shutil.copytree(source / name, folder / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        folder.rename(target)
    print(f"Installed {manifest['title']} {manifest['version']} at {target}")
    print("Open a0lite or run /reload, then /swarm help.")


if __name__ == "__main__":
    main()
