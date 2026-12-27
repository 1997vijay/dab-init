"""Copy the asset templates (common, catalog, volume, job, workflows) into the project template.

The project template must be complete on its own for `databricks bundle init`, so it holds copies of the
assets' template/ trees under project/template/{{.project_name}}/. Edit an asset, then run:

    python scripts/sync_templates.py            # copy changed asset files into the project template
    python scripts/sync_templates.py --check    # list files that differ, exit 1 if any (the tests run this)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "dab_init" / "templates"
ASSETS = ("common", "catalog", "volume", "job", "workflows")
PROJECT = TEMPLATES / "project" / "template" / "{{.project_name}}"
IGNORED = {"__pycache__", ".pytest_cache", ".ruff_cache"}


def asset_files() -> list[tuple[Path, Path]]:
    """(source, destination) for every file of every asset template."""
    pairs: list[tuple[Path, Path]] = []
    seen: dict[Path, Path] = {}
    for asset in ASSETS:
        root = TEMPLATES / asset / "template"
        for src in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = src.relative_to(root)
            if IGNORED.intersection(rel.parts) or src.suffix == ".pyc":
                continue
            if rel in seen:
                raise SystemExit(f"{rel} comes from two assets: {seen[rel]} and {src}")
            seen[rel] = src
            pairs.append((src, PROJECT / rel))
    return pairs


def differences() -> list[Path]:
    return [dst for src, dst in asset_files() if not dst.is_file() or dst.read_bytes() != src.read_bytes()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="list differences instead of copying; exit 1 if any")
    args = parser.parse_args(argv)
    if args.check:
        stale = differences()
        for path in stale:
            print(f"out of date: {path.relative_to(TEMPLATES)}")
        if stale:
            print("Run: python scripts/sync_templates.py")
        return 1 if stale else 0
    copied = 0
    for src, dst in asset_files():
        if dst.is_file() and dst.read_bytes() == src.read_bytes():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        print(f"copied {dst.relative_to(TEMPLATES)}")
        copied += 1
    print(f"{copied} file(s) copied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
