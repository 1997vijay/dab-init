"""Bring a tuned Genie space back into git (written by dab-init).

    python tools/genie_sync.py NAME --space-id SPACE_ID [-t dev] [--from CATALOG.SCHEMA]

Run it in the bundle folder after tuning the space in the dev UI. It exports the space with
`databricks bundle generate genie-space`, puts ${var.catalog} and the schema reference back where the dev
names are, and rewrites the definition in resources/NAME.genie.yml (everything after the genie_sync marker).
The dev names come from `databricks bundle summary` (deploy to dev first) or from --from.
Nothing is written when a step fails or a dev-only name is left over.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MARKER = re.compile(r"^(?P<indent> *)# genie_sync: tables use \$\{var\.catalog\}\.(?P<ref>[^;\s]+);")
RESOURCE_REF = re.compile(r"^\$\{resources\.schemas\.([A-Za-z_][\w-]*)\.name\}$")
EXPORT_DIR = Path("build") / "genie"


class SyncError(Exception):
    """A step failed; the message says what to do."""


def _databricks() -> str:
    return shutil.which("databricks") or "databricks"


def _last_lines(proc: subprocess.CompletedProcess) -> str:
    text = "\n".join(part for part in (proc.stderr, proc.stdout) if part).strip()
    return "\n  ".join(text.splitlines()[-5:])


def _dev_names(ref: str, target: str, given: str | None, run) -> tuple[str, str]:
    """(catalog, schema) as deployed in the target."""
    if given:
        catalog, _, schema = given.partition(".")
        if not catalog or not schema:
            raise SyncError("--from takes CATALOG.SCHEMA, for example dev.dev_jdoe_orders_feed.")
        return catalog, schema
    cmd = [_databricks(), "bundle", "summary", "-t", target, "-o", "json"]
    proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SyncError(f"Could not read the {target} deployment ({' '.join(cmd[1:])} failed):\n  "
                        f"{_last_lines(proc)}\nDeploy first: databricks bundle deploy -t {target}, or pass "
                        "--from CATALOG.SCHEMA.")
    try:
        summary = json.loads(proc.stdout)
        variables = summary.get("variables") or {}

        def value(name: str) -> str:
            entry = variables[name]
            return str(entry.get("value", entry.get("default")) if isinstance(entry, dict) else entry)

        catalog = value("catalog")
        match = RESOURCE_REF.match(ref)
        if match:
            schema = str(summary["resources"]["schemas"][match.group(1)]["name"])
        elif ref == "${var.schema}":
            schema = value("schema")
        else:
            raise SyncError(f"The marker's schema reference {ref} is neither a schema resource nor ${{var.schema}}; "
                            "pass --from CATALOG.SCHEMA.")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SyncError("Could not find the catalog and schema in `databricks bundle summary`; pass --from "
                        "CATALOG.SCHEMA (as deployed, for example dev.dev_jdoe_orders_feed).") from None
    return catalog, schema


def _export(name: str, space_id: str, run) -> dict:
    path = EXPORT_DIR / f"{name}.geniespace.json"
    if path.exists():
        path.unlink()                                    # never read an older export
    cmd = [_databricks(), "bundle", "generate", "genie-space", "--existing-id", space_id, "--key", name,
           "-s", str(EXPORT_DIR), "-d", str(EXPORT_DIR), "--force"]
    proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SyncError(f"Export failed ({' '.join(cmd[1:4])}):\n  {_last_lines(proc)}")
    if not path.is_file():
        raise SyncError(f"The export did not write {path.as_posix()}; check the space ID and the key {name}.")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise SyncError(f"{path.as_posix()} is not JSON: {exc}") from None


def _restore(definition, catalog: str, schema: str, ref: str):
    """The definition with <catalog>.<schema>. and <catalog>.x.y names turned back into references."""
    full = re.compile(r"(?<![\w.$`])" + re.escape(catalog) + r"\." + re.escape(schema) + r"\.", re.I)
    three_part = re.compile(r"(?<![\w.$`])" + re.escape(catalog) + r"\.(?=[A-Za-z_]\w*\.[A-Za-z_]\w*)", re.I)

    def fix(value):
        if isinstance(value, str):
            value = full.sub(lambda _: "${var.catalog}." + ref + ".", value)
            return three_part.sub(lambda _: "${var.catalog}.", value)
        if isinstance(value, list):
            return [fix(v) for v in value]
        if isinstance(value, dict):
            return {k: fix(v) for k, v in value.items()}
        return value

    return fix(definition)


def _left_over(definition, schema: str, ref: str) -> list[str]:
    """Strings that still name the dev-only schema (only a schema resource has one: development mode renames it)."""
    if not RESOURCE_REF.match(ref):
        return []
    word = re.compile(r"(?<![\w$])" + re.escape(schema) + r"(?!\w)", re.I)
    found = []

    def walk(value):
        if isinstance(value, str) and word.search(value.replace(ref, "")):   # the reference names the key itself
            found.append(value.strip())
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)

    walk(definition)
    return found


def _rewrite(path: Path, definition: dict) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    at = next(i for i, line in enumerate(lines) if MARKER.match(line))
    indent = MARKER.match(lines[at]).group("indent")
    body = json.dumps(definition, indent=2, ensure_ascii=False).splitlines()
    new = lines[:at + 1] + [f"{indent}serialized_space:"] + [f"{indent}  {line}" for line in body]
    fd, tmp = tempfile.mkstemp(prefix=".genie_sync ", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(new) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sync(name: str, space_id: str, target: str, given: str | None, run) -> Path:
    path = Path("resources") / f"{name}.genie.yml"
    if not path.is_file():
        raise SyncError(f"No {path.as_posix()} here: run this in the bundle folder (dab-init add genie {name} "
                        "writes that file).")
    marker = next((MARKER.match(line) for line in path.read_text(encoding="utf-8").splitlines()
                   if MARKER.match(line)), None)
    if marker is None:
        raise SyncError(f"{path.as_posix()} has no '# genie_sync: tables use ...' line, so it is not safe to "
                        "rewrite. Put it back above serialized_space (see dab-init add genie).")
    ref = marker.group("ref")
    catalog, schema = _dev_names(ref, target, given, run)
    definition = _restore(_export(name, space_id, run), catalog, schema, ref)
    left = _left_over(definition, schema, ref)
    if left:
        raise SyncError(f"The definition still names the {target}-only schema {schema}, which does not exist in "
                        "other targets. Use full names (catalog.schema.table) in the UI, then sync again:\n  "
                        + "\n  ".join(left[:5]))
    _rewrite(path, definition)
    return path


def main(argv: list[str] | None = None, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(prog="genie_sync.py", description=__doc__.splitlines()[0])
    parser.add_argument("name", help="the Genie agent's bundle key (resources/NAME.genie.yml)")
    parser.add_argument("--space-id", required=True, help="ID of the tuned space (from its URL)")
    parser.add_argument("-t", "--target", default="dev", help="target the space was deployed to (default dev)")
    parser.add_argument("--from", dest="given", help="CATALOG.SCHEMA as deployed, instead of reading the summary")
    args = parser.parse_args(argv)
    try:
        path = sync(args.name, args.space_id, args.target, args.given, run)
    except SyncError as exc:
        print(f"Error: {exc}\nNothing was changed.", file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("Error: the Databricks CLI was not found. Nothing was changed.", file=sys.stderr)
        return 1
    print(f"Updated {path.as_posix()}. Review the diff, commit, and deploy.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
