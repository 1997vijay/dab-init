"""The steps every command is made of: render a template, copy files into place, check the tools."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent / "templates"
MIN_CLI = (1, 20, 0)
CLI_INSTALL = "https://docs.databricks.com/dev-tools/cli/install.html"
SIGN_IN = "Sign in first: `databricks auth login --host <workspace-url>`, or pass `--profile <name>`."


class StepError(Exception):
    """A step failed; the message says what happened and what to do, for the person running dab-init."""


@dataclass
class CopyReport:
    written: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)


def databricks() -> str:
    return shutil.which("databricks") or "databricks"


def git() -> str:
    return shutil.which("git") or "git"


def _offline_env(folder: Path) -> dict[str, str]:
    """`bundle init` wants credentials before it renders anything. The asset templates call no workspace helper,
    so they get a placeholder host and token (never sent anywhere) and an empty config file, not the user's."""
    empty = folder / "no profiles"
    empty.write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("DATABRICKS_")}
    env.update(DATABRICKS_HOST="https://offline.cloud.databricks.com", DATABRICKS_TOKEN="dab-init-offline-render",
               DATABRICKS_AUTH_TYPE="pat", DATABRICKS_CONFIG_FILE=str(empty))
    return env


def signed_in_host(profile: str | None = None, run=subprocess.run) -> str:
    """The URL of the workspace the Databricks CLI signs in to. Asks the workspace, so an expired sign-in shows here."""
    cmd = [databricks(), "auth", "describe", "--output", "json"] + (["--profile", profile] if profile else [])
    try:
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=120)
        found = json.loads(proc.stdout or "{}")
    except (ValueError, subprocess.TimeoutExpired):
        found = {}
    host = (found.get("details") or {}).get("host") or ""
    if not host or found.get("status") != "success":
        raise StepError(f"Not signed in to {host or 'a Databricks workspace'}.\n{SIGN_IN}")
    return host.rstrip("/")


def render_template(name: str, answers: dict | None, out_dir: Path, *, profile: str | None = None, offline: bool = False,
                    run=subprocess.run) -> Path:
    """Run `databricks bundle init` with one of dab-init's templates into an empty folder. offline: render
    without the user's credentials (only for templates that call no workspace helper)."""
    out_dir = Path(out_dir)
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise StepError(f"{out_dir} is not empty: templates are rendered into an empty folder.")
    cmd = [databricks(), "bundle", "init", str(TEMPLATES / name), "--output-dir", str(out_dir)]
    if profile:
        cmd += ["--profile", profile]
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="dab-init ") as tmp:
            config = Path(tmp) / "answers.json"
            config.write_text(json.dumps(answers or {}), encoding="utf-8")
            extra = {"env": _offline_env(Path(tmp))} if offline else {}
            proc = run(cmd + ["--config-file", str(config)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", stdin=subprocess.DEVNULL, timeout=600, **extra)
        output = "\n".join(part for part in (proc.stderr, proc.stdout) if part)
    except FileNotFoundError:
        raise StepError(f"Databricks CLI not found. Install it: {CLI_INSTALL}") from None
    except subprocess.TimeoutExpired:
        raise StepError("databricks bundle init did not finish within 10 minutes.") from None
    if proc.returncode != 0:
        raise StepError(_render_failure(output, offline))
    _drop_compiled_python(out_dir)
    return out_dir


def _drop_compiled_python(folder: Path) -> None:
    """pip compiles the .py files inside the installed templates, and bundle init copies every file it finds:
    remove __pycache__ and .pyc from the rendered output so they never reach a project."""
    for cache in sorted(folder.rglob("__pycache__"), reverse=True):
        shutil.rmtree(cache, ignore_errors=True)
    for compiled in folder.rglob("*.py[co]"):
        compiled.unlink(missing_ok=True)


_AUTH_ERRORS = re.compile(r"cannot configure default credentials|default auth|profile .* not found|"
                          r"no configuration file found|authentication is required", re.I)


def _render_failure(output: str, offline: bool = False) -> str:
    lines = [line for line in output.strip().splitlines() if line.strip()][-10:]
    if lines:
        message = "databricks bundle init failed:\n  " + "\n  ".join(lines)
    else:
        message = "databricks bundle init failed."
    if _AUTH_ERRORS.search(output) and not offline:
        message += "\n" + SIGN_IN
    return message


def copy_into(src: Path, dst: Path, force: bool = False) -> CopyReport:
    """Copy every file under src to the same relative path under dst. Existing files are skipped (listed in the
    report) unless force is set, which replaces exactly those. Nothing is ever deleted."""
    src, dst = Path(src), Path(dst)
    report = CopyReport()
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(src)
        target = dst / rel
        if target.is_dir():
            raise StepError(f"{target} is a folder, where dab-init wants to write a file.")
        if target.exists() and not force:
            report.skipped.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        report.written.append(rel)
    return report


def cli_version(run=subprocess.run) -> tuple[int, int, int]:
    try:
        proc = run([databricks(), "--version"], capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, PermissionError):
        raise StepError(f"Databricks CLI not found. Install it: {CLI_INSTALL}") from None
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)", proc.stdout or "")
    if not m:
        raise StepError(f"Could not read the Databricks CLI version from {proc.stdout!r}.")
    major, minor, patch = (int(g) for g in m.groups())
    return major, minor, patch


def preflight(need_git: bool, run=subprocess.run) -> None:
    """Check the tools before anything is written."""
    version = cli_version(run)
    if version < MIN_CLI:
        raise StepError(f"Databricks CLI {'.'.join(map(str, version))} is too old: dab-init needs 1.20.0 or later "
                        f"(bundles use engine: direct). Upgrade: {CLI_INSTALL}")
    if need_git:
        try:
            run([git(), "--version"], capture_output=True, text=True, timeout=60)
        except (FileNotFoundError, PermissionError):
            raise StepError("git not found. Install git, or pass --no-git to skip the repository step.") from None
