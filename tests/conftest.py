"""Shared fixtures: temp folders with spaces, an offline Databricks CLI environment, template rendering."""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src" / "dab_init" / "templates"


@pytest.fixture
def spaced_tmp(tmp_path) -> Path:
    """A temp folder whose name contains a space (Windows paths like D:\\My Projects must keep working)."""
    folder = tmp_path / "with space"
    folder.mkdir()
    return folder


@pytest.fixture
def cli_env(monkeypatch, tmp_path) -> str:
    """The Databricks CLI with a dummy host and token: templates render without a workspace or a profile."""
    cli = shutil.which("databricks")
    if not cli:
        pytest.skip("Databricks CLI not installed")
    empty = tmp_path / "empty databrickscfg"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(empty))
    monkeypatch.setenv("DATABRICKS_HOST", "https://dummy.cloud.databricks.com")
    monkeypatch.setenv("DATABRICKS_TOKEN", "dummy-not-a-token")
    for var in ("DATABRICKS_CONFIG_PROFILE", "DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET",
                "DATABRICKS_AUTH_TYPE"):
        monkeypatch.delenv(var, raising=False)
    return cli


@pytest.fixture
def render(cli_env, spaced_tmp):
    """render(name, answers) -> the folder `databricks bundle init <templates>/<name>` wrote into."""
    from dab_init.steps import render_template

    counter = itertools.count()

    def _render(name: str, answers: dict) -> Path:
        return render_template(name, answers, spaced_tmp / f"out {next(counter)}")

    return _render


@pytest.fixture(scope="session")
def bundle_schema() -> dict:
    """JSON schema of databricks.yml from the installed Databricks CLI (skips without the CLI)."""
    cli = shutil.which("databricks")
    if not cli:
        pytest.skip("Databricks CLI not installed")
    out = subprocess.run([cli, "bundle", "schema"], capture_output=True, timeout=60, check=True).stdout
    text = out.decode("utf-8")
    # The CLI uses Unicode property classes that Python's re does not support.
    text = text.replace(r"[\\p{L}\\p{N}]", "[a-zA-Z0-9]").replace(r"\\p{L}", "[a-zA-Z]")
    return json.loads(text)
