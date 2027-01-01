#!/usr/bin/env python3
"""Copy VaultPlay's Python packages and resources into a fresh AppDir."""
import argparse
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parents[1]


def stage_app(appdir: Path) -> None:
    destination = appdir / "usr/bin"
    destination.mkdir(parents=True)
    source = ROOT / "src"
    for module in source.rglob("*.py"):
        target = destination / module.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(module, target)
    shutil.copytree(ROOT / "assets", destination / "assets")
    shutil.copy2(ROOT / "VERSION", destination / "VERSION")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("appdir", type=Path)
    stage_app(parser.parse_args().appdir)
