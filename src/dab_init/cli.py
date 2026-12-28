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

from . import __version__, project as proj
from .checklist import checklist
from .steps import CopyReport, StepError, copy_into, databricks, git, preflight, render_template

COMMANDS = """\
Commands:
  dab-init new [OUTPUT_DIR]   create a bundle project (prompts like `databricks bundle init`)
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
    hint = f" ({', '.join(choices)})" if choices else ""
    while True:
        try:
            answer = input(f"{prompt}{hint} [{default}]: ").strip()
        except EOFError:
            answer = ""
        answer = answer or default
        if not choices or answer in choices:
            return answer
        print(f"  Choose one of: {', '.join(choices)}")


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
        print(f"  {error}")
    raise GaveUp(f"No valid answer for: {prompt}.")


def choose(prompt: str, suggestions: list[str], default: str, check) -> str:
    """A numbered list of suggestions; the answer is a number from the list or a typed name that check() accepts."""
    print(f"{prompt}:\n  " + "  ".join(f"{n}) {s}" for n, s in enumerate(suggestions, 1)))
    for _ in range(3):
        answer = ask(f"{prompt} (number or name)", default).strip()
        if answer.isdigit():
            if 1 <= int(answer) <= len(suggestions):
                return suggestions[int(answer) - 1]
            error = f"Pick 1-{len(suggestions)}, or type a name."
        else:
            error = check(answer)
            if error is None:
                return answer
        print(f"  {error}")
    raise GaveUp(f"No valid answer for: {prompt}.")


def confirm_write(files: list[str], answers: list[tuple[str, str]]) -> bool:
    """Show what is about to be written and ask once; nothing is written on "no"."""
    print("\nAbout to write:")
    for path in files:
        print(f"  {path}")
    if answers:
        print("With:")
        for name, value in answers:
            print(f"  {name}: {value}")
    if ask("Write these files?", "yes", ["yes", "no"]) == "yes":
        return True
    print("Nothing was written.")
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
    """Copy rendered folders into place; with --force, list what will be replaced before writing anything."""
    existing = [dst / p.relative_to(src) for src, dst in pairs if src.is_dir()
                for p in sorted(src.rglob("*")) if p.is_file() and (dst / p.relative_to(src)).exists()]
    if force and existing:
        print("Replacing (--force):")
        for path in existing:
            print(f"  {_show(path)}")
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
                target = dst / p.relative_to(src)
                note = "" if not target.exists() else " (replaced: --force)" if force else " (already there, kept)"
                files.append(_show(target) + note)
    return files


def _print_report(report: CopyReport) -> None:
    if report.written:
        print("Wrote:")
        for path in report.written:
            print(f"  {_show(path)}")
    if report.skipped:
        print("Skipped, already there (run again with --force to replace exactly these):")
        for path in report.skipped:
            print(f"  {_show(path)}")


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
        print(f"Note: {exc}\n  Continuing with questions instead; the house-rule check is skipped.")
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
        print("  A workspace URL starts with https://, for example https://adb-123.4.azuredatabricks.net")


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
    print("\ndatabricks.yml needs these variables (dab-init never edits it; paste them):\nvariables:")
    for name in missing:
        print(VARIABLES[name].format(bundle=bundle_name, **values))
    per_target = [name for name in missing if name in PER_TARGET]
    if per_target:
        print("and give each target its value:\ntargets:")
        for index, target in enumerate(("dev", "prod")):
            print(f"  {target}:\n    variables:")
            for name in per_target:
                print(f"      {name}: {PER_TARGET[name][index].format(bundle=bundle_name)}")


def _package_guess(name: str) -> str:
    """A package name from a project name: ConsumerReviews or consumer-reviews gives consumer_reviews."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    return re.sub(r"[^a-z0-9_]+", "_", snake).strip("_")


def _package(project: Path) -> str:
    """The package common/ goes into: found, chosen from several, or named by the user."""
    names = proj.package_names(project)
    if len(names) == 1:
        return names[0]
    if names:
        return ask("Python package for common/", names[0], names)
    src = project / "src"
    folders = {d.name.lower(): d.name for d in src.iterdir() if d.is_dir()} if src.is_dir() else {}

    def check(answer: str) -> str | None:
        if not NAME.match(answer):
            return ("Use lowercase letters, digits and underscores, starting with a letter "
                    "(for example consumer_reviews).")
        folder = folders.get(answer)
        if folder is not None and folder != answer:
            return (f"src/{folder} already exists, and Windows and macOS treat src/{answer} as that same folder, "
                    f"so `import {answer}` would not find it. Pick a name that differs by more than capitals.")
        return None

    guess = _package_guess(proj.pyproject_name(project / "pyproject.toml") or project.name)
    return ask_valid("Python package for common/ (created under src/)",
                     guess if check(guess) is None else "my_package", check)


WORKFLOW_ANSWERS = ("project_name", "dev_branch", "pr_checks", "ci_auth", "package_manager", "dev_host", "prod_host",
                    "dev_catalog", "prod_catalog", "working_directory", "workflow_suffix", "include_staging",
                    "staging_host", "staging_catalog", "setup_catalog")
SETUP_JOB = "setup_catalog"
STAGING_QUESTION = "Deploy a staging workspace from the staging branch?"
SIGN_IN_QUESTION = ("How do GitHub Actions sign in to Databricks? secret: an OAuth secret of each deploy service "
                    "principal, stored in GitHub; oidc: a federation policy, needs a Databricks account admin")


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
        print(f"No databricks.yml in {project}: add workflows works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    if bundle is not None:
        missing = [t for t in ("dev", "prod") if t not in (bundle.get("targets") or {})]
        if missing:
            print(f"databricks.yml has no {' or '.join(repr(t) for t in missing)} target: the workflows deploy "
                  f"with -t dev and -t prod. Add the targets, for example:\n{TARGETS_YAML}", file=sys.stderr)
            return 1
    name = _bundle_name(bundle, project)
    dev_host = _host(bundle, "dev") or _ask_host("Dev", None)
    prod_host = _host(bundle, "prod") or _ask_host("Prod", dev_host)
    dev_catalog = _catalog(bundle, "dev") or ask("Dev catalog", "dev")
    prod_catalog = _catalog(bundle, "prod") or ask("Prod catalog", "prod")
    manager = proj.package_manager(project) or ask("Package manager", "uv", ["uv", "pip"])
    dev_branch = ask("Dev branch (its merges deploy the dev workspace; main deploys prod)", "develop")
    pr_checks = ask("Run lint, tests and a dev plan on pull requests?", "no", ["yes", "no"])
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
            print(f"Note: {project} is not inside the repository {root}; writing the workflows in the project.")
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
        print(f"\nNo git repository holds {project}. GitHub runs workflows only from .github/workflows at the "
              "repository root, so make this folder the repository root (git init -b main).")
    if bundle is not None:
        findings = proj.house_rule_findings(bundle)
        if findings:
            print("\nHouse rules: fix these before the first prod deploy (paste the YAML):")
            for finding in findings:
                print(f"- {finding}")
    if include_staging == "yes" and not has_staging:
        print("\nAdd this staging target to databricks.yml, under targets (the staging workflow deploys -t staging):\n"
              + _staging_yaml(name, staging_host, staging_catalog))
    print("\n" + checklist(answers, git_done=root is not None, deps_done=True))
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
        print(f"No pyproject.toml in {project}: add common needs a Python project. Pass --project <folder>.",
              file=sys.stderr)
        return 2
    package = _package(project)
    bundle = _read_bundle(project) if proj.bundle_file(project) else None
    answers = _common_answers(package, bundle, _bundle_name(bundle, project))
    values = Path("src") / package / "config" / "settings.json"
    kept = (project / values).is_file()
    with _Rendered("common", answers) as out:
        if kept:                                # your own values live here: not even --force replaces them
            (out / values).unlink()
        if not confirm_write(_planned([(out, project)], force), [("package", package)]):
            return 0
        report = _place([(out, project)], force)
    _print_report(report)
    if kept:
        print(f"\nKept your {values.as_posix()}. In databricks.yml the values are:")
    _print_settings(package, answers, bundle)
    return 0


def _common_answers(package: str, bundle: dict | None, bundle_name: str) -> dict[str, str]:
    """What config/settings.json needs: each environment's catalog and secret scope."""
    targets = dict(_settings_targets(bundle, bundle_name))
    declared = {k: t for k, t in (((bundle or {}).get("targets")) or {}).items() if isinstance(t, dict)}
    dev = next(iter(targets))
    prod = "prod" if "prod" in targets else next((k for k, t in declared.items() if t.get("mode") == "production"),
                                                 None)
    answers = {"package_name": package}
    for env, name in (("dev", dev), ("prod", prod)):
        values = (targets.get(name) if name else None) or {
            "catalog": f"<{env}-catalog>", "secret_scope": f"<{env}-secret-scope>"}
        answers |= {f"{env}_catalog": values["catalog"], f"{env}_scope": values["secret_scope"]}
    staging = targets.get("staging")
    answers["include_staging"] = "yes" if staging else "no"
    if staging:
        answers |= {"staging_catalog": staging["catalog"], "staging_scope": staging["secret_scope"]}
    return answers


def _print_settings(package: str, answers: dict[str, str], bundle: dict | None) -> None:
    where = "filled in from databricks.yml" if bundle is not None else "to fill in (no databricks.yml found)"
    print(f"\nSettings(spark) reads src/{package}/config/settings.json, {where}:")
    envs = ("dev", "staging", "prod") if answers.get("include_staging") == "yes" else ("dev", "prod")
    for env in envs:
        print(f"  {env}: catalog {answers[env + '_catalog']}, secret scope {answers[env + '_scope']}")
    print("Keep it in step with databricks.yml, and commit the config folder with the code.")
    others = [name for name in (bundle or {}).get("targets") or {} if name not in envs]
    if others:
        print(f"It has no values for the target {', '.join(others)}: add a block with that name, or Settings fails there.")
    silent = [key for key, job in _jobs(bundle).items() if key != SETUP_JOB and not _passes_env(job)]
    if silent:
        print(f"\nThe environment is the job parameter env, and dev without it. {', '.join(silent)} does not pass env, so "
              "with Settings it would use dev's values in prod too. Add to the job:\n"
              "      parameters:\n        - name: env\n          default: ${bundle.target}\n"
              "A Python-file task takes parameters: [\"--env\", \"${bundle.target}\"] and Settings(spark, env_override=...).")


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
        print(f"No databricks.yml in {project}: add catalog works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    targets = (bundle or {}).get("targets") or {}
    script = project / "src" / f"{SETUP_JOB}.py"
    lists = _own_lists(script) if force else None      # --force renews the class and keeps the lists at the top
    schemas, developers, readers, shown = "raw,silver,gold", "data-engineers", "none", []
    if lists is None:
        schemas = ask_valid("Schemas to create (comma-separated)", schemas, check_schemas)
        schemas = ",".join(name.strip() for name in schemas.split(","))
        developers = ask_valid("Your team's group: full use of dev, read-only in prod", developers, check_principal)
        readers = ask_valid("Read-only group for the last schema in prod (none: no such group)", readers, check_principal)
        shown = [("schemas", schemas), ("team's group", developers), ("read-only group", readers)]
    else:
        schemas = ",".join(_script_value(lists, "SCHEMAS") or ["raw"])
        shown = [("lists", f"kept from your src/{SETUP_JOB}.py")]
    volumes, names = "none", schemas.split(",")
    if lists is None or _script_value(lists, "VOLUMES") is None:
        volumes = ask_valid(f"Volumes to create, as schema.volume (comma-separated, for example {names[0]}.landing,"
                            f"{names[0]}.checkpoint; none: no volumes)", volumes, lambda value: check_volumes(value, names))
        shown.append(("volumes", volumes))
    answers = {"schemas": schemas, "developers_group": developers, "readers_group": readers,
               "include_staging": "yes" if "staging" in targets else "no", "setup_catalog": "yes",
               "volumes": volumes}
    with _Rendered("catalog", answers) as out:
        if lists is not None:
            made = out / "src" / f"{SETUP_JOB}.py"
            made.write_text(_with_lists(made.read_text(encoding="utf-8"), lists), encoding="utf-8", newline="\n")
        pairs = [(out, project)]
        if not confirm_write(_planned(pairs, force), shown):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    _print_missing_variables(bundle, ["catalog"], _bundle_name(bundle, project))
    if lists is not None:
        print(f"\nKept your lists (SCHEMAS, VOLUMES, grants) in src/{SETUP_JOB}.py and renewed the class below them.")
    _catalog_notes(project, bundle, schemas.split(","), targets)
    return 0


# The two headings in setup_catalog.py: the lists to edit are between them, the class comes after.
_LISTS_START, _LISTS_END = "# What to create, in every environment's catalog", "# The setup\n"


def _own_lists(script: Path) -> str | None:
    """The part of an existing setup_catalog.py that holds SCHEMAS, VOLUMES and the grants; None when it has no such part."""
    if not script.is_file():
        return None
    text = script.read_text(encoding="utf-8")
    start, end = text.find(_LISTS_START), text.find(_LISTS_END)
    return text[start:end] if 0 <= start < end and _script_value(text[start:end], "SCHEMAS") else None


def _with_lists(new: str, lists: str) -> str:
    """The new script with the lists of the old one, plus VOLUMES when the old one had none."""
    start, end = new.index(_LISTS_START), new.index(_LISTS_END)
    if _script_value(lists, "VOLUMES") is None:
        fresh, rule = new[start:end], "# " + "-" * 75 + "\n# Who can do what"
        block = fresh[fresh.index("# Volumes for files"):fresh.index(rule)]
        at = lists.find(rule)
        lists = lists[:at] + block + lists[at:] if at >= 0 else lists.rstrip("\n") + "\n\n" + block
    return new[:start] + lists + new[end:]


def _script_value(text: str, name: str):
    """The value a script gives to a name at its top level (SCHEMAS, VOLUMES), or None."""
    try:
        body = ast.parse(text).body
    except SyntaxError:
        return None
    for node in body:
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Name) and target.id == name:
            try:
                return ast.literal_eval(node.value)
            except (ValueError, TypeError):
                return None
    return None


def _catalog_notes(project: Path, bundle: dict | None, schemas: list[str], targets: dict) -> None:
    """What is left to do after add catalog: overlaps with the bundle, workflows, access, and how to run it."""
    resources = (bundle or {}).get("resources") or {}
    clashes = [f"catalogs.{key}" for key in resources.get("catalogs") or {}]
    clashes += [f"schemas.{key}" for key, schema in (resources.get("schemas") or {}).items()
                if isinstance(schema, dict) and schema.get("name") in schemas]
    if clashes:
        print(f"\nThe bundle also creates {', '.join(clashes)}. Remove it from resources/ (or from SCHEMAS): a deploy "
              "fails on a catalog or schema that already exists.")
    script = (project / "src" / f"{SETUP_JOB}.py").read_text(encoding="utf-8")
    volumes = {v for names in (_script_value(script, "VOLUMES") or {}).values() for v in names}
    twice = [key for key, v in (resources.get("volumes") or {}).items() if key in volumes or (v or {}).get("name") in volumes]
    for key in twice:
        print(f"\nThe bundle declares volumes.{key} as well. Keep it in one place. To move it to VOLUMES, do not just delete "
              "its YAML: the next deploy then deletes the volume and its files. While the YAML is still there, run this as "
                  "whoever deploys each target, and delete the YAML after it:")
        print("\n".join(f"  databricks bundle deployment unbind {key} -t {name}" for name in targets))
    others = [name for name in targets if name not in ("dev", "staging", "prod")]
    if others:
        print(f"\nGRANTS in src/setup_catalog.py has no entry for the target {', '.join(others)}: add one, or the job "
              "fails there.")
    folder = (proj.git_root(project) or project) / ".github" / "workflows"
    flows = [f for f in folder.glob("deploy-*.yml") if "databricks bundle deploy" in f.read_text(encoding="utf-8")]
    if any(SETUP_JOB not in f.read_text(encoding="utf-8") for f in flows):
        print("\nThe deploy workflows don't run it yet: dab-init add workflows --force adds it before each deploy.")
    print("\nWho can do what is in _DEV_GRANTS and _PROD_GRANTS, at the top of src/setup_catalog.py. The groups must "
          "exist at account level.\nWhoever runs the job first owns the catalog, so let GitHub Actions do it. Its service "
          "principal needs, once:\n  GRANT CREATE CATALOG ON METASTORE TO `<deploy-sp-application-id>`;\n"
          "Try it: databricks bundle deploy -t dev --select jobs.setup_catalog, then databricks bundle run -t dev "
          "setup_catalog")


# -- add volume ------------------------------------------------------------------------------------------------

def _first_schema(project: Path, bundle: dict | None) -> str:
    """Where a new volume goes: the first schema the setup job creates, else the bundle's own schema, else raw."""
    script = project / "src" / f"{SETUP_JOB}.py"
    if script.is_file():
        found = re.search(r"^SCHEMAS\b[^=\n]*=\s*[\[(]\s*[\"']([A-Za-z_]\w*)[\"']", script.read_text(encoding="utf-8"), re.M)
        if found:
            return found.group(1)
    return _genie_schema_ref(bundle) or "raw"


def cmd_add_volume(name: str, project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if check_volume(name):
        print(f"'{name}' is not a valid volume name: use lowercase letters, digits and underscores, starting with a "
              "letter (for example landing).", file=sys.stderr)
        return 2
    if proj.bundle_file(project) is None:
        print(f"No databricks.yml in {project}: add volume works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    volumes = ((bundle or {}).get("resources") or {}).get("volumes") or {}
    if (project / "resources" / f"{name}.volume.yml").exists() or name in volumes:
        print(f"A volume named {name} already exists in this bundle (resources/). Pick another name.", file=sys.stderr)
        return 1
    if (project / "src" / f"{SETUP_JOB}.py").is_file():
        schemas = _script_value((project / "src" / f"{SETUP_JOB}.py").read_text(encoding="utf-8"), "SCHEMAS") or []
        print(f"This project creates its volumes with the {SETUP_JOB} job, which skips one that exists; a deploy would fail on "
              f"it. Nothing was written. Add it to VOLUMES in src/{SETUP_JOB}.py, under the schema you want "
              f"({', '.join(schemas) or 'see SCHEMAS'}):\n\nVOLUMES: Dict[str, List[str]] = {{\n"
              f'    "<schema>": ["{name}"],\n}}\n\nNo VOLUMES in that file? It is older: dab-init add catalog --force adds it and '
              "keeps your lists.")
        return 0
    default = _first_schema(project, bundle)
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
    print(f"\nIts path, for a job parameter: ${{resources.volumes.{name}.volume_path}}\n"
          "Whoever deploys needs CREATE VOLUME on the schema; the owner of the schema has it.\n"
          "Try it: databricks bundle deploy -t dev, then databricks bundle summary -t dev")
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
        print(f"'{name}' is not a valid job name: use lowercase letters, digits and underscores, starting with a "
              "letter (for example orders_daily).", file=sys.stderr)
        return 2
    if proj.bundle_file(project) is None:
        print(f"No databricks.yml in {project}: add job works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    jobs = (((bundle or {}).get("resources") or {}).get("jobs")) or {}
    if (project / "resources" / f"{name}.job.yml").exists() or name in jobs:
        print(f"A job named {name} already exists in this bundle (resources/). Pick another name.", file=sys.stderr)
        return 1
    package = _package(project)
    needs_common = not (project / "src" / package / "common" / "settings.py").is_file()
    task_type = ask("Task type", "notebook", ["notebook", "python"])
    serverless = ask("Serverless compute?", _serverless_default(bundle), ["yes", "no"])
    schedule = ask("Schedule", "none", ["none", "daily"])
    hour = "6"
    if schedule == "daily":
        hour = ask("Hour of the daily run, UTC (0-23)", "6", [str(h) for h in range(24)])
    answers = {"job_name": name, "package_name": package, "task_type": task_type, "serverless": serverless,
               "schedule": schedule, "schedule_hour": hour, "node_type_id": proj.node_type_for(_host(bundle, "dev") or ""),
               "include_job": "yes"}
    shown = [("task type", task_type), ("serverless", serverless),
             ("schedule", f"daily at {hour}:00 UTC" if schedule == "daily" else "none"), ("package", package)]
    common = _common_answers(package, bundle, _bundle_name(bundle, project))
    with contextlib.ExitStack() as stack:
        pairs = []
        if needs_common:
            print(f"\nAdding common/ too: the job reads its settings with {package}.common.")
            pairs.append((stack.enter_context(_Rendered("common", common)), project))
        pairs.append((stack.enter_context(_Rendered("job", answers)), project))
        if not confirm_write(_planned(pairs, force), shown):
            return 0
        report = _place(pairs, force)
    _print_report(report)
    if needs_common:
        _print_settings(package, common, bundle)
    elif not (project / "src" / package / "config" / "settings.json").is_file():
        print(f"\nThis project's src/{package}/common/settings.py is older and ignores the job's env. To move its values to "
              "config/settings.json: dab-init add common --force")
    print(f"\nTry it: databricks bundle deploy -t dev, then databricks bundle run -t dev {name}")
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
        print("\nThese resources deploy only with the direct engine. Paste under bundle: in databricks.yml "
              "(dab-init never edits it):\nbundle:\n  engine: direct")


def cmd_add_ai_gateway(project: Path, force: bool) -> int:
    project = Path(project).resolve()
    if proj.bundle_file(project) is None:
        print(f"No databricks.yml in {project}: add ai-gateway works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    name = _bundle_name(bundle, project)
    resources = (bundle or {}).get("resources") or {}
    taken = [f"model_services.{key}" for key in ("chat", "embedding") if key in (resources.get("model_services") or {})]
    taken += [f"model_provider_services.{name}_{p}" for p in ("openai", "anthropic")
              if f"{name}_{p}" in (resources.get("model_provider_services") or {})]
    if taken:
        print(f"This bundle already defines {', '.join(taken)}. add ai-gateway writes those keys, so nothing was "
              "written; extend the existing services instead.", file=sys.stderr)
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
    if not confirm_write([_show(project / "resources" / "ai_gateway.yml")], shown):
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
    print(f"""
Next steps, once per catalog (dev and prod):
  1. Make sure the schema <catalog>.{schema} exists. This bundle does not create it: development mode would
     rename a bundle-made schema per developer.
  2. Create the Unity Catalog secret{'s' if len(chosen) > 1 else ''} {secrets} in that schema: Catalog Explorer >
     <catalog> > {schema} > Create > Secret. Never put a key in a file, a command line or a chat.
  3. Give the deploy service principal USE CATALOG, USE SCHEMA and CREATE_TABLE on the schema (the chat
     service writes its payload table there).
  4. Callers need USE CATALOG and USE SCHEMA; {a['readers_group']} gets EXECUTE on the services.

Call it with the OpenAI client: base_url = <workspace-url>/ai-gateway/mlflow/v1,
model = "<catalog>.{schema}.{a['chat_service']}".""")
    if dev_target:
        print(f"""In {dev_target} each developer, and CI, gets their own services:
model = "<catalog>.{schema}.dev_<you>_{a['chat_service']}", where <you> is your short user name, as in "[dev <you>]".
Check them with databricks bundle summary -t {dev_target}.""")
    print("To change an answer later, edit resources/ai_gateway.yml and deploy.")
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
        a[f"{p}_secret"] = ask_valid(f"Unity Catalog secret that holds the {PROVIDER_LABEL[p]} API key "
                                     "(the name, not the key)", f"{p}_api_key", check_name)
    a["ai_schema"] = ask_valid("Existing schema for the services, secrets and payload table", "ai", check_name)
    a["chat_service"] = ask_valid("Chat service name", f"{name}_chat", check_name)
    a["chat_limit"] = ask_valid("Chat requests per user per minute", "60", check_limit)
    a["embedding"] = "no" if "openai" not in chosen else ask("Add an embedding service (OpenAI)?", "yes",
                                                              ["yes", "no"])
    if a["embedding"] == "yes":
        a["embedding_model"] = choose("OpenAI embedding model", MODEL_SUGGESTIONS["embedding"],
                                      MODEL_SUGGESTIONS["embedding"][0], check_model)
        a["embedding_service"] = ask_valid("Embedding service name", f"{name}_embedding", check_name)
        a["embedding_limit"] = ask_valid("Embedding requests per user per minute", "600", check_limit)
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
        print(f"'{name}' is not a valid name: use lowercase letters, digits and underscores, starting with a "
              "letter (for example orders_analyst).", file=sys.stderr)
        return 2
    if proj.bundle_file(project) is None:
        print(f"No databricks.yml in {project}: add genie works on a bundle. Pass --project <bundle folder>.",
              file=sys.stderr)
        return 2
    bundle = _read_bundle(project)
    spaces = (((bundle or {}).get("resources") or {}).get("genie_spaces")) or {}
    if (project / "resources" / f"{name}.genie.yml").exists() or name in spaces:
        print(f"A Genie agent named {name} already exists in this bundle (resources/). Pick another name.",
              file=sys.stderr)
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
    files += [sync] if force or not sync.exists() else []
    shown = [("title", title), ("description", description), ("tables", ", ".join(tables)),
             ("warehouse", warehouse), ("prod group", group)]
    if not confirm_write([_show(path) for path in files], shown):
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
    print(f"""
Next steps:
  1. The tables must exist in each target before its deploy (run the project's job there first):
     {", ".join(tables)}
  2. databricks bundle deploy -t dev, then open "[dev <you>] {title}" in Genie and tune it (instructions,
     example SQL, joins).
  3. python tools/genie_sync.py {name} --space-id <space id from the URL>, then review the diff and commit.
     It writes the tuned definition back with ${{var.catalog}} and the schema reference, so prod gets prod tables.
  4. Merge: CI deploys dev and prod. {group} gets CAN_RUN in prod; readers also need SELECT on the
     tables and CAN USE on the warehouse.""")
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
    print(f"\n==> {shown}", flush=True)
    try:
        proc = run(cmd, cwd=str(cwd))
    except FileNotFoundError:
        failures.append(missing or f"{cmd[0]} was not found; run `{shown}` in {cwd} once it is installed.")
        return False
    if proc.returncode != 0:
        failures.append(f"`{shown}` failed; run it again in {cwd}")
        return False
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
    print("git: main with the first commit" + (f", and {', '.join(branches)}" if branches else ""))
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
        print("\nuv sync failed. Trying again with --link-mode=copy, which copies the packages from uv's cache "
              "instead of hardlinking them.", flush=True)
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
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    given = None
    if config_file is not None:
        try:
            given = json.loads(Path(config_file).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"Error: cannot read the answers in {config_file}: {exc}", file=sys.stderr)
            return 2
    tmp = Path(tempfile.mkdtemp(prefix="dab-init "))
    try:
        try:
            out = render_template("project", given, tmp / "out", interactive=given is None, profile=profile, run=run)
        except StepError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        made = next((d for d in sorted(out.iterdir()) if (d / ".dab-init.json").is_file()), None)
        if made is None:
            print("Error: the template produced no project (no .dab-init.json).", file=sys.stderr)
            return 1
        data = json.loads((made / ".dab-init.json").read_text(encoding="utf-8"))
        answers = data["answers"]
        name = answers["project_name"]
        for package in dict.fromkeys((name, answers.get("package_name", name))):
            if _unimportable(package):
                print(f"Error: '{package}' cannot name the project's Python package: it is a Python keyword or a "
                      f"standard-library module, so `import {package}` would not find this project. Nothing was "
                      "created; pick another project name.", file=sys.stderr)
                return 1
        dest = output_dir / name
        if dest.exists():
            print(f"Error: {dest} already exists. dab-init never overwrites; pick another project name or "
                  "OUTPUT_DIR.", file=sys.stderr)
            return 1
        root = proj.git_root(_existing(output_dir), run=run)
        if root is not None:                       # the repository's root gets the workflows, as add workflows does
            shutil.rmtree(made / ".github", ignore_errors=True)
            (made / "docs" / "CICD_SETUP.md").unlink(missing_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(made), str(dest))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"Created {dest}")
    added = _other_schemas(answers.get("volumes", "none"), answers.get("schemas", "").split(","))
    if added:
        print(f"The setup job also creates the schema {', '.join(added)}, which only your volumes name. Not what you meant? "
              f"Change SCHEMAS and VOLUMES in src/{SETUP_JOB}.py.")
    failures: list[str] = []
    if root is not None:
        answers.update(working_directory=Path(os.path.relpath(dest, root.resolve())).as_posix(),
                       workflow_suffix=f"-{name}")
        print(f"{output_dir} is inside the git repository {root}: no new repository; the workflows go to its root.")
        try:
            _print_report(_write_workflows(dest, root, answers, force=False))
        except StepError as exc:
            failures.append(f"workflows: {exc} Run: dab-init add workflows --project \"{dest}\"")
    data["answers"] = answers
    data["dab_init_version"] = __version__
    (dest / ".dab-init.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    doc = dest / "docs" / "CICD_SETUP.md"
    if doc.is_file():
        steps = checklist(answers, git_done=True, deps_done=True).replace("Next steps:\n", "Next steps\n\n", 1)
        with doc.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## {steps}\n")

    git_done = root is not None
    if git and root is None:
        branches = [answers.get("dev_branch", "develop")] + (["staging"] if answers.get("include_staging") == "yes"
                                                              else [])
        git_done = _git_init(dest, name, branches, run, failures)
    deps_done = sync and _dependencies_and_tests(dest, answers.get("package_manager", "uv"), run, failures)
    if deps_done and git_done and root is None and (dest / "uv.lock").is_file():
        print("\nuv.lock was created after the first commit: commit it too (git add uv.lock).")
    if validate:
        _run_step([databricks(), "bundle", "validate", "-t", "dev"] + (["--profile", profile] if profile else []),
                  dest, run, failures)
    print("\n" + checklist(answers, git_done=git_done, deps_done=deps_done))
    if failures:
        print("\nNot everything finished (the project is kept):")
        for failure in failures:
            print(f"- {failure}")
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
                       ("common", "src/<package>/common/ and its tests"),
                       ("catalog", "the job that creates the catalog, schemas and grants: src/setup_catalog.py"),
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
        print(f"dab-init {__version__}")
        return 0
    if not args.command:
        print(COMMANDS)
        return 0
    if args.command == "add" and not args.asset:
        print(COMMANDS)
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
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except GaveUp as exc:
        print(f"Error: {exc} Nothing was written.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
