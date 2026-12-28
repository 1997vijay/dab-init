"""dab-init new: render, move into place, git, dependencies, tests, checklist."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from dab_init import __version__, cli

HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}


class Runner:
    """subprocess.run for cmd_new: databricks and git run for real; uv, Python and validate are recorded."""

    def __init__(self, fail=(), missing=(), auth_error=False):
        self.calls, self.fail, self.missing, self.auth_error = [], fail, missing, auth_error

    def __call__(self, cmd, **kwargs):
        name = Path(str(cmd[0])).name.lower().removesuffix(".exe")      # python3.12 keeps its .12
        line = " ".join([name, *map(str, cmd[1:])])
        if self.auth_error and "bundle init" in line:
            return subprocess.CompletedProcess(cmd, 1, "", "Error: default auth: cannot configure default credentials")
        if name == "git" or (name == "databricks" and "validate" not in cmd):
            return subprocess.run(cmd, **kwargs)
        self.calls.append(line)
        if name in self.missing:
            raise FileNotFoundError(cmd[0])
        failed = any(part in line for part in self.fail)
        return subprocess.CompletedProcess(cmd, 1 if failed else 0, "", "boom" if failed else "")


@pytest.fixture
def git_env(monkeypatch, tmp_path):
    """git with a throwaway identity and no global or system configuration."""
    if not shutil.which("git"):
        pytest.skip("git not installed")
    empty = tmp_path / "empty gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "dab-init tests")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "dab-init-tests")


@pytest.fixture
def temp_root(monkeypatch, spaced_tmp):
    """Where cmd_new makes its temp folders, so tests can check they are removed."""
    root = spaced_tmp / "temp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


@pytest.fixture
def config(spaced_tmp):
    def _config(**answers):
        path = spaced_tmp / "answers.json"
        path.write_text(json.dumps({"project_name": "orders_feed", **HOSTS, **answers}), encoding="utf-8")
        return path
    return _config


def new(output_dir, config_file, run, *, git=True, sync=True, validate=False, profile=None):
    return cli.cmd_new(output_dir, profile, config_file, git, sync, validate, run=run)


def _git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True).stdout.split()


def test_new_creates_the_project_with_main_and_dev_branch(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    out = spaced_tmp / "projects"
    out.mkdir()
    assert new(out, config(), Runner()) == 0
    p = out / "orders_feed"
    assert (p / "databricks.yml").is_file() and (p / ".github/workflows/deploy-dev.yml").is_file()
    assert sorted(b.strip("*") for b in _git(p, "branch", "--format=%(refname:short)")) == ["develop", "main"]
    assert len(_git(p, "rev-list", "--all")) == 1
    assert _git(p, "status", "--porcelain") == []                    # nothing left uncommitted
    data = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))
    assert data["dab_init_version"] == __version__ and data["answers"]["project_name"] == "orders_feed"
    assert list(temp_root.iterdir()) == []


def test_new_says_when_a_volume_adds_a_schema(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    # Its schema is created too, so a typo would create one: say it.
    path = config()
    given = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**given, "schemas": "raw,gold", "volumes": "raw.landing,godl.exports"}), encoding="utf-8")
    assert new(spaced_tmp / "a", path, subprocess.run, git=False, sync=False) == 0
    out = capsys.readouterr().out
    assert "also creates the schema godl," in out and "src/config/setup_catalog.json" in out
    path.write_text(json.dumps({**given, "schemas": "raw,gold", "volumes": "raw.landing"}), encoding="utf-8")
    assert new(spaced_tmp / "b", path, subprocess.run, git=False, sync=False) == 0
    assert "also creates" not in capsys.readouterr().out


def test_new_refuses_an_existing_folder(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    out = spaced_tmp / "projects"
    (out / "orders_feed").mkdir(parents=True)
    (out / "orders_feed" / "notes.txt").write_text("mine", encoding="utf-8")
    assert new(out, config(), Runner()) == 1
    assert "orders_feed" in "".join(capsys.readouterr())
    assert [p.name for p in (out / "orders_feed").iterdir()] == ["notes.txt"]
    assert (out / "orders_feed" / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert list(temp_root.iterdir()) == []


def test_new_inside_a_repo_puts_workflows_at_the_repo_root(cli_env, git_env, temp_root, config, spaced_tmp):
    repo = spaced_tmp / "team repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "pipelines").mkdir()
    assert new(repo / "pipelines", config(), Runner()) == 0
    p = repo / "pipelines" / "orders_feed"
    assert (p / "databricks.yml").is_file() and not (p / ".git").exists() and not (p / ".github").exists()
    wf = repo / ".github" / "workflows"
    assert sorted(f.name for f in wf.iterdir()) == ["deploy-dev-orders_feed.yml", "deploy-prod-orders_feed.yml"]
    assert 'working-directory: "pipelines/orders_feed"' in (wf / "deploy-dev-orders_feed.yml").read_text(
        encoding="utf-8")
    assert "pipelines/orders_feed" in (p / "docs" / "CICD_SETUP.md").read_text(encoding="utf-8")
    answers = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]
    assert answers["working_directory"] == "pipelines/orders_feed" and answers["workflow_suffix"] == "-orders_feed"
    assert _git(repo, "rev-list", "--all") == []


@pytest.mark.parametrize("name", ["json", "common", "config"])         # every project has src/common and src/config
def test_new_refuses_a_project_name_python_cannot_import(cli_env, git_env, temp_root, config, spaced_tmp, capsys, name):
    out = spaced_tmp / "projects"
    out.mkdir()
    assert new(out, config(project_name=name), Runner()) == 1
    assert f"'{name}'" in "".join(capsys.readouterr())
    assert list(out.iterdir()) == [] and list(temp_root.iterdir()) == []


def test_new_without_a_profile_says_how_to_sign_in(cli_env, temp_root, spaced_tmp, capsys):
    assert new(spaced_tmp, None, Runner(auth_error=True), git=False) == 1
    assert "databricks auth login --host" in "".join(capsys.readouterr())
    assert list(temp_root.iterdir()) == []


def test_new_runs_uv_sync_tests_and_optional_validate(cli_env, git_env, temp_root, config, spaced_tmp, monkeypatch):
    runner = Runner()
    assert new(spaced_tmp / "a", config(), runner) == 0
    assert runner.calls == ["uv sync", "uv run pytest -q tests/common"]
    runner = Runner()
    assert new(spaced_tmp / "c", config(), runner, sync=False) == 0
    assert runner.calls == []
    profiles = spaced_tmp / "dev databrickscfg"           # --profile reaches bundle init too (spec, new step 2)
    profiles.write_text("[dev]\nhost = https://dummy.cloud.databricks.com\ntoken = dummy-not-a-token\n",
                        encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(profiles))
    for var in ("DATABRICKS_HOST", "DATABRICKS_TOKEN"):
        monkeypatch.delenv(var)
    runner = Runner()
    assert new(spaced_tmp / "b", config(), runner, validate=True, profile="dev") == 0
    assert runner.calls == ["uv sync", "uv run pytest -q tests/common",
                            "databricks bundle validate -t dev --profile dev"]


class HardlinkRunner(Runner):
    """Plain `uv sync` fails, as it does where Windows refuses uv's hardlinks (os error 396); copying works."""

    def __call__(self, cmd, **kwargs):
        done = super().__call__(cmd, **kwargs)
        if self.calls and self.calls[-1] == "uv sync":
            return subprocess.CompletedProcess(cmd, 2, "", "")
        return done


def test_new_retries_uv_sync_by_copying_files(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    runner = HardlinkRunner()
    assert new(spaced_tmp, config(), runner) == 0
    assert runner.calls == ["uv sync", "uv sync --link-mode=copy", "uv run --link-mode=copy pytest -q tests/common"]
    out = "".join(capsys.readouterr())
    assert "Trying again with `--link-mode=copy`" in out and "Not everything finished" not in out


def test_new_reports_a_failed_step_and_keeps_the_project(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    runner = Runner(fail=("uv sync",))
    assert new(spaced_tmp, config(), runner) == 1
    out = "".join(capsys.readouterr())
    assert (spaced_tmp / "orders_feed" / "databricks.yml").is_file()
    assert "`uv sync --link-mode=copy` failed" in out and "orders_feed" in out
    assert runner.calls == ["uv sync", "uv sync --link-mode=copy"]     # one retry, no tests without dependencies


def test_new_reports_a_missing_uv(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    assert new(spaced_tmp, config(), Runner(missing=("uv",))) == 1
    out = "".join(capsys.readouterr())
    assert "uv" in out and "install" in out.lower() and (spaced_tmp / "orders_feed").is_dir()


def test_new_pip_without_python_312_skips_dependencies_with_advice(cli_env, git_env, temp_root, config, spaced_tmp,
                                                                     capsys):
    runner = Runner(missing=("py", "python3.12"))
    assert new(spaced_tmp, config(package_manager="pip"), runner) == 1
    out = "".join(capsys.readouterr())
    assert "Python 3.12" in out and "uv python install 3.12" in out
    assert not any("pip install" in call for call in runner.calls)


def test_new_pip_with_python_312_makes_a_venv_and_installs(cli_env, git_env, temp_root, config, spaced_tmp):
    runner = Runner(missing=("python3.12",))
    assert new(spaced_tmp, config(package_manager="pip"), runner) == 0
    assert runner.calls[0] == "py -3.12 --version"
    assert runner.calls[1] == "py -3.12 -m venv .venv"
    assert runner.calls[2].endswith("-m pip install -r requirements-dev.txt -e .")
    assert runner.calls[3].endswith("-m pytest -q tests/common")


def test_new_prints_the_checklist(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    assert new(spaced_tmp, config(), Runner()) == 0
    out = capsys.readouterr().out
    assert "<prod-deploy-sp-application-id>" not in out          # the deploying identity: nothing to fill in
    assert "team folder" not in out and "<prod-run-as-sp-application-id>" not in out
    for needle in ("dev and prod", "orders_feed-dev",
                   "databricks bundle validate -t prod", "check_bundle"):
        assert needle in out, needle
    doc = (spaced_tmp / "orders_feed" / "docs" / "CICD_SETUP.md").read_text(encoding="utf-8")
    assert "Next steps" in doc and "check_bundle" in doc


def test_main_wires_new(cli_env, git_env, temp_root, config, spaced_tmp, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "cmd_new", lambda *a, **k: seen.setdefault("args", a) and 0)
    cli.main(["new", str(spaced_tmp), "--config-file", str(config()), "--no-git", "--no-sync", "--profile", "dev"])
    assert seen["args"] == (spaced_tmp, "dev", config(), False, False, False)


def test_new_with_staging_creates_the_staging_branch(cli_env, git_env, temp_root, config, spaced_tmp, capsys):
    out = spaced_tmp / "projects"
    out.mkdir()
    assert new(out, config(include_staging="yes", staging_host="https://staging.example.com"), Runner()) == 0
    p = out / "orders_feed"
    assert sorted(b.strip("*") for b in _git(p, "branch", "--format=%(refname:short)")) == ["develop", "main", "staging"]
    assert (p / ".github/workflows/deploy-staging.yml").is_file()
