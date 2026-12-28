"""dab-init command line."""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from . import __version__, project as proj, questions, ui
from .checklist import checklist, next_steps
from .steps import CopyReport, StepError, copy_into, databricks, git, preflight, render_template, signed_in_host

COMMANDS = """\
Commands:
  dab-init new [OUTPUT_DIR]   create a bundle project: it asks what you need
  dab-init add workflows      add the GitHub Actions branch flow to an existing bundle
  dab-init add common         add common/ (logger, runtime, settings) to an existing project
  dab-init add catalog        add the job that creates the catalog, schemas and grants per environment
  dab-init add volume NAME    add a Unity Catalog volume for files to an existing bundle
  dab-init add job NAME       add a job (resource YAML + notebook or Python file) to an existing bundle
  dab-init add ai-gateway     add Unity AI Gateway provider and model services (OpenAI, Anthropic)
  dab-init add genie NAME     add a Genie agent the bundle creates, and tools/genie_sync.py

Run `dab-init <command> --help` for its options."""

NAME = re.compile(r"^[a-z][a-z0-9_]*$")
VARIABLES = {
    "catalog": "  catalog:\n    description: Unity Catalog catalog for this target.",
    "protect_data": "  protect_data:\n    description: When true, a deploy or bundle destroy can never delete schemas, AI "
                    "services or Genie spaces.\n    default: false",
    "warehouse_id": "  warehouse_id:\n    description: SQL warehouse that runs the Genie agents' queries.\n    lookup:\n"
                    "      warehouse: {warehouse}",
}
PER_TARGET = {"catalog": ("<dev-catalog>", "<prod-catalog>")}
TARGETS_YAML = """\
targets:
  dev:
    mode: development
    default: true
    workspace:
      host: <dev-workspace-url>
      root_path: /Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}
  prod:
    mode: production
    workspace:
      host: <prod-workspace-url>
      root_path: /Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}"""


def ask(prompt: str, default: str, choices: list[str] | None = None) -> str:
    """Ask on the terminal; Enter (or no terminal) takes the default."""
    return ui.ask(prompt, default, choices)


class GaveUp(Exception):
    """No valid answer after three tries; the command stops before writing anything."""


def check_name(value: str) -> str | None:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        return None
    return "Use letters, digits and underscores, starting with a letter or an underscore."


def check_model(value: str) -> str | None:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", value):
        return None
    return "A model name has no spaces, for example gpt-5 or claude-sonnet-5-5."


def check_group(value: str) -> str | None:
    return None if value.strip() else "Give a group name."


def check_principal(value: str) -> str | None:
    return None if re.fullmatch(r"[^`\"\\]+", value) else "Give a group name without backticks, quotes or backslashes."


def check_schemas(value: str) -> str | None:
    names = [name.strip() for name in value.split(",")]
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in names):
        return "Give comma-separated names of letters, digits and underscores, for example raw,silver,gold."
    return None if len({name.lower() for name in names}) == len(names) else "Name each schema once."


def check_volume(value: str) -> str | None:
    return None if NAME.match(value) else "Use lowercase letters, digits and underscores, starting with a letter."


def check_volumes(value: str, schemas: list[str]) -> str | None:
    if value == "none":
        return None
    pairs = [pair.strip() for pair in value.split(",")]
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.[a-z][a-z0-9_]*", pair) for pair in pairs):
        return "Write schema.volume, for example raw.landing,raw.checkpoint, or none."
    missing = _other_schemas(value, schemas)
    return f"No schema {', '.join(missing)}. Use one of: {', '.join(schemas)}." if missing else None


def _other_schemas(volumes: str, schemas: list[str]) -> list[str]:
    """The schemas that the volumes name and the list of schemas does not."""
    known = {name.strip().lower() for name in schemas}
    named = [] if volumes == "none" else [pair.split(".")[0].strip() for pair in volumes.split(",")]
    return [name for name in dict.fromkeys(named) if name.lower() not in known]


def check_limit(value: str) -> str | None:
    return None if value.isdigit() and 1 <= int(value) <= 100000 else "Give a whole number from 1 to 100000."


def ask_valid(prompt: str, default: str, check, choices: list[str] | None = None) -> str:
    """ask() until check() accepts the answer (it returns an error text or None); three tries, then GaveUp."""
    for _ in range(3):
        answer = ask(prompt, default, choices).strip()
        error = check(answer)
        if error is None:
            return answer
        ui.reject(error)
    raise GaveUp(f"No valid answer for: {prompt.split(' (')[0]}.")


def choose(prompt: str, suggestions: list[str], default: str, check) -> str:
    """A numbered list of suggestions; the answer is a number from the list or a typed name that check() accepts."""
    listed = ", ".join(f"{n} = {name}" for n, name in enumerate(suggestions, 1))
    for _ in range(3):
        answer = ask(f"{prompt} ({listed}, or type a name)", default).strip()
        if answer.isdigit():
            if 1 <= int(answer) <= len(suggestions):
                ui.amend(prompt, suggestions[int(answer) - 1])
                return suggestions[int(answer) - 1]
            error = f"Pick 1-{len(suggestions)}, or type a name."
        else:
            error = check(answer)
            if error is None:
                return answer
        ui.reject(error)
    raise GaveUp(f"No valid answer for: {prompt.split(' (')[0]}.")


def confirm_write(files: list[str], answers: list[tuple[str, str]]) -> bool:
    """Show what is about to be written and ask once; nothing is written on "no"."""
    ui.heading("About to write:")
    ui.files(files)
    if answers:
        ui.heading("With:")
        ui.pairs(answers)
    ui.say()
    if ask("Write these files?", "yes", ["yes", "no"]) == "yes":
        return True
    ui.say("Nothing was written.")
    return False


# -- helpers shared by the add commands ------------------------------------------------------------------------

def _show(path: Path) -> str:
    """A path relative to the current folder when it is inside it, else the full path."""
    try:
        rel = Path(os.path.relpath(path, Path.cwd().resolve()))
    except ValueError:                                   # another drive on Windows
        return Path(path).as_posix()
    return Path(path).as_posix() if rel.parts[:1] == ("..",) else rel.as_posix()


def _place(pairs: list[tuple[Path, Path]], force: bool) -> CopyReport:
    """Copy rendered folders into place; confirm_write has shown what --force replaces."""
    report = CopyReport()
    for src, dst in pairs:
        if src.is_dir():
            part = copy_into(src, dst, force)
            report.written += [dst / p for p in part.written]
            report.skipped += [dst / p for p in part.skipped]
    return report


def _planned(pairs: list[tuple[Path, Path]], force: bool) -> list[str]:
    """The files _place() would touch, for the confirm step; a file already there says what happens to it."""
    files = []
    for src, dst in pairs:
        for p in (sorted(src.rglob("*")) if src.is_dir() else []):
            if p.is_file():
                files.append(_plan(dst / p.relative_to(src), force))
    return files


def _plan(target: Path, force: bool) -> str:
    return _show(target) + ("" if not target.exists() else " (replaced: --force)" if force else " (already there, kept)")


def _print_report(report: CopyReport) -> None:
    if report.written:
        ui.done(f"Wrote {len(report.written)} file{'s' if len(report.written) != 1 else ''}.")
    if report.skipped:
        ui.note("Skipped, already there (run again with `--force` to replace exactly these):")
        ui.files([_show(path) for path in report.skipped])


class _Rendered:
    """Render an asset template into a fresh temp folder (no sign-in needed); the folder goes away afterwards."""

    def __init__(self, name: str, answers: dict):
        self.name, self.answers = name, answers

    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory(prefix="dab-init ")
        return render_template(self.name, self.answers, Path(self._tmp.name) / "out", offline=True)

    def __exit__(self, *exc) -> None:
        self._tmp.cleanup()


def _read_bundle(project: Path) -> dict | None:
    """The bundle with its resources, or None (and a note) when its YAML cannot be read."""
    try:
        return proj.bundle_with_resources(project)
    except StepError as exc:
        ui.note(f"Note: {exc}\n  Continuing with questions instead; the house-rule check is skipped.")
        return None


def _jobs(bundle: dict | None) -> dict:
    return ((bundle or {}).get("resources") or {}).get("jobs") or {}


def _bundle_name(bundle: dict | None, project: Path) -> str:
    raw = str(((bundle or {}).get("bundle") or {}).get("name") or project.name)
    name = re.sub(r"[^a-z0-9_]+", "_", raw.lower()).strip("_") or "bundle"
    return name if name[0].isalpha() else f"b_{name}"


def _host(bundle: dict | None, target: str) -> str | None:
    bundle = bundle or {}
    workspace = ((bundle.get("targets") or {}).get(target) or {}).get("workspace") or {}
    host = workspace.get("host") or (bundle.get("workspace") or {}).get("host")
    if not isinstance(host, str) or "${" in host:
        return None
    parsed = urlparse(host.strip())
    return f"https://{parsed.netloc}" if parsed.scheme == "https" and parsed.netloc else None


def _ask_host(label: str, default: str | None) -> str:
    while True:
        answer = ask(f"{label} workspace URL", default or "https://")
        parsed = urlparse(answer.strip())
        if parsed.scheme == "https" and parsed.netloc:
            return f"https://{parsed.netloc}"
        ui.reject("A workspace URL starts with https://, for example https://adb-123.4.azuredatabricks.net")


def _catalog(bundle: dict | None, target: str) -> str | None:
    bundle = bundle or {}
    values = ((bundle.get("targets") or {}).get(target) or {}).get("variables") or {}
    value = values.get("catalog")
    if value is None:
        value = ((bundle.get("variables") or {}).get("catalog") or {}).get("default")
    return value if isinstance(value, str) and value and "${" not in value else None


def _print_missing_variables(bundle: dict | None, names: list[str], bundle_name: str, **values: str) -> None:
    missing = proj.missing_variables(bundle or {}, names) if bundle is not None else names
    if not missing:
        return
    ui.say()
    ui.note("databricks.yml needs these variables (dab-init never edits it; paste them):")
    ui.block("\n".join(["variables:", *(VARIABLES[name].format(bundle=bundle_name, **values) for name in missing)]))
    per_target = [name for name in missing if name in PER_TARGET]
    if per_target:
        ui.say("and give each target its value:")
        lines = ["targets:"]
        for index, target in enumerate(("dev", "prod")):
            lines += [f"  {target}:", "    variables:"]
            lines += [f"      {name}: {PER_TARGET[name][index].format(bundle=bundle_name)}" for name in per_target]
        ui.block("\n".join(lines))


WORKFLOW_ANSWERS = ("project_name", "dev_branch", "pr_checks", "ci_auth", "package_manager", "dev_host", "prod_host",
                    "dev_catalog", "prod_catalog", "working_directory", "workflow_suffix", "include_staging",
                    "staging_host", "staging_catalog", "setup_catalog")
SETUP_JOB = "setup_catalog"
SETUP_LISTS = "src/config/setup_catalog.json"
SETTINGS = "src/config/settings.json"
STAGING_QUESTION = "Deploy a staging workspace from the staging branch?"
SIGN_IN_QUESTION = ("GitHub sign-in to Databricks (secret: an OAuth secret stored in GitHub; oidc: a federation policy, needs a "
                    "Databricks account admin)")
STAGING_QUESTION = "Add a staging environment? (merges to a staging branch deploy a staging workspace)"


def _workflow_pairs(out: Path, project: Path, root: Path | None) -> list[tuple[Path, Path]]:
    """.github/ at the repository root (the project when there is none), docs/ in the project."""
    return [(out / ".github", (root or project) / ".github"), (out / "docs", project / "docs")]


def _write_workflows(project: Path, root: Path | None, answers: dict, force: bool) -> CopyReport:
    with _Rendered("workflows", {key: answers[key] for key in WORKFLOW_ANSWERS}) as out:
        return _place(_workflow_pairs(out, project, root), force)


# -- add workflows ---------------------------------------------------------------------------------------------

def cmd_add_workflows(project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add workflows works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    if bundle is not None:
        missing = [t for t in ("dev", "prod") if t not in (bundle.get("targets") or {})]
        if missing:
            ui.error(f"databricks.yml has no {' or '.join(repr(t) for t in missing)} target: the workflows deploy "
                     "with -t dev and -t prod. Add the targets, for example:")
            ui.block(TARGETS_YAML)
            return 1
    name = _bundle_name(bundle, project)
    dev_host = _host(bundle, "dev") or _ask_host("Dev", None)
    prod_host = _host(bundle, "prod") or _ask_host("Prod", dev_host)
    dev_catalog = _catalog(bundle, "dev") or ask("Dev catalog", "dev")
    prod_catalog = _catalog(bundle, "prod") or ask("Prod catalog", "prod")
    manager = proj.package_manager(project) or ask("Package manager", "uv", ["uv", "pip"])
    dev_branch = ask("Dev branch (merges to it deploy dev, merges to main deploy prod)", "develop")
    pr_checks = ask("Check pull requests? (lint, tests and a dev plan)", "no", ["yes", "no"])
    ci_auth = ask(SIGN_IN_QUESTION, "secret", ["secret", "oidc"])
    has_staging = "staging" in ((bundle or {}).get("targets") or {})
    include_staging = ask(STAGING_QUESTION, "yes" if has_staging else "no", ["yes", "no"])
    staging_host, staging_catalog = prod_host, "staging"
    if include_staging == "yes":
        staging_host = _host(bundle, "staging") or _ask_host("Staging", prod_host)
        staging_catalog = _catalog(bundle, "staging") or ask("Staging catalog", "staging")

    root = proj.git_root(project)
    working_directory, suffix = ".", ""
    if root is not None:
        try:
            rel = Path(os.path.relpath(project, root.resolve()))
        except ValueError:
            rel = None
        if rel is None or rel.parts[:1] == ("..",):
            ui.note(f"Note: {ui.whole(project)} is not inside the repository {ui.whole(root)}; writing the workflows in the project.")
            root = None
        elif rel != Path("."):
            working_directory, suffix = rel.as_posix(), f"-{name}"
    answers = {"project_name": name, "dev_branch": dev_branch, "pr_checks": pr_checks, "ci_auth": ci_auth,
               "package_manager": manager, "include_staging": include_staging, "staging_host": staging_host,
               "staging_catalog": staging_catalog, "setup_catalog": "yes" if SETUP_JOB in _jobs(bundle) else "no",
               "dev_host": dev_host, "prod_host": prod_host, "dev_catalog": dev_catalog,
               "prod_catalog": prod_catalog, "working_directory": working_directory, "workflow_suffix": suffix}
    shown = [("dev workspace", dev_host), ("prod workspace", prod_host), ("dev catalog", dev_catalog),
             ("prod catalog", prod_catalog), ("package manager", manager), ("dev branch", dev_branch),
             ("pull request checks", pr_checks), ("GitHub sign-in", ci_auth),
             ("staging", f"{staging_host}, catalog {staging_catalog}" if include_staging == "yes" else "no"),
             (f"run {SETUP_JOB} first", answers["setup_catalog"])]
    with _Rendered("workflows", {key: answers[key] for key in WORKFLOW_ANSWERS}) as out:
        pairs = _workflow_pairs(out, project, root)
        if not confirm_write(_planned(pairs, force), shown):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    if root is None:
        ui.note(f"No git repository holds {ui.whole(project)}. GitHub runs workflows only from .github/workflows at the "
                "repository root, so make this folder the repository root: `git init -b main`.")
    if bundle is not None:
        findings = proj.house_rule_findings(bundle)
        if findings:
            ui.heading("House rules: fix these before the first prod deploy (paste the YAML):")
            for finding in findings:
                problem, _, yaml = finding.partition("\n")
                ui.say(f"- {problem}")
                if yaml:
                    ui.block(yaml)
    if include_staging == "yes" and not has_staging:
        ui.heading("Add this staging target to databricks.yml, under targets (the staging workflow deploys -t staging):")
        ui.block(_staging_yaml(name, staging_host, staging_catalog))
    ui.steps("Next steps:", next_steps(answers, git_done=root is not None, deps_done=True))
    return 0


def _staging_yaml(name: str, host: str, catalog: str) -> str:
    """The staging target dab-init writes: set up like prod."""
    return f"""\
  staging:
    mode: production
    workspace:
      host: {host}
      root_path: /Workspace/Users/${{workspace.current_user.userName}}/${{bundle.name}}/${{bundle.target}}
    variables:
      catalog: {catalog}
      secret_scope: {name}-staging
    permissions:
      - group_name: data-engineers       # your team's workspace group
        level: CAN_VIEW
      - service_principal_name: ${{workspace.current_user.userName}}   # the deployer; a person deploying fails
        level: CAN_MANAGE"""


# -- add common ------------------------------------------------------------------------------------------------

def cmd_add_common(project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if not (project / "pyproject.toml").is_file():
        ui.error(f"No pyproject.toml in {ui.whole(project)}: add common needs a Python project. Pass --project <folder>.")
        return 2
    home = _old_home(project)
    if home and not force:
        return _move_first(home)
    bundle = _read_bundle(project) if proj.bundle_file(project) else None
    answers = _common_answers(bundle, _bundle_name(bundle, project))
    with _Rendered("common", answers) as out:
        try:
            move = _Move(project, home, out) if home else None
        except ValueError as exc:
            ui.error(str(exc))
            return 1
        kept = (project / SETTINGS).is_file() or (home is not None and (project / "src" / home / "config/settings.json").is_file())
        if kept:                                # your own values live here: not even --force replaces them
            (out / SETTINGS).unlink()
        shown = [("moved to src/", f"common/ and config/ from src/{home}/")] if home else []
        if home and not kept:
            shown.append(("values you added to", f"src/{home}/common/settings.py: copy them to {SETTINGS} yourself"))
        if not confirm_write(_planned([(out, project)], force) + (move.planned() if move else []), shown):
            return 0
        if move:
            move.run()
        report = _place([(out, project)], force)
    _print_report(report)
    if move:
        ui.done(f"Moved common/ and config/ from src/{home}/ to src/. Code now imports them with `from common import Settings`.")
        ui.say("Look at the changes with `git diff`, then commit them together.")
    if kept:
        ui.done(f"Kept your {SETTINGS}.")
    _print_settings(answers, bundle)
    return 0


def _old_home(project: Path) -> str | None:
    """The package that holds common/ in a project of dab-init 0.7 or older, or None when it is in src/ or missing."""
    if (project / "src/common/settings.py").is_file():
        return None
    return next((path.parents[1].name for path in sorted(project.glob("src/*/common/settings.py"))), None)


def _move_first(home: str) -> int:
    ui.error(f"This project has common/ and config/ in src/{home}/, and dab-init now keeps them directly in src/. Move them "
             "first (it shows you every file and asks): `dab-init add common --force`")
    return 1


class _Move:
    """Moves common/ and config/ from src/<home>/ to src/, and changes the imports and paths that name them.

    Everything is worked out first, so that planned() can show it before run() touches a file. The files of common/ that
    ``out`` holds a new version of are deleted, and the caller writes the new ones; your own files move along.

    Raises:
        ValueError: A file exists in both places.
    """

    SUFFIXES = (".py", ".ipynb", ".yml", ".yaml", ".json", ".toml", ".md", ".sql", ".sh")
    SKIPPED = ("node_modules", "__pycache__", "build", "dist", "venv")            # and every folder that starts with a dot

    def __init__(self, project: Path, home: str, out: Path):
        self.project, self.old = project, project / "src" / home
        self.moves, self.dropped, self.edits = {}, [], {}
        for folder in ("common", "config"):
            for path in sorted((self.old / folder).rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                new = Path("src") / path.relative_to(self.old)
                if folder == "common" and (out / new).is_file():
                    self.dropped.append(path)
                elif (project / new).exists():
                    raise ValueError(f"{new.as_posix()} and {path.relative_to(project).as_posix()} both exist. Keep the one with "
                                     "your values, delete the other and run this again. Nothing was written.")
                else:
                    self.moves[path] = project / new
        marker = project / "tests/common/__init__.py"                # with it, pytest takes tests/common for `common`
        if marker.is_file():
            self.dropped.append(marker)
        for path in self._texts():
            if path in self.dropped or (out / path.relative_to(project)).is_file():
                continue
            try:
                text = path.read_bytes().decode("utf-8")             # bytes: keeps the file's line endings
            except UnicodeDecodeError:
                continue
            changed = self._changed(text, home, path)
            if changed != text:
                self.edits[path] = changed

    def _texts(self) -> list[Path]:
        found = []
        for folder, names, files in os.walk(self.project):
            names[:] = [name for name in names if not name.startswith(".") and name not in self.SKIPPED]
            found += [Path(folder) / name for name in files if name.endswith(self.SUFFIXES)]
        return sorted(found)

    def _changed(self, text: str, home: str, path: Path) -> str:
        name = re.escape(home)
        text = re.sub(rf"(?<![\w.]){name}\.common\b", "common", text)
        text = re.sub(rf"(?<![\w.])from {name} import common\b", "import common", text)
        text = re.sub(rf"(?<!\w)src/{name}/(common|config)\b", r"src/\1", text)
        if path.parent == self.old:
            text = re.sub(r"(?m)^(\s*from )\.common\b", r"\1common", text)
        if path.name == "pyproject.toml":
            text = text.replace(f'packages = ["src/{home}"]', f'packages = ["src/{home}", "src/common", "src/config"]')
        return text

    def planned(self) -> list[str]:
        """The lines for the confirm step: what moves, what changes and what goes."""
        def old(path):
            return path.relative_to(self.project).as_posix()

        return ([f"{_show(new)} (moved from {old(path)})" for path, new in self.moves.items()]
                + [f"{_show(path)} (its imports and paths)" for path in self.edits if path not in self.moves]
                + [f"{_show(path)} (deleted)" for path in self.dropped])

    def run(self) -> None:
        for path, text in self.edits.items():
            path.write_bytes(text.encode("utf-8"))
        for path, new in self.moves.items():
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(path, new)
        for path in self.dropped:
            path.unlink()
        for folder in (self.old / "common", self.old / "config"):
            for cache in list(folder.rglob("__pycache__")):
                shutil.rmtree(cache, ignore_errors=True)
            for left in sorted((d for d in [folder, *folder.rglob("*")] if d.is_dir()), reverse=True):
                left.rmdir()


def _common_answers(bundle: dict | None, bundle_name: str) -> dict[str, str]:
    """What src/config/settings.json needs: each environment's catalog and secret scope."""
    targets = dict(_settings_targets(bundle, bundle_name))
    declared = {k: t for k, t in (((bundle or {}).get("targets")) or {}).items() if isinstance(t, dict)}
    dev = next(iter(targets))
    prod = "prod" if "prod" in targets else next((k for k, t in declared.items() if t.get("mode") == "production"),
                                                 None)
    answers = {"project_name": bundle_name}
    for env, name in (("dev", dev), ("prod", prod)):
        values = (targets.get(name) if name else None) or {
            "catalog": f"<{env}-catalog>", "secret_scope": f"<{env}-secret-scope>"}
        answers |= {f"{env}_catalog": values["catalog"], f"{env}_scope": values["secret_scope"]}
    staging = targets.get("staging")
    answers["include_staging"] = "yes" if staging else "no"
    if staging:
        answers |= {"staging_catalog": staging["catalog"], "staging_scope": staging["secret_scope"]}
    return answers


def _print_settings(answers: dict[str, str], bundle: dict | None) -> None:
    where = "These are the values in databricks.yml:" if bundle is not None else "Fill in the values (no databricks.yml found):"
    ui.say(f"\nSettings(spark) reads {SETTINGS}. {where}")
    envs = ("dev", "staging", "prod") if answers.get("include_staging") == "yes" else ("dev", "prod")
    ui.pairs([(env, f"catalog {answers[env + '_catalog']}, secret scope {answers[env + '_scope']}") for env in envs])
    ui.say("Keep the two files in step, and commit the config folder with the code." if bundle is not None else
           "Commit the config folder with the code.")
    others = [name for name in (bundle or {}).get("targets") or {} if name not in envs]
    if others:
        ui.note(f"It has no values for the target {', '.join(others)}: add a block with that name, or Settings fails there.")
    silent = [key for key, job in _jobs(bundle).items() if key != SETUP_JOB and not _passes_env(job)]
    if silent:
        ui.say()
        ui.note(f"The environment is the job parameter env, and dev without it. {', '.join(silent)} does not pass env, so "
                "with Settings it would use dev's values in prod too. Add to the job:")
        ui.block("      parameters:\n        - name: env\n          default: ${bundle.target}")
        ui.say("A Python-file task takes `parameters: [\"--env\", \"${bundle.target}\"]` and `Settings(spark, env_override=...)`.")


def _passes_env(job: object) -> bool:
    """Whether a job hands its environment to the code: a job parameter env, or --env / env on a task."""
    if not isinstance(job, dict):
        return False
    if any(isinstance(p, dict) and p.get("name") == "env" for p in job.get("parameters") or []):
        return True
    for task in (t for t in job.get("tasks") or [] if isinstance(t, dict)):
        if "env" in ((task.get("notebook_task") or {}).get("base_parameters") or {}):
            return True
        if any(str(p).split("=")[0] == "--env" for p in (task.get("spark_python_task") or {}).get("parameters") or []):
            return True
    return False


def _own_schema(bundle: dict) -> tuple[str, dict] | None:
    """The bundle's own schema resource: named after the bundle, as dab-init writes it, or creating ${var.schema},
    as dab-init 0.1.5 and older wrote it."""
    name = str((bundle.get("bundle") or {}).get("name") or "")
    for key, schema in (((bundle.get("resources") or {}).get("schemas")) or {}).items():
        if isinstance(schema, dict) and (schema.get("name") == "${var.schema}" or (name and key == name)):
            return str(key), schema
    return None


def _settings_targets(bundle: dict | None, bundle_name: str) -> list[tuple[str, dict[str, str]]]:
    """Each target's catalog, schema and secret scope as databricks.yml gives them, the default target first."""
    bundle = bundle or {}
    declared = bundle.get("variables") or {}
    targets = {k: t for k, t in (bundle.get("targets") or {}).items() if isinstance(t, dict)}
    if not targets:
        return [(name, {"catalog": f"<{name}-catalog>", "schema": f"<{name}-schema>",
                        "secret_scope": f"<{name}-secret-scope>"}) for name in ("dev", "prod")]
    own = _own_schema(bundle)
    found = []
    for name, target in sorted(targets.items(), key=lambda item: not item[1].get("default")):
        given = target.get("variables") or {}

        def value(var: str, fallback: str, given=given, name=name) -> str:
            raw = given.get(var, (declared.get(var) or {}).get("default") if isinstance(declared.get(var), dict)
                            else None)
            text = raw.replace("${workspace.current_user.short_name}", "{user}") if isinstance(raw, str) else ""
            return text if text and "${" not in text else fallback.format(target=name)

        if own:
            schema = own[1].get("name") or own[0]
            schema = value("schema", own[0]) if schema == "${var.schema}" else schema
            if target.get("mode") == "development":
                schema = f"dev_{{user}}_{schema}"
        else:
            schema = value("schema", "<{target}-schema>")
        found.append((name, {"catalog": value("catalog", "<{target}-catalog>"), "schema": schema,
                             "secret_scope": value("secret_scope", bundle_name + "-{target}")}))
    return found


# -- add catalog -----------------------------------------------------------------------------------------------

def cmd_add_catalog(project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add catalog works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    targets = (bundle or {}).get("targets") or {}
    if home := _old_home(project):
        return _move_first(home)
    script = project / "src" / f"{SETUP_JOB}.py"
    where = SETUP_LISTS
    try:
        kept = _json_block(project, where) if (project / where).is_file() else None
        moved = _old_lists(script) if kept is None else None         # dab-init 0.6 and older kept the lists in the script
    except ValueError as exc:
        ui.error(f"Cannot read your lists, so nothing was written: {exc}")
        return 1
    if moved is not None and not force:
        ui.error(f"src/{SETUP_JOB}.py is from an older dab-init and holds its own lists. To move them to {where} and renew the "
                 "script: `dab-init add catalog --force`")
        return 1
    own = moved if kept is None else kept
    schemas, developers, readers, volumes = "raw,silver,gold", "data-engineers", "none", "none"
    if own is None:
        schemas = ask_valid("Schemas to create (comma-separated)", schemas, check_schemas)
        schemas = ",".join(name.strip() for name in schemas.split(","))
        developers = ask_valid("Your team's group (full use of dev, read-only in prod)", developers, check_principal)
        readers = ask_valid("Read-only group (reads the last schema in prod; none: no such group)", readers, check_principal)
        shown = [("schemas", schemas), ("team's group", developers), ("read-only group", readers)]
    else:
        shown = [("lists", f"kept: your {where}" if moved is None else f"moved from src/{SETUP_JOB}.py to {where}")]
    if own is None or (moved is not None and "volumes" not in moved):
        names = schemas.split(",") if own is None else moved["schemas"]
        volumes = ask_valid(f"Volumes to create (as schema.volume, comma-separated, for example {names[0]}.landing,"
                            f"{names[0]}.checkpoint; none: no volumes)", volumes, lambda value: check_volumes(value, names))
        shown.append(("volumes", volumes))
        if moved is not None:
            moved = {"schemas": names, "volumes": _volumes_by_schema(volumes, names), "grants": moved["grants"]}
            own = moved
    answers = {"schemas": schemas, "developers_group": developers, "readers_group": readers, "volumes": volumes,
               "include_staging": "yes" if "staging" in targets else "no", "setup_catalog": "yes"}
    with _Rendered("catalog", answers) as out:
        made = out / where
        if kept is not None:                     # your lists live here: not even --force replaces them
            made.unlink()
        elif moved is not None:
            made.write_text(_config_text(moved), encoding="utf-8", newline="\n")
        config = own or json.loads(made.read_text(encoding="utf-8"))
        pairs = [(out, project)]
        if not confirm_write(_planned(pairs, force), shown):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    _print_missing_variables(bundle, ["catalog"], _bundle_name(bundle, project))
    if kept is not None:
        ui.done(f"Kept your {where}.")
    elif moved is not None:
        ui.done(f"Moved your lists (schemas, volumes, grants) from src/{SETUP_JOB}.py to {where}. JSON has no comments, so "
                "comments you added to the lists are only in git now.")
        docs = [name for name in ("AGENTS.md", "README.md", "docs/CICD_SETUP.md") if (project / name).is_file()
                and re.search(r"\bSCHEMAS\b|_GRANTS\b", (project / name).read_text(encoding="utf-8", errors="replace"))]
        if docs:
            ui.note(f"{', '.join(docs)} still say{'s' if len(docs) == 1 else ''} that the lists are in the script (SCHEMAS, "
                    f"_DEV_GRANTS): change that to {where}.")
    _catalog_notes(project, bundle, config, where, targets)
    return 0


def _json_block(project: Path, where: str) -> dict:
    """What a JSON file of the project holds; ValueError, with the file's name, when it is not a {...} block."""
    try:
        content = json.loads((project / where).read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"Mistake in {where}: {exc}") from exc
    if not isinstance(content, dict):
        raise ValueError(f"Mistake in {where}: it must be one block in braces.")
    return content


def _config_text(config: dict) -> str:
    """setup_catalog.json as the template writes it: each list on one line."""
    text = json.dumps(config, indent=2, ensure_ascii=False)
    return re.sub(r"\[\n\s+([^\[\]{}]*?)\n\s+\]", lambda m: "[" + re.sub(r",\n\s+", ", ", m[1]) + "]", text) + "\n"


def _volumes_by_schema(volumes: str, schemas: list[str]) -> dict[str, list[str]]:
    """{schema: [volumes]} of an answer such as raw.landing,gold.exports, with the schemas spelled as in the list."""
    found: dict[str, list[str]] = {}
    for pair in [] if volumes == "none" else volumes.split(","):
        schema, volume = pair.strip().split(".")
        names = found.setdefault(next(name for name in schemas if name.lower() == schema.lower()), [])
        if volume not in names:
            names.append(volume)
    return found


def _old_lists(script: Path) -> dict | None:
    """The lists that dab-init 0.6 and older kept at the top of setup_catalog.py; None when the script has none.

    Raises ValueError when a list is there but is not plain data. Defaults in its place would revoke what it grants.
    """
    if not script.is_file():
        return None
    try:
        body = ast.parse(script.read_text(encoding="utf-8")).body
    except SyntaxError as exc:
        raise ValueError(f"src/{script.name} is not valid Python ({exc.msg}, line {exc.lineno}).") from exc
    values = {}
    for node in body:
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Name) and node.value is not None:
            values[target.id] = node.value

    class Fill(ast.NodeTransformer):              # GRANTS refers to _DEV_GRANTS and the others by name
        def visit_Name(self, node):
            return values.get(node.id, node)

    lists = {}
    for name in ("SCHEMAS", "VOLUMES", "GRANTS"):
        if name in values:
            try:
                lists[name.lower()] = ast.literal_eval(Fill().visit(values[name]))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{name} in src/{script.name} is not a plain list or dict. Write it out, then run this "
                                 "again.") from exc
    if not lists:
        return None
    if not lists.get("schemas") or not lists.get("grants"):
        raise ValueError(f"src/{script.name} has no {'GRANTS' if lists.get('schemas') else 'SCHEMAS'}.")
    return lists


def _catalog_notes(project: Path, bundle: dict | None, config: dict, where: str, targets: dict) -> None:
    """What is left to do after add catalog: overlaps with the bundle, workflows, access, and how to run it."""
    resources = (bundle or {}).get("resources") or {}
    clashes = [f"catalogs.{key}" for key in resources.get("catalogs") or {}]
    clashes += [f"schemas.{key}" for key, schema in (resources.get("schemas") or {}).items()
                if isinstance(schema, dict) and schema.get("name") in (config.get("schemas") or [])]
    if clashes:
        ui.note(f"The bundle also creates {', '.join(clashes)}. Remove it from resources/ (or from {where}): a deploy "
                "fails on a catalog or schema that already exists.")
    volumes = {v for names in (config.get("volumes") or {}).values() for v in names}
    twice = [key for key, v in (resources.get("volumes") or {}).items() if key in volumes or (v or {}).get("name") in volumes]
    for key in twice:
        ui.note(f"The bundle declares volumes.{key} as well. Keep it in one place. To move it to {where}, do not just "
                "delete its YAML: the next deploy then deletes the volume and its files. While the YAML is still there, run this "
                "as whoever deploys each target, and delete the YAML after it:")
        ui.block("\n".join(f"  databricks bundle deployment unbind {key} -t {name}" for name in targets))
    others = [name for name in targets if name not in (config.get("grants") or {})]
    if others:
        ui.note(f"grants in {where} has no entry for the target {', '.join(others)}: add one, or the job fails there.")
    folder = (proj.git_root(project) or project) / ".github" / "workflows"
    flows = [f for f in folder.glob("deploy-*.yml") if "databricks bundle deploy" in f.read_text(encoding="utf-8")]
    if any(SETUP_JOB not in f.read_text(encoding="utf-8") for f in flows):
        ui.note("The deploy workflows don't run it yet: `dab-init add workflows --force` adds it before each deploy.")
    ui.steps("Next steps:", [
        (f"Check {where}: what to create, and who can do what. The groups must exist at account level", []),
        ("Whoever runs the job first owns the catalog, so let GitHub Actions do it. Its service principal needs, once",
         ["GRANT CREATE CATALOG ON METASTORE TO `<deploy-sp-application-id>`;"]),
        ("Try it", ["databricks bundle deploy -t dev --select jobs.setup_catalog",
                    "databricks bundle run -t dev setup_catalog"])])


# -- add volume ------------------------------------------------------------------------------------------------

def cmd_add_volume(name: str, project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if check_volume(name):
        ui.error(f"'{name}' is not a valid volume name: use lowercase letters, digits and underscores, starting with a "
                 "letter (for example landing).")
        return 2
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add volume works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    volumes = ((bundle or {}).get("resources") or {}).get("volumes") or {}
    if (project / "resources" / f"{name}.volume.yml").exists() or name in volumes:
        ui.error(f"A volume named {name} already exists in this bundle (resources/). Pick another name.")
        return 1
    if (project / "src" / f"{SETUP_JOB}.py").is_file():
        ui.say(f"This project creates its volumes with the {SETUP_JOB} job, which skips one that exists; a deploy would fail on "
               "it. Nothing was written.")
        where = SETUP_LISTS
        try:
            schemas = _json_block(project, where).get("schemas") or []
        except OSError:
            ui.note(f"This project is from an older dab-init. First run `dab-init add catalog --force`: it moves your lists to "
                    f"{where}. Then add the volume there.")
            return 0
        except ValueError as exc:
            ui.error(str(exc))
            return 1
        ui.say(f'Add it to "volumes" in {where}, under the schema you want ({", ".join(schemas)}):')
        ui.block(f'  "volumes": {{\n    "<schema>": ["{name}"]\n  }}')
        return 0
    default = _genie_schema_ref(bundle) or "raw"
    schema = ask_valid("Schema of the volume (it must exist before the deploy)", default,
                       lambda value: None if value == default else check_name(value))
    dev = _dev_target(bundle)
    with _Rendered("volume", {"volume_name": name, "volume_schema": schema, "dev_target": dev}) as out:
        pairs = [(out, project)]
        if not confirm_write(_planned(pairs, force), [("schema", schema), ("own copy per deployer in", dev or "no target")]):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    _print_missing_variables(bundle, ["catalog"], _bundle_name(bundle, project))
    ui.say(f"\nIts path, for a job parameter: `${{resources.volumes.{name}.volume_path}}`\n"
           "Whoever deploys needs CREATE VOLUME on the schema; the owner of the schema has it.")
    ui.steps("Try it:", [("Deploy it", ["databricks bundle deploy -t dev"]), ("See its path", ["databricks bundle summary -t dev"])])
    return 0


# -- add job ---------------------------------------------------------------------------------------------------

def _serverless_default(bundle: dict | None) -> str:
    classic = serverless = False
    for job in (((bundle or {}).get("resources") or {}).get("jobs") or {}).values():
        if not isinstance(job, dict):
            continue
        tasks = [t for t in job.get("tasks") or [] if isinstance(t, dict)]
        if job.get("job_clusters") or any(t.get("new_cluster") or t.get("existing_cluster_id")
                                          or t.get("job_cluster_key") for t in tasks):
            classic = True
        else:
            serverless = True
    return "no" if classic and not serverless else "yes"


def _schema_ref(bundle: dict | None) -> str:
    """How a resource names the project's schema: the bundle's own schema resource (development mode renames it,
    so only the resource reference finds it), else the schema variable."""
    own = _own_schema(bundle or {})
    return "${resources.schemas." + own[0] + ".name}" if own else "${var.schema}"


def cmd_add_job(name: str, project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if not NAME.match(name):
        ui.error(f"'{name}' is not a valid job name: use lowercase letters, digits and underscores, starting with a "
                 "letter (for example orders_daily).")
        return 2
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add job works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    jobs = (((bundle or {}).get("resources") or {}).get("jobs")) or {}
    if (project / "resources" / f"{name}.job.yml").exists() or name in jobs:
        ui.error(f"A job named {name} already exists in this bundle (resources/). Pick another name.")
        return 1
    if home := _old_home(project):
        return _move_first(home)
    needs_common = not (project / "src/common/settings.py").is_file()
    task_type = ask("Task type", "notebook", ["notebook", "python"])
    serverless = ask("Serverless compute?", _serverless_default(bundle), ["yes", "no"])
    schedule = ask("Schedule", "none", ["none", "daily"])
    hour = "6"
    if schedule == "daily":
        hour = ask("Hour of the daily run (UTC, 0-23)", "6", [str(h) for h in range(24)])
    answers = {"job_name": name, "task_type": task_type, "serverless": serverless,
               "schedule": schedule, "schedule_hour": hour, "node_type_id": proj.node_type_for(_host(bundle, "dev") or ""),
               "include_job": "yes"}
    shown = [("task type", task_type), ("serverless", serverless),
             ("schedule", f"daily at {hour}:00 UTC" if schedule == "daily" else "none")]
    common = _common_answers(bundle, _bundle_name(bundle, project))
    with contextlib.ExitStack() as stack:
        pairs = []
        if needs_common:
            ui.say("\nAdding src/common/ and src/config/ too: the job reads its settings with them.")
            pairs.append((stack.enter_context(_Rendered("common", common)), project))
        pairs.append((stack.enter_context(_Rendered("job", answers)), project))
        if not confirm_write(_planned(pairs, force), shown):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    if needs_common:
        _print_settings(common, bundle)
    ui.steps("Try it:", [("Deploy it", ["databricks bundle deploy -t dev"]), ("Run it", [f"databricks bundle run -t dev {name}"])])
    return 0


# -- add ai-gateway --------------------------------------------------------------------------------------------

# Suggestions only: any model name the provider accepts can be typed instead. OpenAI's list is copied from
# https://developers.openai.com/api/docs/models and its embeddings guide (read 2026-12-06), flagship first.
MODEL_SUGGESTIONS = {
    "anthropic": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
    "openai": ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"],
    "embedding": ["text-embedding-3-small", "text-embedding-3-large"],
}
PROVIDER_LABEL = {"anthropic": "Anthropic", "openai": "OpenAI"}


def _engine_note(bundle: dict | None) -> None:
    """These resources deploy only with the direct engine; say so when databricks.yml doesn't set it."""
    if bundle is not None and ((bundle.get("bundle") or {}).get("engine")) != "direct":
        ui.say()
        ui.note("These resources deploy only with the direct engine. Paste under bundle: in databricks.yml "
                "(dab-init never edits it):")
        ui.block("bundle:\n  engine: direct")


def cmd_add_ai_gateway(project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add ai-gateway works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    name = _bundle_name(bundle, project)
    resources = (bundle or {}).get("resources") or {}
    taken = [f"model_services.{key}" for key in ("chat", "embedding") if key in (resources.get("model_services") or {})]
    taken += [f"model_provider_services.{name}_{p}" for p in ("openai", "anthropic")
              if f"{name}_{p}" in (resources.get("model_provider_services") or {})]
    if taken:
        ui.error(f"This bundle already defines {', '.join(taken)}. add ai-gateway writes those keys, so nothing was "
                 "written; extend the existing services instead.")
        return 1
    a = _ai_gateway_answers(name)
    chosen = ["anthropic", "openai"] if a["providers"] == "both" else [a["providers"]]
    shown = [("providers", a["providers"])]
    shown += [(f"{p} model", a[f"{p}_model"]) for p in chosen]
    shown += [("primary", a["primary"])] if a["providers"] == "both" else []
    shown += [(f"{p} secret", a[f"{p}_secret"]) for p in chosen]
    shown += [("schema", a["ai_schema"]), ("chat service", a["chat_service"]),
              ("chat requests per user per minute", a["chat_limit"]), ("embedding", a["embedding"])]
    if a["embedding"] == "yes":
        shown += [("embedding model", a["embedding_model"]), ("embedding service", a["embedding_service"]),
                  ("embedding requests per user per minute", a["embedding_limit"])]
    shown += [("group", a["readers_group"])]
    if not confirm_write([_plan(project / "resources" / "ai_gateway.yml", force)], shown):
        return 0
    dev_target = _dev_target(bundle)
    with _Rendered("ai_gateway", {**a, "readers_group": json.dumps(a["readers_group"])[1:-1],
                                  "dev_target": dev_target}) as out:
        report = _place([(out, project)], force)
    _print_report(report)
    _engine_note(bundle)
    _print_missing_variables(bundle, ["catalog", "protect_data"], name)
    secrets = " and ".join(a[f"{p}_secret"] for p in chosen)
    schema = a["ai_schema"]
    ui.steps("Next steps, once per catalog (dev and prod):", [
        (f"Make sure the schema <catalog>.{schema} exists. This bundle does not create it: development mode would rename a "
         "bundle-made schema per developer", []),
        (f"Create the Unity Catalog secret{'s' if len(chosen) > 1 else ''} {secrets} in that schema: Catalog Explorer > <catalog> "
         f"> {schema} > Create > Secret. Never put a key in a file, a command line or a chat", []),
        ("Give the deploy service principal USE CATALOG, USE SCHEMA and CREATE_TABLE on the schema (the chat service writes its "
         "payload table there)", []),
        (f"Callers need USE CATALOG and USE SCHEMA; {a['readers_group']} gets EXECUTE on the services", [])])
    ui.heading("Call it with the OpenAI client:")
    ui.block(f'base_url = <workspace-url>/ai-gateway/mlflow/v1\nmodel = "<catalog>.{schema}.{a["chat_service"]}"')
    if dev_target:
        ui.say(f"In {dev_target} each developer, and CI, gets their own services (<you>: your short user name, as in \"[dev <you>]\"):")
        ui.block(f'model = "<catalog>.{schema}.dev_<you>_{a["chat_service"]}"')
        ui.say(f"Check them with `databricks bundle summary -t {dev_target}`.")
    ui.say("To change an answer later, edit resources/ai_gateway.yml and deploy.")
    return 0


def _dev_target(bundle: dict | None) -> str:
    """The target with mode: development, where each developer gets their own AI gateway services; "" if none.

    An unreadable databricks.yml gives "dev", the name dab-init and the Databricks templates use.
    """
    if bundle is None:
        return "dev"
    targets = bundle.get("targets") or {}
    return next((name for name, cfg in targets.items() if isinstance(cfg, dict) and cfg.get("mode") == "development"),
                "")


def _ai_gateway_answers(name: str) -> dict:
    """Every ai_gateway question, in order; the answers go into the file as they are (the group still escaped)."""
    a = {"bundle_name": name, "providers": ask("AI providers", "both", ["both", "openai", "anthropic"])}
    chosen = ["anthropic", "openai"] if a["providers"] == "both" else [a["providers"]]
    for p in chosen:
        a[f"{p}_model"] = choose(f"{PROVIDER_LABEL[p]} chat model", MODEL_SUGGESTIONS[p], MODEL_SUGGESTIONS[p][0],
                                 check_model)
    a["primary"] = (ask("Primary provider (the other is the fallback)", "anthropic", ["anthropic", "openai"])
                    if a["providers"] == "both" else chosen[0])
    for p in chosen:
        a[f"{p}_secret"] = ask_valid(f"{PROVIDER_LABEL[p]} API key secret "
                                     "(in Unity Catalog; the name, not the key)", f"{p}_api_key", check_name)
    a["ai_schema"] = ask_valid("Existing schema (for the services, secrets and payload table)", "ai", check_name)
    a["chat_service"] = ask_valid("Chat service name", f"{name}_chat", check_name)
    a["chat_limit"] = ask_valid("Chat requests per minute (per user)", "60", check_limit)
    a["embedding"] = "no" if "openai" not in chosen else ask("Add an embedding service? (OpenAI)", "yes",
                                                              ["yes", "no"])
    if a["embedding"] == "yes":
        a["embedding_model"] = choose("OpenAI embedding model", MODEL_SUGGESTIONS["embedding"],
                                      MODEL_SUGGESTIONS["embedding"][0], check_model)
        a["embedding_service"] = ask_valid("Embedding service name", f"{name}_embedding", check_name)
        a["embedding_limit"] = ask_valid("Embedding requests per minute (per user)", "600", check_limit)
    a["readers_group"] = ask_valid("Group allowed to call the services", "analysts", check_group)
    return a


# -- add genie -------------------------------------------------------------------------------------------------

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TABLES_PROMPT = "Tables (comma-separated: table, schema.table or catalog.schema.table)"


def _genie_schema_ref(bundle: dict | None) -> str | None:
    """What bare table names resolve to: the bundle's schema resource, the schema variable, or nothing."""
    ref = _schema_ref(bundle)
    if ref != "${var.schema}":
        return ref
    return ref if "schema" in ((bundle or {}).get("variables") or {}) else None


def _genie_tables(raw: str, schema_ref: str | None) -> list[str] | None:
    """Sorted table identifiers for the Genie definition, or None when a name is invalid or can't be placed."""
    tables = set()
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        pieces = part.split(".")
        if len(pieces) > 3 or not all(IDENTIFIER.match(p) for p in pieces):
            return None
        if len(pieces) == 1:
            if schema_ref is None:
                return None
            part = f"${{var.catalog}}.{schema_ref}.{part}"
        elif len(pieces) == 2:
            part = f"${{var.catalog}}.{part}"
        tables.add(part)
    return sorted(tables) or None


def cmd_add_genie(name: str, project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if not NAME.match(name):
        ui.error(f"'{name}' is not a valid name: use lowercase letters, digits and underscores, starting with a "
                 "letter (for example orders_analyst).")
        return 2
    if proj.bundle_file(project) is None:
        ui.error(f"No databricks.yml in {ui.whole(project)}: add genie works on a bundle. Pass --project <bundle folder>.")
        return 2
    bundle = _read_bundle(project)
    spaces = (((bundle or {}).get("resources") or {}).get("genie_spaces")) or {}
    if (project / "resources" / f"{name}.genie.yml").exists() or name in spaces:
        ui.error(f"A Genie agent named {name} already exists in this bundle (resources/). Pick another name.")
        return 1
    schema_ref = _genie_schema_ref(bundle)
    title = ask("Title", name.replace("_", " ").capitalize())
    description = ask("Description", f"Ask questions about {title}.")
    def check_tables(raw: str) -> str | None:
        if _genie_tables(raw, schema_ref):
            return None
        return ("Use names like orders, sales.orders or main.sales.orders (letters, digits and underscores)."
                + ("" if schema_ref else " This bundle has no schema variable or schema resource, so give "
                   "schema.table or catalog.schema.table."))

    tables = _genie_tables(ask_valid(TABLES_PROMPT, "", check_tables), schema_ref)
    warehouse = ask("SQL warehouse name (for the warehouse_id lookup)", "Serverless Starter Warehouse")
    group = ask_valid("Group that can run it in prod", "analysts", check_group)
    files = [project / "resources" / f"{name}.genie.yml"]
    sync = project / "tools" / "genie_sync.py"
    files.append(sync)
    shown = [("title", title), ("description", description), ("tables", ", ".join(tables)),
             ("warehouse", warehouse), ("prod group", group)]
    if not confirm_write([_plan(path, force) for path in files], shown):
        return 0
    answers = {"genie_name": name, "title": json.dumps(title)[1:-1], "description": json.dumps(description)[1:-1],
               "schema_ref": schema_ref or "${var.schema}",
               "tables_flow": json.dumps([{"identifier": table} for table in tables]),
               "readers_group": json.dumps(group)[1:-1]}
    with _Rendered("genie", answers) as out:
        report = _place([(out, project)], force)
    _print_report(report)
    _engine_note(bundle)
    _print_missing_variables(bundle, ["catalog", "warehouse_id", "protect_data"], _bundle_name(bundle, project),
                             warehouse=warehouse)
    ui.steps("Next steps:", [
        (f"The tables must exist in each target before its deploy (run the project's job there first): {', '.join(tables)}", []),
        (f'Deploy it, then open "[dev <you>] {title}" in Genie and tune it (instructions, example SQL, joins)',
         ["databricks bundle deploy -t dev"]),
        ("Write the tuned definition back, with ${var.catalog} and the schema reference, so prod gets prod tables. Then review "
         "the diff and commit", [f"python tools/genie_sync.py {name} --space-id <space id from the URL>"]),
        (f"Merge: CI deploys dev and prod. {group} gets CAN_RUN in prod; readers also need SELECT on the tables and CAN USE on "
         "the warehouse", [])])
    return 0


# -- new -------------------------------------------------------------------------------------------------------

def _existing(path: Path) -> Path:
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def _unimportable(name: str) -> bool:
    return keyword.iskeyword(name) or name in sys.stdlib_module_names or name == "test"


def _run_step(cmd: list[str], cwd: Path, run, failures: list[str], missing: str | None = None) -> bool:
    shown = " ".join(cmd)
    ui.step(shown)
    try:
        proc = run(cmd, cwd=str(cwd))
    except FileNotFoundError:
        failures.append(missing or f"{cmd[0]} was not found; run `{shown}` in {cwd} once it is installed.")
        return False
    if proc.returncode != 0:
        failures.append(f"`{shown}` failed; run it again in {cwd}")
        return False
    if ui.fancy():
        ui.done(f"`{shown}`")
    return True


def _git_init(dest: Path, name: str, branches: list[str], run, failures: list[str]) -> bool:
    message = f"Create {name} with dab-init {__version__}"
    branches = [b for b in dict.fromkeys(branches) if b != "main"]
    by_hand = f'in {dest}: git init -b main, git add -A, git commit -m "{message}"' + "".join(
        f", git branch {b}" for b in branches)

    def quiet(*args: str):
        return run([git(), *args], cwd=str(dest), capture_output=True, text=True)

    try:
        if quiet("init", "-b", "main").returncode != 0:          # git older than 2.28
            quiet("init")
            quiet("symbolic-ref", "HEAD", "refs/heads/main")
        for args in (("add", "-A"), ("commit", "-q", "-m", message)) + tuple(("branch", b) for b in branches):
            proc = quiet(*args)
            if proc.returncode != 0:
                detail = ((proc.stderr or proc.stdout or "").strip().splitlines() or [""])[-1]
                failures.append(f"git {args[0]} failed ({detail}); finish by hand {by_hand}")
                return False
    except FileNotFoundError:
        failures.append(f"git was not found; {by_hand}")
        return False
    ui.done("git: main with the first commit" + (f", and {', '.join(branches)}" if branches else ""))
    return True


def _python312(run) -> list[str] | None:
    for candidate in (["py", "-3.12"], ["python3.12"]):
        try:
            if run([*candidate, "--version"], capture_output=True, text=True).returncode == 0:
                return candidate
        except FileNotFoundError:
            continue
    return None


def _dependencies_and_tests(dest: Path, manager: str, run, failures: list[str]) -> bool:
    if manager == "pip":
        python = _python312(run)
        if python is None:
            failures.append("Python 3.12 was not found, so the dependencies were not installed. Install Python 3.12 "
                            "or run `uv python install 3.12`, then in the project: py -3.12 -m venv .venv (or "
                            "python3.12 -m venv .venv) and .venv's python -m pip install -r requirements-dev.txt -e .")
            return False
        venv_python = dest / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        ok = _run_step([*python, "-m", "venv", ".venv"], dest, run, failures) and _run_step(
            [str(venv_python), "-m", "pip", "install", "-r", "requirements-dev.txt", "-e", "."], dest, run, failures)
        if ok:
            _run_step([str(venv_python), "-m", "pytest", "-q", "tests/common"], dest, run, failures)
        return ok
    no_uv = ("uv is not installed (https://docs.astral.sh/uv/getting-started/installation/); install it, "
             f"then run `uv sync` in {dest}")
    attempt: list[str] = []
    link: list[str] = []
    ok = _run_step(["uv", "sync"], dest, run, attempt, missing=no_uv)
    if not ok and attempt != [no_uv]:
        # uv hardlinks packages from its cache; some Windows and OneDrive folders refuse that (os error 396)
        ui.say()
        ui.note("`uv sync` failed. Trying again with `--link-mode=copy`, which copies the packages from uv's cache "
                "instead of hardlinking them.")
        link, attempt = ["--link-mode=copy"], []
        ok = _run_step(["uv", "sync", *link], dest, run, attempt)
    failures.extend(attempt)
    if ok:
        _run_step(["uv", "run", *link, "pytest", "-q", "tests/common"], dest, run, failures)
    return ok


def cmd_new(output_dir: Path, profile: str | None, config_file: Path | None, git: bool, sync: bool,
            validate: bool, run=subprocess.run) -> int:
    output_dir = Path(output_dir).resolve()
    try:
        preflight(need_git=git, run=run)
    except StepError as exc:
        ui.error(f"Error: {exc}")
        return 1
    given = None
    if config_file is not None:
        try:
            given = json.loads(Path(config_file).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            ui.error(f"Error: cannot read the answers in {config_file}: {exc}")
            return 2
    else:
        ui.banner("Databricks projects with CI/CD, settings and tests ready", __version__)
        try:
            with ui.waiting("Checking your Databricks sign-in ..."):
                host = signed_in_host(profile, run)
        except StepError as exc:
            ui.error(f"Error: {exc}")
            return 1
        ui.done(f"Signed in to {host}")
        ui.say("Enter takes the answer that is already there. Ctrl+C stops, and nothing is written.")
        given = questions.new_project(host, ask_valid)
        ui.say()
    tmp = Path(tempfile.mkdtemp(prefix="dab-init "))
    try:
        try:
            with ui.waiting("Creating the project ..."):
                out = render_template("project", given, tmp / "out", profile=profile, run=run)
        except StepError as exc:
            ui.error(f"Error: {exc}")
            return 1
        made = next((d for d in sorted(out.iterdir()) if (d / ".dab-init.json").is_file()), None)
        if made is None:
            ui.error("Error: the template produced no project (no .dab-init.json).")
            return 1
        data = json.loads((made / ".dab-init.json").read_text(encoding="utf-8"))
        answers = data["answers"]
        name = answers["project_name"]
        for package in dict.fromkeys((name, answers.get("package_name", name))):
            if _unimportable(package):
                ui.error(f"Error: '{package}' cannot name the project's Python package: it is a Python keyword or a "
                         f"standard-library module, so `import {package}` would not find this project. Nothing was "
                         "created; pick another project name.")
                return 1
        dest = output_dir / name
        if dest.exists():
            ui.error(f"Error: {ui.whole(dest)} already exists. dab-init never overwrites; pick another project name or "
                     "OUTPUT_DIR.")
            return 1
        root = proj.git_root(_existing(output_dir), run=run)
        if root is not None:                       # the repository's root gets the workflows, as add workflows does
            shutil.rmtree(made / ".github", ignore_errors=True)
            (made / "docs" / "CICD_SETUP.md").unlink(missing_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(made), str(dest))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    ui.done(f"Created {ui.whole(dest)}")
    added = _other_schemas(answers.get("volumes", "none"), answers.get("schemas", "").split(","))
    if added:
        ui.note(f"The setup job also creates the schema {', '.join(added)}, which only your volumes name. Not what you meant? "
                f"Change schemas and volumes in {SETUP_LISTS}.")
    failures: list[str] = []
    if root is not None:
        answers.update(working_directory=Path(os.path.relpath(dest, root.resolve())).as_posix(),
                       workflow_suffix=f"-{name}")
        ui.say(f"{ui.whole(output_dir)} is inside the git repository {ui.whole(root)}: no new repository; the workflows go to its root.")
        try:
            _print_report(_write_workflows(dest, root, answers, force=False))
        except StepError as exc:
            failures.append(f"workflows: {exc} Run: dab-init add workflows --project \"{dest}\"")
    data["answers"] = answers
    data["dab_init_version"] = __version__
    (dest / ".dab-init.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    doc = dest / "docs" / "CICD_SETUP.md"
    if doc.is_file():
        with doc.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## Next steps\n\n{checklist(answers, git_done=True, deps_done=True)}\n")

    git_done = root is not None
    if git and root is None:
        branches = [answers.get("dev_branch", "develop")] + (["staging"] if answers.get("include_staging") == "yes"
                                                              else [])
        git_done = _git_init(dest, name, branches, run, failures)
    deps_done = sync and _dependencies_and_tests(dest, answers.get("package_manager", "uv"), run, failures)
    if deps_done and git_done and root is None and (dest / "uv.lock").is_file():
        ui.say("\nuv.lock was created after the first commit: commit it too (`git add uv.lock`).")
    if validate:
        _run_step([databricks(), "bundle", "validate", "-t", "dev"] + (["--profile", profile] if profile else []),
                  dest, run, failures)
    ui.steps("Next steps:", next_steps(answers, git_done=git_done, deps_done=deps_done))
    if failures:
        ui.heading("Not everything finished (the project is kept):")
        for failure in failures:
            ui.say(f"- {failure}")
        return 1
    return 0


# -- entry point -----------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dab-init",
        description="Start a Databricks bundle project with CI/CD and common code ready, "
                    "or add those pieces to an existing project.",
        epilog=COMMANDS,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    sub = parser.add_subparsers(dest="command")

    new = sub.add_parser("new", help="create a bundle project")
    new.add_argument("output_dir", nargs="?", default=".", help="folder the project folder is created in")
    new.add_argument("--profile", help="Databricks CLI profile (its host is the default dev workspace)")
    new.add_argument("--config-file", help="JSON answers for the template prompts (no prompts then)")
    new.add_argument("--no-git", action="store_true", help="do not create a git repository")
    new.add_argument("--no-sync", action="store_true", help="do not install dependencies or run the tests")
    new.add_argument("--validate", action="store_true", help="run `databricks bundle validate -t dev` at the end")

    add = sub.add_parser("add", help="add workflows, common code or a job to an existing project")
    assets = add.add_subparsers(dest="asset")
    for name, text in (("workflows", "GitHub Actions branch flow and docs/CICD_SETUP.md"),
                       ("common", "src/common/, src/config/settings.json and their tests"),
                       ("catalog", "the job that creates the catalog, schemas, volumes and grants: src/setup_catalog.py"),
                       ("volume", "a Unity Catalog volume for files: resources/NAME.volume.yml"),
                       ("job", "a job: resources/NAME.job.yml and src/NAME.py"),
                       ("ai-gateway", "Unity AI Gateway provider and model services: resources/ai_gateway.yml"),
                       ("genie", "a Genie agent the bundle creates: resources/NAME.genie.yml, tools/genie_sync.py")):
        p = assets.add_parser(name, help=text)
        if name in ("volume", "job", "genie"):
            p.add_argument("name", help=f"{name} name: lowercase letters, digits and underscores")
        p.add_argument("--project", default=".", help="project folder (default: the current folder)")
        p.add_argument("--force", action="store_true", help="replace files that already exist (listed first)")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")         # odd characters in paths must not crash the output
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    if args.version:
        ui.say(f"dab-init {__version__}")
        return 0
    if not args.command:
        ui.commands(COMMANDS)
        return 0
    if args.command == "add" and not args.asset:
        ui.commands(COMMANDS)
        return 2
    try:
        if args.command == "new":
            return cmd_new(Path(args.output_dir), args.profile, Path(args.config_file) if args.config_file else None,
                           not args.no_git, not args.no_sync, args.validate)
        if args.command == "add":
            project = Path(args.project)
            if args.asset == "workflows":
                return cmd_add_workflows(project, args.force)
            if args.asset == "common":
                return cmd_add_common(project, args.force)
            if args.asset == "catalog":
                return cmd_add_catalog(project, args.force)
            if args.asset == "volume":
                return cmd_add_volume(args.name, project, args.force)
            if args.asset == "ai-gateway":
                return cmd_add_ai_gateway(project, args.force)
            if args.asset == "genie":
                return cmd_add_genie(args.name, project, args.force)
            return cmd_add_job(args.name, project, args.force)
    except StepError as exc:
        ui.error(f"Error: {exc}")
        return 1
    except GaveUp as exc:
        ui.error(f"Error: {exc} Nothing was written.")
        return 2
    except KeyboardInterrupt:
        ui.error("\nStopped.")
        return 130
