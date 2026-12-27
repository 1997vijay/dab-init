"""The package, its command line entry point and the templates it ships."""

from pathlib import Path

import dab_init
from dab_init import __version__
from dab_init.cli import main


def test_version_flag_prints_the_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"dab-init {__version__}"


def test_python_dash_m_runs_the_command(tmp_path):
    # `python -m dab_init` works from any folder, without the dab-init launcher on PATH.
    import subprocess
    import sys
    done = subprocess.run([sys.executable, "-m", "dab_init", "--version"], cwd=tmp_path, capture_output=True,
                          text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"dab-init {__version__}"


def test_no_command_lists_the_commands(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    for cmd in ("new", "add workflows", "add common", "add catalog", "add volume", "add job"):
        assert cmd in out, cmd


def test_templates_ship_as_package_data():
    root = Path(dab_init.__file__).parent / "templates"
    for name in ("common", "catalog", "volume", "job", "workflows", "project", "ai_gateway", "genie"):
        assert (root / name / "databricks_template_schema.json").is_file(), name


def test_readme_documents_every_command():
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    for text in ("uv tool install", "dab-init new", "dab-init add workflows", "dab-init add common",
                 "dab-init add job", "--force", "databricks auth login", "dab-init add ai-gateway",
                 "dab-init add genie", "dab-init add catalog", "dab-init add volume",
                 "genie_sync.py", "Write these files?"):
        assert text in readme, text
