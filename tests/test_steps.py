"""steps: rendering a template, copying without overwriting, checking the tools."""

import json
import subprocess
from pathlib import Path

import pytest

from dab_init import steps
from dab_init.steps import CopyReport, StepError


class FakeRun:
    """Stands in for subprocess.run: records each command and answers with canned output."""

    def __init__(self, returncode=0, stdout="", stderr="", missing=()):
        self.calls, self.seen_config = [], None
        self.returncode, self.stdout, self.stderr, self.missing = returncode, stdout, stderr, missing

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if Path(str(cmd[0])).stem.lower() in self.missing:
            raise FileNotFoundError(cmd[0])
        if "--config-file" in cmd:
            with open(cmd[cmd.index("--config-file") + 1], encoding="utf-8") as f:
                self.seen_config = json.load(f)
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def _tree(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_copy_into_skips_existing_files_and_lists_them(spaced_tmp):
    src, dst = spaced_tmp / "rendered", spaced_tmp / "my project"
    _tree(src, {"a.txt": "new a", "sub dir/b.txt": "new b"})
    _tree(dst, {"a.txt": "mine"})
    report = steps.copy_into(src, dst)
    assert report == CopyReport(written=[Path("sub dir/b.txt")], skipped=[Path("a.txt")])
    assert (dst / "a.txt").read_text(encoding="utf-8") == "mine"
    assert (dst / "sub dir" / "b.txt").read_text(encoding="utf-8") == "new b"


def test_copy_into_force_replaces_only_existing_files(spaced_tmp):
    src, dst = spaced_tmp / "rendered", spaced_tmp / "project"
    _tree(src, {"a.txt": "new a", "b.txt": "new b"})
    _tree(dst, {"a.txt": "mine", "keep.txt": "untouched"})
    report = steps.copy_into(src, dst, force=True)
    assert sorted(report.written) == [Path("a.txt"), Path("b.txt")] and report.skipped == []
    assert (dst / "a.txt").read_text(encoding="utf-8") == "new a"
    assert (dst / "keep.txt").read_text(encoding="utf-8") == "untouched"


def test_copy_into_never_deletes(spaced_tmp):
    src, dst = spaced_tmp / "rendered", spaced_tmp / "project"
    _tree(src, {"x.txt": "x"})
    _tree(dst, {"old/one.txt": "1", "two.txt": "2"})
    steps.copy_into(src, dst, force=True)
    assert sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file()) == \
        ["old/one.txt", "two.txt", "x.txt"]


def test_render_template_refuses_a_non_empty_folder(spaced_tmp):
    (spaced_tmp / "something.txt").write_text("x", encoding="utf-8")
    fake = FakeRun()
    with pytest.raises(StepError, match="not empty"):
        steps.render_template("job", {}, spaced_tmp, run=fake)
    assert fake.calls == []


def test_render_template_passes_answers_through_a_config_file(spaced_tmp):
    out = spaced_tmp / "out folder"
    fake = FakeRun()
    assert steps.render_template("job", {"job_name": "daily"}, out, profile="dev", run=fake) == out
    cmd = fake.calls[0]
    assert cmd[1:4] == ["bundle", "init", str(steps.TEMPLATES / "job")]
    assert cmd[cmd.index("--output-dir") + 1] == str(out)
    assert cmd[cmd.index("--profile") + 1] == "dev"
    assert fake.seen_config == {"job_name": "daily"}


@pytest.mark.parametrize("found", ["", "not json", '{"status": "error", "details": {"host": "https://dev.example.com"}}', '{"details": {}}'])
def test_signed_in_host_says_how_to_sign_in(found):
    with pytest.raises(steps.StepError, match="databricks auth login --host"):
        steps.signed_in_host(run=lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, found, ""))


def test_render_template_leaves_out_compiled_python(spaced_tmp):
    # pip compiles the .py files inside the installed templates, and bundle init copies every file it finds.
    def bundle_init(cmd, **kwargs):
        out = Path(cmd[cmd.index("--output-dir") + 1])
        (out / "src" / "pkg" / "__pycache__").mkdir(parents=True)
        (out / "src" / "pkg" / "__pycache__" / "logger.cpython-313.pyc").write_bytes(b"\0")
        (out / "src" / "pkg" / "logger.py").write_text("x = 1\n", encoding="utf-8")
        (out / "stray.pyc").write_bytes(b"\0")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    out = steps.render_template("common", {}, spaced_tmp / "out", run=bundle_init)
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == ["src", "src/pkg", "src/pkg/logger.py"]


def test_pip_installed_templates_render_without_compiled_files(render, spaced_tmp, monkeypatch):
    import compileall
    import shutil
    installed = spaced_tmp / "site-packages templates"
    shutil.copytree(steps.TEMPLATES, installed, ignore=shutil.ignore_patterns("__pycache__"))
    compileall.compile_dir(installed, quiet=1)                  # what pip does when it installs the wheel
    assert list(installed.rglob("*.pyc"))
    monkeypatch.setattr(steps, "TEMPLATES", installed)
    out = render("common", {"project_name": "orders"})
    assert (out / "src" / "common" / "logger.py").is_file()
    assert not list(out.rglob("__pycache__")) and not list(out.rglob("*.pyc"))


def test_render_without_credentials_says_how_to_sign_in(spaced_tmp):
    fake = FakeRun(returncode=1, stderr="Error: default auth: cannot configure default credentials, please check")
    with pytest.raises(StepError) as err:
        steps.render_template("project", {}, spaced_tmp / "out", run=fake)
    assert "databricks auth login --host" in str(err.value) and "--profile" in str(err.value)
    assert "cannot configure default credentials" in str(err.value)


def test_render_failure_shows_the_cli_error(spaced_tmp):
    fake = FakeRun(returncode=1, stderr="line one\nError: something specific broke\n")
    with pytest.raises(StepError, match="something specific broke"):
        steps.render_template("job", {}, spaced_tmp / "out", run=fake)


def test_cli_version_reads_the_version_line():
    assert steps.cli_version(run=FakeRun(stdout="Databricks CLI v1.25.0\n")) == (1, 25, 0)


def test_preflight_rejects_an_old_cli():
    with pytest.raises(StepError, match="1.20.0"):
        steps.preflight(need_git=False, run=FakeRun(stdout="Databricks CLI v0.230.0\n"))


def test_preflight_names_a_missing_cli_or_git():
    with pytest.raises(StepError, match="Databricks CLI"):
        steps.preflight(need_git=False, run=FakeRun(missing=("databricks",)))
    with pytest.raises(StepError, match="git"):
        steps.preflight(need_git=True, run=FakeRun(stdout="Databricks CLI v1.25.0", missing=("git",)))
    steps.preflight(need_git=True, run=FakeRun(stdout="Databricks CLI v1.25.0"))      # both present: no error
