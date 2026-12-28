"""add workflows / add common / add job on existing projects."""

import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest
from helpers import load_yaml

from dab_init import cli, ui
from dab_init.checklist import checklist

# A project shaped like CLI 1.25 default-python's (that template calls workspace APIs while rendering, so the
# tests build its shape by hand): personal prod folder, people-only permissions, no run_as, no secret_scope.
DP_FILES = {
    "databricks.yml": """\
# This is a Databricks asset bundle definition for legacy_app.
bundle:
  name: legacy_app
  uuid: 3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f

include:
  - resources/*.yml
  - resources/*/*.yml

artifacts:
  python_artifact:
    type: whl
    build: uv build --wheel

variables:
  catalog:
    description: The catalog to use
  schema:
    description: The schema to use

targets:
  dev:
    mode: development
    default: true
    workspace:
      host: https://dev.example.com
    variables:
      catalog: workspace
      schema: ${workspace.current_user.short_name}
  prod:
    mode: production
    workspace:
      host: https://prod.example.com
      root_path: /Workspace/Users/jdoe/.bundle/${bundle.name}/${bundle.target}
    variables:
      catalog: workspace
      schema: prod
    permissions:
      - user_name: jdoe
        level: CAN_MANAGE
""",
    "pyproject.toml": """\
[project]
name = "legacy_app"
version = "0.0.1"
requires-python = ">=3.10,<3.13"
dependencies = []

[dependency-groups]
dev = ["pytest", "databricks-connect>=15.4,<15.5"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
""",
    "src/legacy_app/__init__.py": "",
    "src/legacy_app/main.py": "def main():\n    pass\n",
    "resources/sample_job.job.yml": """\
resources:
  jobs:
    sample_job:
      name: sample_job
      tasks:
        - task_key: python_wheel_task
          python_wheel_task:
            package_name: legacy_app
            entry_point: main
          environment_key: default
      environments:
        - environment_key: default
          spec:
            environment_version: "2"
            dependencies:
              - ../dist/*.whl
""",
}
HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}


def _make(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _git_init(folder):
    if not shutil.which("git"):
        pytest.skip("git not installed")
    subprocess.run(["git", "init", "-q", str(folder)], check=True)


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def dp_project(cli_env, spaced_tmp):
    return _make(spaced_tmp / "legacy app", DP_FILES)


@pytest.fixture
def repo_with_subfolder(cli_env, spaced_tmp):
    repo = spaced_tmp / "data repo"
    repo.mkdir()
    _git_init(repo)
    return repo, _make(repo / "pipelines" / "legacy_app", DP_FILES)


class _Answers:
    """Answers keyed by a word of the prompt; anything not listed gets the default. Records every question."""

    def __init__(self):
        self.given, self.asked = {}, []

    def __setitem__(self, key, value):
        self.given[key] = value


@pytest.fixture
def answers(monkeypatch):
    given = _Answers()

    def fake_ask(prompt, default, choices=None):
        given.asked.append((prompt, default, choices))
        for key, value in given.given.items():
            if key.lower() in prompt.lower():
                return value.pop(0) if isinstance(value, list) else value      # a list answers in turn
        return default

    monkeypatch.setattr(cli, "ask", fake_ask)
    yield given
    long = [prompt for prompt, _, _ in given.asked if len(prompt.split(" (")[0]) >= ui.LABEL_WIDTH]
    assert not long                                                  # the answers would not form a column


def run(*args):
    return cli.main(["add", *[str(a) for a in args]])


def test_add_workflows_at_the_repo_root(dp_project, answers, capsys):
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert (dp_project / ".github/workflows/deploy-dev.yml").is_file()
    assert (dp_project / ".github/workflows/deploy-prod.yml").is_file()
    assert not (dp_project / ".github/workflows/pr-checks.yml").exists()
    doc = (dp_project / "docs/CICD_SETUP.md").read_text(encoding="utf-8")
    assert "https://dev.example.com" in doc and "https://prod.example.com" in doc and "workspace" in doc
    assert "root_path: /Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}" in out
    assert "team_folder" not in out and "<prod-run-as-sp-application-id>" not in out
    assert "run_as_sp" not in out and "deploy_sp" not in out and "data_engineers_group" not in out
    assert "Next steps" in out


def test_add_workflows_for_a_bundle_in_a_subfolder(repo_with_subfolder, answers):
    repo, bundle = repo_with_subfolder
    assert run("workflows", "--project", bundle) == 0
    wf = repo / ".github" / "workflows"
    assert sorted(p.name for p in wf.iterdir()) == ["deploy-dev-legacy_app.yml", "deploy-prod-legacy_app.yml"]
    text = (wf / "deploy-dev-legacy_app.yml").read_text(encoding="utf-8")
    assert 'working-directory: "pipelines/legacy_app"' in text
    assert '"pipelines/legacy_app/**"' in text
    assert (bundle / "docs" / "CICD_SETUP.md").is_file() and not (repo / "docs").exists()
    assert not (bundle / ".github").exists()


def test_second_bundle_in_a_repo_gets_its_own_workflow_files(repo_with_subfolder, answers):
    repo, first = repo_with_subfolder
    second = _make(repo / "pipelines" / "orders", {**DP_FILES, "databricks.yml": DP_FILES["databricks.yml"].replace(
        "name: legacy_app", "name: orders")})
    assert run("workflows", "--project", first) == 0
    assert run("workflows", "--project", second) == 0
    assert sorted(p.name for p in (repo / ".github" / "workflows").iterdir()) == [
        "deploy-dev-legacy_app.yml", "deploy-dev-orders.yml", "deploy-prod-legacy_app.yml", "deploy-prod-orders.yml"]


def test_existing_workflow_files_are_skipped_then_forced(dp_project, answers, capsys):
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0
    dev = dp_project / ".github/workflows/deploy-dev.yml"
    own = _make(dp_project, {".github/workflows/lint.yml": "mine\n"}) / ".github/workflows/lint.yml"
    dev.write_text("edited by the team\n", encoding="utf-8")
    capsys.readouterr()
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "Skipped" in out and "deploy-dev.yml" in out and "--force" in out
    assert dev.read_text(encoding="utf-8") == "edited by the team\n"
    assert run("workflows", "--project", dp_project, "--force") == 0
    out = capsys.readouterr().out
    assert out.index("deploy-dev.yml (replaced: --force)") < out.index("Wrote")
    assert "vars.DATABRICKS_CLIENT_ID" in dev.read_text(encoding="utf-8")
    assert own.read_text(encoding="utf-8") == "mine\n"


def test_add_common_force_moves_an_older_project_to_targets(render, answers, capsys):
    # A project from dab-init 0.1.5 or older: its schema resource creates ${var.schema}, default orders_feed.
    made = render("project", {"project_name": "orders_feed", **HOSTS, "include_job": "no",
                              "setup_catalog": "no"}) / "orders_feed"
    schema = made / "resources" / "orders_feed.schema.yml"
    schema.write_text(schema.read_text(encoding="utf-8").replace("name: orders_feed", "name: ${var.schema}"),
                      encoding="utf-8")
    bundle = made / "databricks.yml"
    bundle.write_text(bundle.read_text(encoding="utf-8").replace(
        "variables:\n", "variables:\n  schema:\n    default: orders_feed\n", 1), encoding="utf-8")
    assert run("common", "--project", made, "--force") == 0
    assert _settings(made)["dev"]["CATALOG_NAME"] == "dev"


def test_add_workflows_deploys_dev(dp_project, answers, capsys):
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    dev = (dp_project / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
    assert "databricks bundle deploy -t dev " in dev
    assert "dev_shared" not in dev + out and "dev deploys target" not in out


def test_add_workflows_asks_how_github_signs_in(dp_project, answers, capsys):
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    asked = next((d, c) for p, d, c in answers.asked if "sign-in" in p.lower())
    assert asked == ("secret", ["secret", "oidc"])
    dev = (dp_project / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
    assert "oauth-m2m" in dev and "DATABRICKS_CLIENT_SECRET" in out and "federation" not in out
    answers["sign-in"] = "oidc"
    assert run("workflows", "--project", dp_project, "--force") == 0
    out = capsys.readouterr().out
    assert "github-oidc" in (dp_project / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
    assert "federation" in out and "CLIENT_SECRET" not in out


def test_add_workflows_without_dev_and_prod_targets_stops(dp_project, answers, capsys):
    yml = dp_project / "databricks.yml"
    yml.write_text(yml.read_text(encoding="utf-8").replace("  dev:\n", "  development:\n")
                   .replace("  prod:\n", "  production:\n"), encoding="utf-8")
    assert run("workflows", "--project", dp_project) == 1
    out = "".join(capsys.readouterr())
    assert "'dev'" in out and "'prod'" in out and "mode: production" in out
    assert not (dp_project / ".github").exists()


def test_add_workflows_detects_pip(dp_project, answers):
    (dp_project / "pyproject.toml").write_text('[project]\nname = "legacy_app"\nversion = "1"\n', encoding="utf-8")
    (dp_project / "requirements-dev.txt").write_text("pytest\n", encoding="utf-8")
    answers["pull requests"] = "yes"
    assert run("workflows", "--project", dp_project) == 0
    assert not any("Package manager" in q[0] for q in answers.asked)
    pr = (dp_project / ".github/workflows/pr-checks.yml").read_text(encoding="utf-8")
    assert "pip install" in pr and "uv sync" not in pr


def test_add_workflows_asks_the_package_manager_when_it_cannot_tell(dp_project, answers):
    (dp_project / "pyproject.toml").write_text('[project]\nname = "legacy_app"\nversion = "1"\n', encoding="utf-8")
    answers["Package manager"] = "pip"
    answers["pull requests"] = "yes"
    assert run("workflows", "--project", dp_project) == 0
    assert "pip install" in (dp_project / ".github/workflows/pr-checks.yml").read_text(encoding="utf-8")


def test_add_workflows_outside_git_writes_in_the_project_and_says_so(dp_project, answers, capsys):
    assert run("workflows", "--project", dp_project) == 0
    assert (dp_project / ".github/workflows/deploy-dev.yml").is_file()
    assert "repository root" in capsys.readouterr().out


def _settings(project):
    return json.loads((project / "src/config/settings.json").read_text(encoding="utf-8"))


def test_add_common_goes_directly_into_src(dp_project, answers, capsys):
    before = _sha(dp_project / "databricks.yml")
    assert run("common", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert (dp_project / "src/common/settings.py").is_file()
    assert (dp_project / "tests/common/test_settings.py").is_file()
    assert "variables:" not in out                                     # nothing for databricks.yml
    configs = _settings(dp_project)
    assert configs["dev"] == {"client_id_key": "client-id", "client_secret_key": "client-secret",
                              "CATALOG_NAME": "workspace", "ENV": "dev", "SCOPE": "legacy_app-dev"}
    assert configs["prod"]["SCOPE"] == "legacy_app-prod"
    assert "config/settings.json" in out and "legacy_app-dev" in out
    assert _sha(dp_project / "databricks.yml") == before
    assert [q[0] for q in answers.asked] == ["Write these files?"]     # nothing to ask: every project has the same place


def test_add_job_writes_the_job_and_adds_common_first(dp_project, answers, capsys):
    assert run("job", "orders_daily", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert (dp_project / "resources/orders_daily.job.yml").is_file()
    assert (dp_project / "src/orders_daily.py").is_file()
    assert (dp_project / "src/common/settings.py").is_file()
    assert "common/" in out and "config/settings.json" in out and "variables:" not in out
    assert "from common import DBRXLogger, Settings" in (dp_project / "src/orders_daily.py").read_text(encoding="utf-8")
    job = (dp_project / "resources/orders_daily.job.yml").read_text(encoding="utf-8")
    assert "default: ${bundle.target}" in job and "environment_key: default" not in job      # notebook on serverless


def test_add_workflows_no_writes_nothing(dp_project, answers, capsys):
    _git_init(dp_project)
    before = _files(dp_project)
    answers["write these files"] = "no"
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert ".github/workflows/deploy-dev.yml" in out and "Nothing was written." in out
    assert _files(dp_project) == before


def test_add_common_no_writes_nothing(dp_project, answers, capsys):
    before = _files(dp_project)
    answers["write these files"] = "no"
    assert run("common", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "src/common/settings.py" in out and "Nothing was written." in out
    assert _files(dp_project) == before


def test_add_job_no_writes_nothing_not_even_common(dp_project, answers, capsys):
    before = _files(dp_project)
    answers["write these files"] = "no"
    assert run("job", "orders_daily", "--project", dp_project) == 0
    out = capsys.readouterr().out
    prompts = [q[0] for q in answers.asked]
    assert prompts[-1].startswith("Write these files") and prompts.count(prompts[-1]) == 1    # one confirm
    assert any("Task type" in p for p in prompts[:-1])                                       # questions first
    listed = out.split("About to write:", 1)[1]
    assert "resources/orders_daily.job.yml" in listed and "src/common/settings.py" in listed
    assert "Nothing was written." in out
    assert _files(dp_project) == before


def test_add_job_follows_the_projects_compute_and_schedule(dp_project, answers):
    answers["Task type"] = "python"
    answers["Schedule"] = "daily"
    answers["Hour"] = "5"
    assert run("job", "orders_daily", "--project", dp_project) == 0
    job = (dp_project / "resources/orders_daily.job.yml").read_text(encoding="utf-8")
    assert "spark_python_task" in job and 'quartz_cron_expression: "0 0 5 * * ?"' in job
    assert "environment_key: default" in job                       # the sample job is serverless


def test_add_job_refuses_a_name_in_use(dp_project, answers, capsys):
    before = _files(dp_project)
    assert run("job", "sample_job", "--project", dp_project) == 1
    assert "sample_job" in "".join(capsys.readouterr())
    assert _files(dp_project) == before


def test_add_job_rejects_an_invalid_name(dp_project, answers, capsys):
    before = _files(dp_project)
    assert run("job", "Orders-Daily", "--project", dp_project) == 2
    assert "Orders-Daily" in "".join(capsys.readouterr())
    assert _files(dp_project) == before


def test_add_never_changes_databricks_yml(dp_project, answers):
    _git_init(dp_project)
    yml = dp_project / "databricks.yml"
    yml.write_bytes(b"\xef\xbb\xbf" + yml.read_bytes())          # saved by PowerShell, with a byte order mark
    before = _sha(yml)
    for args in (("workflows",), ("common",), ("job", "orders_daily")):
        assert run(*args, "--project", dp_project) == 0
        assert _sha(yml) == before, args


def test_add_outside_a_bundle_is_a_usage_error(spaced_tmp, cli_env, answers, capsys):
    empty = spaced_tmp / "not a bundle"
    empty.mkdir()
    assert run("workflows", "--project", empty) == 2
    assert run("job", "orders_daily", "--project", empty) == 2
    assert run("common", "--project", empty) == 2
    out = "".join(capsys.readouterr())
    assert "databricks.yml" in out and "pyproject.toml" in out
    assert list(empty.iterdir()) == []


STAGING = {"include_staging": "yes", "staging_host": "https://staging.example.com", "staging_catalog": "stg"}


@pytest.mark.parametrize("staging", [{}, {**STAGING, "volumes": "raw.landing,gold.exports"}], ids=["no staging", "staging, volume"])
def test_add_output_equals_new_for_the_same_answers(render, spaced_tmp, answers, staging):
    new_answers = {"project_name": "orders_feed", **HOSTS, "dev_branch": "main_dev", "pr_checks": "yes", **staging}
    made = render("project", new_answers) / "orders_feed"
    bare = spaced_tmp / "bare bundle"
    for rel in ("databricks.yml", "pyproject.toml", "src/orders_feed/__init__.py"):
        (bare / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(made / rel, bare / rel)
    answers["Dev branch"] = "main_dev"
    answers["pull requests"] = "yes"
    answers["Volumes to create"] = staging.get("volumes", "none")
    for args in (("common",), ("catalog",), ("job", "orders_feed_job"), ("workflows",)):
        assert run(*args, "--project", bare) == 0, args
    added = [f for f in _files(bare) if f not in ("databricks.yml", "pyproject.toml",
                                                   "resources/orders_feed.schema.yml", "src/orders_feed/__init__.py")]
    assert len(added) >= 12
    for rel in added:
        assert (bare / rel).read_bytes() == (made / rel).read_bytes(), rel


def test_checklist_lists_the_one_time_steps():
    text = checklist({"project_name": "orders_feed", "dev_branch": "develop", "dev_host": "https://dev.example.com",
                      "prod_host": "https://prod.example.com", "dev_catalog": "dev", "prod_catalog": "prod",
                      "package_manager": "uv", "include_job": "yes", "include_pipeline": "no"},
                     git_done=False, deps_done=False)
    for needle in ("git init -b main", "uv sync", "git push -u origin main develop", "DATABRICKS_CLIENT_ID",
                   "DATABRICKS_CLIENT_SECRET", "reviewers", "orders_feed-dev",
                   "dev and prod", "databricks bundle validate -t prod", "check_bundle"):
        assert needle in text, needle
    assert "federation" not in text
    assert "application-id" not in text and "team folder" not in text      # nothing to fill in or create
    no_runs = checklist({"project_name": "p", "package_manager": "uv", "include_job": "no", "include_pipeline": "no"},
                        git_done=True, deps_done=True)
    assert "application-id" not in no_runs                      # nothing to fill in without a job or pipeline
    oidc = checklist({"project_name": "p", "package_manager": "uv", "ci_auth": "oidc"}, git_done=True, deps_done=True)
    assert "federation policy" in oidc and "CLIENT_SECRET" not in oidc
    done = checklist({"project_name": "p", "package_manager": "uv"}, git_done=True, deps_done=True)
    assert "git init" not in done and "uv sync" not in done


def test_add_needs_no_databricks_sign_in(dp_project, answers, monkeypatch, spaced_tmp, capsys):
    # Someone with only named profiles (no DEFAULT, no env): the asset templates use no workspace helper, and
    # add has no --profile option, so rendering them must not need credentials.
    empty = spaced_tmp / "no profiles"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(empty))
    for var in ("DATABRICKS_HOST", "DATABRICKS_TOKEN"):
        monkeypatch.delenv(var)
    assert run("job", "orders_daily", "--project", dp_project) == 0, capsys.readouterr().err
    assert (dp_project / "resources/orders_daily.job.yml").is_file()
    assert (dp_project / "src/common/settings.py").is_file()


# -- add ai-gateway ----------------------------------------------------------------------------------------------

DAB_ANSWERS = {"project_name": "orders_feed", "dev_host": "https://dev.example.com",
               "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}


@pytest.fixture
def dab_project(render):
    # With one schema resource per project, not the catalog setup job.
    return render("project", {**DAB_ANSWERS, "setup_catalog": "no"}) / "orders_feed"


def _pasted_variables(out):
    """Names of the variables the output asks to paste."""
    import re
    section = out.split("variables:", 1)[1] if "variables:" in out else ""
    return set(re.findall(r"^  ([a-z_]+):$", section, re.M))


AI_GATEWAY_ORDER = ["providers", "anthropic chat model", "openai chat model", "primary", "anthropic api key",
                    "openai api key", "schema", "chat service name", "chat requests", "add an embedding service? (openai)",
                    "embedding model", "embedding service name", "embedding requests", "group", "write these files"]


def _ai_gateway(project):
    import yaml
    return yaml.safe_load((project / "resources/ai_gateway.yml").read_text(encoding="utf-8"))["resources"]


def test_add_ai_gateway_gives_each_developer_their_own_services(dp_project, answers, capsys):
    import yaml
    bundle = dp_project / "databricks.yml"
    bundle.write_text(bundle.read_text(encoding="utf-8").replace("  dev:\n    mode: development",
                                                                 "  sandbox:\n    mode: development"),
                      encoding="utf-8")
    assert run("ai-gateway", "--project", dp_project) == 0
    out = capsys.readouterr().out
    doc = yaml.safe_load((dp_project / "resources/ai_gateway.yml").read_text(encoding="utf-8"))
    assert doc["targets"] == {"sandbox": {"variables": {
        "ai_service_prefix": "dev_${workspace.current_user.short_name}_"}}}
    assert '"<catalog>.ai.legacy_app_chat"' in out
    assert '"<catalog>.ai.dev_<you>_legacy_app_chat"' in out and "may rename" not in out


def test_add_ai_gateway_asks_everything_in_order(dp_project, answers):
    answers["providers"] = "both"
    answers["add an embedding service"] = "yes"
    assert run("ai-gateway", "--project", dp_project) == 0
    prompts = [q[0].lower() for q in answers.asked]
    assert len(prompts) == len(AI_GATEWAY_ORDER), prompts
    for word, prompt in zip(AI_GATEWAY_ORDER, prompts):
        assert word in prompt, (word, prompt)


def test_add_ai_gateway_writes_the_answers(dp_project, answers, capsys):
    before = _sha(dp_project / "databricks.yml")
    answers["anthropic chat model"] = "2"                     # a number picks from the list
    answers["openai chat model"] = "my-gpt"                   # a typed name is used as it is
    answers["schema"] = "genai"
    answers["group"] = 'data "eng" team'
    assert run("ai-gateway", "--project", dp_project) == 0
    out = capsys.readouterr().out
    res = _ai_gateway(dp_project)
    providers = res["model_provider_services"]
    assert providers["legacy_app_anthropic"]["config"]["targets"][0]["model"] == cli.MODEL_SUGGESTIONS["anthropic"][1]
    assert providers["legacy_app_openai"]["config"]["targets"][0]["model"] == "my-gpt"
    assert providers["legacy_app_openai"]["parent"] == "schemas/${var.catalog}.genai"
    chat = res["model_services"]["chat"]
    assert chat["model_service_id"] == "${var.ai_service_prefix}legacy_app_chat"     # empty outside dev
    assert chat["grants"][0]["principal"] == 'data "eng" team'
    assert set(res["model_services"]) == {"chat", "embedding"}
    assert out.index("About to write:") < out.index("Wrote 1 file")
    for text in ("openai_api_key", "anthropic_api_key", "<catalog>.genai", "Catalog Explorer", "ai-gateway/mlflow/v1",
                 "legacy_app_chat", "CREATE_TABLE", "bundle summary", "engine: direct"):
        assert text in out, text
    assert _pasted_variables(out) <= {"catalog", "protect_data"}
    assert _sha(dp_project / "databricks.yml") == before


def test_add_ai_gateway_asks_for_secret_names_never_keys(dp_project, answers):
    assert run("ai-gateway", "--project", dp_project) == 0
    secret_prompts = [q[0] for q in answers.asked if "api key" in q[0].lower()]
    assert len(secret_prompts) == 2
    assert all("the name, not the key" in p for p in secret_prompts), secret_prompts


def test_add_ai_gateway_stops_after_three_bad_names_and_writes_nothing(dp_project, answers, capsys):
    before = _files(dp_project)
    answers["chat service name"] = "orders chat"                # a space: never a valid name
    assert run("ai-gateway", "--project", dp_project) == 2
    err = capsys.readouterr().err
    assert "No valid answer for: Chat service name." in err and "Nothing was written." in err
    assert sum("chat service name" in q[0].lower() for q in answers.asked) == 3
    assert not any("write these files" in q[0].lower() for q in answers.asked)
    assert _files(dp_project) == before


def test_add_ai_gateway_no_writes_nothing(dp_project, answers, capsys):
    before = _sha(dp_project / "databricks.yml")
    answers["write these files"] = "no"
    assert run("ai-gateway", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "Nothing was written." in out and "Wrote" not in out and "Next steps" not in out
    assert not (dp_project / "resources/ai_gateway.yml").exists()
    assert _sha(dp_project / "databricks.yml") == before


def test_add_ai_gateway_anthropic_only_does_not_ask_about_embedding(dp_project, answers):
    answers["providers"] = "anthropic"
    assert run("ai-gateway", "--project", dp_project) == 0
    prompts = [q[0].lower() for q in answers.asked]
    assert not any(word in p for p in prompts for word in ("embedding", "openai", "primary")), prompts
    assert set(_ai_gateway(dp_project)["model_services"]) == {"chat"}


def test_add_ai_gateway_refuses_existing_services(dp_project, answers, capsys):
    _make(dp_project, {"resources/llm.yml": "resources:\n  model_services:\n    chat:\n      model_service_id: x\n"})
    assert run("ai-gateway", "--project", dp_project) == 1
    assert "chat" in capsys.readouterr().err
    assert answers.asked == []                                 # refused before any question
    assert not (dp_project / "resources/ai_gateway.yml").exists()


def test_add_ai_gateway_on_a_dab_init_project(dab_project, answers, capsys):
    assert run("ai-gateway", "--project", dab_project) == 0
    out = capsys.readouterr().out
    assert "engine: direct" not in out
    assert not _pasted_variables(out) and "orders_feed_chat" in out


def test_ai_gateway_and_genie_on_a_project_with_the_catalog_setup(render, answers, capsys):
    # The setup job creates the schemas, so there is no schema resource and no protect_data variable.
    p = render("project", {"project_name": "orders_feed", **HOSTS}) / "orders_feed"
    assert run("ai-gateway", "--project", p) == 0
    assert _pasted_variables(capsys.readouterr().out) == {"protect_data"}
    answers["tables"] = "gold.orders"
    assert run("genie", "orders_analyst", "--project", p) == 0
    tables = _genie(p)["resources"]["genie_spaces"]["orders_analyst"]["serialized_space"]["data_sources"]["tables"]
    assert tables == [{"identifier": "${var.catalog}.gold.orders"}]


# -- add genie ---------------------------------------------------------------------------------------------------

def test_genie_tables_parsing():
    assert cli._genie_tables(" Orders, sales.daily ,", "${var.schema}") == [
        "${var.catalog}.${var.schema}.Orders", "${var.catalog}.sales.daily"]
    assert cli._genie_tables("main.gold.kpis", None) == ["main.gold.kpis"]
    assert cli._genie_tables("bad-name", "${var.schema}") is None
    assert cli._genie_tables("orders", None) is None
    assert cli._genie_tables(" , ", "${var.schema}") is None


def _genie(project):
    import yaml
    return yaml.safe_load((project / "resources/orders_analyst.genie.yml").read_text(encoding="utf-8"))


def test_add_genie_writes_the_space_and_the_tool(dp_project, answers, capsys):
    before = _sha(dp_project / "databricks.yml")
    answers["tables"] = "orders"
    answers["warehouse"] = "Team Warehouse"
    answers["group"] = "BI users"
    assert run("genie", "orders_analyst", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert (dp_project / "tools/genie_sync.py").is_file()
    cfg = _genie(dp_project)
    space = cfg["resources"]["genie_spaces"]["orders_analyst"]
    assert space["title"] == "Orders analyst"
    assert space["serialized_space"]["data_sources"]["tables"] == [{"identifier": "${var.catalog}.${var.schema}.orders"}]
    assert cfg["targets"]["prod"]["resources"]["genie_spaces"]["orders_analyst"]["permissions"] == [
        {"group_name": "BI users", "level": "CAN_RUN"}]
    assert out.index("About to write:") < out.index("Wrote 2 files")
    for text in ("lookup", "warehouse: Team Warehouse", "genie_sync.py", "[dev", "SELECT", "engine: direct",
                 "BI users"):
        assert text in out, text
    pasted = _pasted_variables(out)
    assert "warehouse_id" in pasted and pasted <= {"catalog", "warehouse_id", "protect_data"}
    assert _sha(dp_project / "databricks.yml") == before


def test_add_genie_asks_the_prod_group_before_confirming(dp_project, answers):
    answers["tables"] = "orders"
    assert run("genie", "orders_analyst", "--project", dp_project) == 0
    prompts = [q[0] for q in answers.asked]
    group = next(i for i, p in enumerate(prompts) if "Group that can run it in prod" in p)
    assert answers.asked[group][1] == "analysts"
    assert prompts[-1].startswith("Write these files") and group < len(prompts) - 1


def test_add_genie_no_writes_nothing(dp_project, answers, capsys):
    before = _files(dp_project)
    answers["tables"] = "orders"
    answers["write these files"] = "no"
    assert run("genie", "orders_analyst", "--project", dp_project) == 0
    assert "Nothing was written." in capsys.readouterr().out
    assert _files(dp_project) == before


def test_add_genie_on_a_dab_init_project_uses_the_schema_resource(dab_project, answers):
    answers["tables"] = "orders"
    assert run("genie", "orders_analyst", "--project", dab_project) == 0
    tables = _genie(dab_project)["resources"]["genie_spaces"]["orders_analyst"]["serialized_space"]["data_sources"]
    assert tables["tables"] == [{"identifier": "${var.catalog}.${resources.schemas.orders_feed.name}.orders"}]


def test_add_genie_refuses_an_existing_name(dp_project, answers, capsys):
    answers["tables"] = "orders"
    assert run("genie", "Bad-Name", "--project", dp_project) == 2
    _make(dp_project, {"resources/old.yml": "resources:\n  genie_spaces:\n    orders_analyst:\n      title: x\n"})
    assert run("genie", "orders_analyst", "--project", dp_project) == 1
    assert "orders_analyst" in capsys.readouterr().err
    assert not (dp_project / "resources/orders_analyst.genie.yml").exists()


def test_add_genie_asks_again_for_bad_tables(dp_project, answers):
    answers["tables"] = ["bad-name", "orders"]
    assert run("genie", "orders_analyst", "--project", dp_project) == 0
    assert sum("tables" in q[0].lower() for q in answers.asked) == 2


STAGING_TARGET = """  staging:
    mode: production
    workspace:
      host: https://staging.example.com
    variables:
      catalog: stg
      secret_scope: legacy_app-staging
"""


def test_add_workflows_and_common_pick_up_a_staging_target(dp_project, answers, capsys):
    yml = dp_project / "databricks.yml"
    yml.write_text(yml.read_text(encoding="utf-8").replace("  prod:\n", STAGING_TARGET + "  prod:\n"), encoding="utf-8")
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0                # yes by default: the bundle has staging
    out = capsys.readouterr().out
    assert "databricks bundle deploy -t staging --plan plan.json" in (
        dp_project / ".github/workflows/deploy-staging.yml").read_text(encoding="utf-8")
    assert "https://staging.example.com" in (dp_project / "docs/CICD_SETUP.md").read_text(encoding="utf-8")
    assert "Add this staging target" not in out
    assert run("common", "--project", dp_project) == 0
    staging = _settings(dp_project)["staging"]
    assert (staging["CATALOG_NAME"], staging["ENV"], staging["SCOPE"]) == ("stg", "staging", "legacy_app-staging")


def test_add_workflows_with_staging_prints_the_target_to_paste(dp_project, answers, capsys):
    _git_init(dp_project)
    answers["staging branch"] = "yes"
    answers["Staging workspace URL"] = "https://stg.example.com"
    answers["Staging catalog"] = "stg"
    assert run("workflows", "--project", dp_project) == 0
    out = capsys.readouterr().out
    paste = out[out.index("Add this staging target"):]
    for needle in ("  staging:\n    mode: production", "host: https://stg.example.com", "catalog: stg",
                   "secret_scope: legacy_app-staging",
                   "root_path: /Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}"):
        assert needle in paste, needle
    assert (dp_project / ".github/workflows/deploy-staging.yml").is_file()


def test_add_workflows_without_staging_writes_no_staging_workflow(dp_project, answers, capsys):
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0                # no by default: the bundle has none
    assert not (dp_project / ".github/workflows/deploy-staging.yml").exists()


def test_checklist_with_staging():
    text = checklist({"project_name": "orders_feed", "dev_branch": "develop", "dev_host": "https://dev.example.com",
                      "prod_host": "https://prod.example.com", "dev_catalog": "dev", "prod_catalog": "prod",
                      "package_manager": "uv", "include_job": "yes", "include_staging": "yes",
                      "staging_host": "https://staging.example.com", "staging_catalog": "stg"},
                     git_done=False, deps_done=True)
    for needle in ("git branch develop", "git branch staging", "git push -u origin main develop staging",
                   "dev, staging and prod", "https://staging.example.com", "orders_feed-staging", "stg",
                   "databricks bundle validate -t staging"):
        assert needle in text, needle


# -- add catalog -----------------------------------------------------------------------------------------------

def _setup(project, folder="src/config"):
    return json.loads((project / folder / "setup_catalog.json").read_text(encoding="utf-8"))


def test_add_catalog_writes_the_job_the_script_and_its_tests(dp_project, answers, capsys):
    answers["Schemas"] = "raw, gold"
    answers["Your team's group"] = "SALES_DEVELOPER"
    answers["Read-only group"] = "SALES_READER"
    assert run("catalog", "--project", dp_project) == 0
    out = capsys.readouterr().out
    config = _setup(dp_project)
    assert config["schemas"] == ["raw", "gold"] and list(config["grants"]) == ["dev", "prod"]
    assert config["grants"]["dev"]["catalog"] == {"SALES_DEVELOPER": ["ALL PRIVILEGES"]}
    assert "SALES_READER" in config["grants"]["prod"]["catalog"]
    assert (dp_project / "src/setup_catalog.py").is_file()
    assert (dp_project / "resources/setup_catalog.job.yml").is_file()
    assert (dp_project / "tests/common/test_setup_catalog.py").is_file()
    assert not (dp_project / "src/common").exists()                  # the script needs nothing else
    assert "databricks bundle run -t dev setup_catalog" in out and "CREATE CATALOG ON METASTORE" in out


def test_add_catalog_follows_the_targets_and_the_workflows(dp_project, answers, capsys):
    yml = dp_project / "databricks.yml"
    yml.write_text(yml.read_text(encoding="utf-8").replace("  prod:\n", STAGING_TARGET + "  prod:\n"), encoding="utf-8")
    _git_init(dp_project)
    assert run("workflows", "--project", dp_project) == 0
    assert "setup_catalog" not in (dp_project / ".github/workflows/deploy-prod.yml").read_text(encoding="utf-8")
    capsys.readouterr()
    assert run("catalog", "--project", dp_project) == 0
    assert list(_setup(dp_project)["grants"]) == ["dev", "staging", "prod"]
    assert "dab-init add workflows --force" in capsys.readouterr().out          # the workflows don't run it yet
    assert run("workflows", "--project", dp_project, "--force") == 0            # now the bundle has the job
    for env in ("dev", "staging", "prod"):
        text = (dp_project / f".github/workflows/deploy-{env}.yml").read_text(encoding="utf-8")
        assert f"bundle run -t {env} setup_catalog" in text, env
    capsys.readouterr()
    assert run("catalog", "--project", dp_project, "--force") == 0
    assert "add workflows --force" not in capsys.readouterr().out


def test_add_catalog_names_a_schema_the_bundle_creates_too(dp_project, answers, capsys):
    (dp_project / "resources").mkdir(exist_ok=True)
    (dp_project / "resources/gold.schema.yml").write_text(
        "resources:\n  schemas:\n    gold:\n      name: gold\n      catalog_name: ${var.catalog}\n", encoding="utf-8")
    assert run("catalog", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "schemas.gold" in out and "already exists" in out


@pytest.mark.parametrize(("question", "answer"), [("Schemas", "raw,,gold"), ("Schemas", "raw,raw"),
                                                  ("Your team's group", "bad`group")])
def test_add_catalog_refuses_names_databricks_cannot_use(dp_project, answers, capsys, question, answer):
    answers[question] = answer
    assert run("catalog", "--project", dp_project) == 2
    assert not (dp_project / "src/setup_catalog.py").exists()


def test_add_catalog_needs_a_bundle(tmp_path, capsys):
    assert run("catalog", "--project", tmp_path) == 2
    assert "databricks.yml" in capsys.readouterr().err


def test_checklist_with_the_catalog_setup():
    base = {"project_name": "orders_feed", "package_manager": "uv", "dev_catalog": "dev", "prod_catalog": "prod",
            "include_job": "yes"}
    text = checklist({**base, "setup_catalog": "yes", "developers_group": "SALES_DEVELOPER", "readers_group": "none"},
                     git_done=True, deps_done=True)
    assert "CREATE CATALOG" in text and "SALES_DEVELOPER" in text and "none" not in text
    assert "Check that the catalogs" not in text                               # the job creates them
    assert "Check that the catalogs dev and prod exist" in checklist(base, git_done=True, deps_done=True)


# -- add volume ------------------------------------------------------------------------------------------------

def _volume(project, name="landing"):
    return load_yaml(project / "resources" / f"{name}.volume.yml")


def test_add_catalog_creates_volumes_in_the_schemas_you_name(dp_project, answers, capsys):
    answers["Schemas"] = "bronze,gold"
    answers["Volumes to create"] = "bronze.inbox,gold.exports,gold.reports"
    assert run("catalog", "--project", dp_project) == 0
    assert _setup(dp_project)["volumes"] == {"bronze": ["inbox"], "gold": ["exports", "reports"]}
    assert not list((dp_project / "resources").glob("*.volume.yml"))
    assert len([q for q in answers.asked if "olume" in q[0]]) == 1             # one question, not one per detail


def test_add_catalog_asks_again_for_a_volume_in_an_unknown_schema(dp_project, answers, capsys):
    answers["Schemas"] = "bronze,gold"
    answers["Volumes to create"] = "silver.inbox"
    before = _files(dp_project)
    assert run("catalog", "--project", dp_project) == 2
    assert "No schema silver" in capsys.readouterr().out and _files(dp_project) == before


def test_add_catalog_adds_no_volume_by_default(dp_project, answers):
    assert run("catalog", "--project", dp_project) == 0
    assert not list((dp_project / "resources").glob("*.volume.yml"))


def test_add_volume_points_to_the_setup_job_when_there_is_one(dp_project, answers, capsys):
    answers["Schemas"] = "bronze,gold"
    assert run("catalog", "--project", dp_project) == 0
    before = _files(dp_project)
    capsys.readouterr()
    assert run("volume", "exports", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "src/config/setup_catalog.json" in out and '"<schema>": ["exports"]' in out and "bronze, gold" in out
    assert _files(dp_project) == before                                        # nothing written, no YAML to fail later


def test_add_volume_gives_each_deployer_their_own_in_development_mode(dp_project, answers, capsys):
    assert run("volume", "exports", "--project", dp_project) == 0
    config = _volume(dp_project, "exports")
    assert config["targets"]["dev"]["resources"]["volumes"]["exports"]["name"].startswith("dev_$")
    assert "${resources.volumes.exports.volume_path}" in capsys.readouterr().out


# The top of setup_catalog.py as dab-init 0.2 to 0.6 wrote it, with lists the user changed.
OLD_SCRIPT = '''"""Create one environment's catalog and schemas."""

from typing import Dict, List

SCHEMAS: List[str] = ["bronze", "gold"]
{volumes}
_DEV_GRANTS: Dict[str, dict] = {{
    "catalog": {{
        "MY_GROUP": ["ALL PRIVILEGES"],      # a comment
    }},
    "schemas": {{}},
}}

_PROD_GRANTS: Dict[str, dict] = {{
    "catalog": {{"MY_GROUP": ["USE CATALOG"]}},
    "schemas": {{"gold": {{"MY_GROUP": ["USE SCHEMA", "SELECT"]}}}},
}}

GRANTS: Dict[str, Dict[str, dict]] = {{
    "dev": _DEV_GRANTS,
    "prod": {prod},
}}


class CatalogSetup:
    def old_method(self):
        pass
'''
MOVED = {"dev": {"catalog": {"MY_GROUP": ["ALL PRIVILEGES"]}, "schemas": {}},
         "prod": {"catalog": {"MY_GROUP": ["USE CATALOG"]}, "schemas": {"gold": {"MY_GROUP": ["USE SCHEMA", "SELECT"]}}}}


def _old_script(project, volumes="", prod="_PROD_GRANTS"):
    script = project / "src/setup_catalog.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(OLD_SCRIPT.format(volumes=volumes, prod=prod), encoding="utf-8")
    return script


def test_add_catalog_force_moves_your_lists_into_the_json(dp_project, answers, capsys):
    script = _old_script(dp_project, 'VOLUMES: Dict[str, List[str]] = {\n    "bronze": ["inbox"],\n}')
    assert run("catalog", "--project", dp_project, "--force") == 0
    assert _setup(dp_project) == {"schemas": ["bronze", "gold"], "volumes": {"bronze": ["inbox"]}, "grants": MOVED}
    text = script.read_text(encoding="utf-8")
    assert "old_method" not in text and "MY_GROUP" not in text and "def create_volumes(self)" in text
    assert not [q for q in answers.asked if "Write these" not in q[0]]      # the script already said it all
    out = capsys.readouterr().out
    assert "Moved your lists" in out and "src/config/setup_catalog.json" in out


def test_add_catalog_names_the_docs_that_still_describe_the_old_lists(dp_project, answers, capsys):
    # Coding agents follow AGENTS.md, and would look for SCHEMAS in the script.
    _old_script(dp_project)
    (dp_project / "AGENTS.md").write_text("Add a schema to `SCHEMAS`.\n", encoding="utf-8")
    (dp_project / "README.md").write_text("Nothing about it.\n", encoding="utf-8")
    assert run("catalog", "--project", dp_project, "--force") == 0
    out = capsys.readouterr().out
    assert "AGENTS.md still" in out and "README.md" not in out


def test_add_catalog_force_asks_for_volumes_when_the_old_script_had_none(dp_project, answers):
    _old_script(dp_project)
    answers["Volumes to create"] = "gold.landing"
    assert run("catalog", "--project", dp_project, "--force") == 0
    assert _setup(dp_project) == {"schemas": ["bronze", "gold"], "volumes": {"gold": ["landing"]}, "grants": MOVED}
    assert len([q for q in answers.asked if "Write these" not in q[0]]) == 1
    assert list(_setup(dp_project)) == ["schemas", "volumes", "grants"]       # in the order of a new project


def test_add_catalog_never_replaces_your_json(dp_project, answers, capsys):
    assert run("catalog", "--project", dp_project) == 0
    path = dp_project / "src/config/setup_catalog.json"
    mine = path.read_text(encoding="utf-8").replace("data-engineers", "MY_GROUP").replace("\n", "\n\n", 1)
    path.write_text(mine, encoding="utf-8")
    script = dp_project / "src/setup_catalog.py"
    script.write_text("# older class\n", encoding="utf-8")
    answers.asked.clear()
    assert run("catalog", "--project", dp_project, "--force") == 0
    assert path.read_text(encoding="utf-8") == mine and "class CatalogSetup" in script.read_text(encoding="utf-8")
    assert not [q for q in answers.asked if "Write these" not in q[0]]
    assert "Kept your src/config/setup_catalog.json" in capsys.readouterr().out


def test_add_catalog_leaves_an_older_script_alone_without_force(dp_project, answers, capsys):
    # The new JSON next to the old script and job would be a second set of lists that nothing reads.
    _old_script(dp_project)
    before = _files(dp_project)
    assert run("catalog", "--project", dp_project) == 1
    assert "--force" in capsys.readouterr().err and _files(dp_project) == before


def test_add_catalog_stops_when_it_cannot_read_your_lists(dp_project, answers, capsys):
    # Writing defaults instead would revoke what the lists grant.
    script = _old_script(dp_project, prod="make_grants()")
    before, text = _files(dp_project), script.read_text(encoding="utf-8")
    assert run("catalog", "--project", dp_project, "--force") == 1
    assert "GRANTS" in capsys.readouterr().err
    assert _files(dp_project) == before and script.read_text(encoding="utf-8") == text


def test_add_catalog_stops_at_a_broken_json(dp_project, answers, capsys):
    assert run("catalog", "--project", dp_project) == 0
    path = dp_project / "src/config/setup_catalog.json"
    path.write_text('{"schemas": [}', encoding="utf-8")
    capsys.readouterr()
    assert run("catalog", "--project", dp_project, "--force") == 1
    assert "setup_catalog.json" in capsys.readouterr().err


def test_add_volume_with_an_older_setup_script_says_what_to_do(dp_project, answers, capsys):
    _old_script(dp_project)
    before = _files(dp_project)
    assert run("volume", "exports", "--project", dp_project) == 0
    assert "dab-init add catalog --force" in capsys.readouterr().out and _files(dp_project) == before


def test_add_catalog_says_how_to_move_a_volume_out_of_the_bundle(dp_project, answers, capsys):
    assert run("volume", "landing", "--project", dp_project) == 0
    answers["Volumes to create"] = "raw.landing"
    capsys.readouterr()
    assert run("catalog", "--project", dp_project) == 0
    out = capsys.readouterr().out
    assert "volumes.landing" in out and "databricks bundle deployment unbind landing -t dev" in out
    assert "deletes the volume and its files" in out


def test_add_volume_uses_the_bundles_own_schema(dab_project, answers):
    assert run("volume", "landing", "--project", dab_project) == 0
    assert _volume(dab_project)["resources"]["volumes"]["landing"]["schema_name"] == "${resources.schemas.orders_feed.name}"


def test_add_volume_without_development_mode_keeps_the_plain_name(dp_project, answers):
    yml = dp_project / "databricks.yml"
    yml.write_text(yml.read_text(encoding="utf-8").replace("    mode: development\n", ""), encoding="utf-8")
    assert run("volume", "landing", "--project", dp_project) == 0
    assert "targets" not in _volume(dp_project)


def test_add_volume_refuses_what_it_cannot_do(dp_project, answers, tmp_path, capsys):
    assert run("volume", "Bad-Name", "--project", dp_project) == 2
    assert run("volume", "landing", "--project", tmp_path) == 2
    assert run("volume", "landing", "--project", dp_project) == 0
    assert run("volume", "landing", "--project", dp_project) == 1              # already there
    assert "already" in capsys.readouterr().err
    answers["Schema of the volume"] = "not a schema"
    assert run("volume", "other", "--project", dp_project) == 2


# -- env: the parameter that picks the environment ---------------------------------------------------------------

def test_add_common_names_the_jobs_that_do_not_pass_env(dp_project, answers, capsys):
    (dp_project / "resources").mkdir(exist_ok=True)
    (dp_project / "resources/old.job.yml").write_text(
        "resources:\n  jobs:\n    old_load:\n      name: old_load\n    new_load:\n      name: new_load\n"
        "      parameters:\n        - name: env\n          default: ${bundle.target}\n", encoding="utf-8")
    assert run("common", "--project", dp_project) == 0
    out = capsys.readouterr().out
    note = out[out.index("does not pass env"):] if "does not pass env" in out else out
    assert "old_load" in out and "new_load" not in out and "default: ${bundle.target}" in note


def test_add_common_names_targets_without_values(dp_project, answers, capsys):
    yml = dp_project / "databricks.yml"
    yml.write_text(yml.read_text(encoding="utf-8").replace("  prod:\n", "  qa:\n    mode: production\n  prod:\n"), encoding="utf-8")
    assert run("common", "--project", dp_project) == 0
    assert "no values for the target qa" in capsys.readouterr().out


def test_add_common_force_keeps_your_values(dp_project, answers, capsys):
    assert run("common", "--project", dp_project) == 0
    values = dp_project / "src/config/settings.json"
    configs = _settings(dp_project)
    configs["dev"]["RAW_SCHEMA"] = "raw"
    values.write_text(json.dumps(configs), encoding="utf-8")
    code = dp_project / "src/common/settings.py"
    code.write_text("# old\n", encoding="utf-8")
    capsys.readouterr()
    assert run("common", "--project", dp_project, "--force") == 0
    assert _settings(dp_project)["dev"]["RAW_SCHEMA"] == "raw" and "class Settings" in code.read_text(encoding="utf-8")
    assert "Kept your src/config/settings.json" in capsys.readouterr().out


# -- projects of dab-init 0.7 and older: common/ and config/ inside src/<package>/ -------------------------------

OLD_LAYOUT = {
    "src/legacy_app/common/__init__.py": "from .settings import Settings\n",
    "src/legacy_app/common/settings.py": "# old settings\n",
    "src/legacy_app/common/logger.py": "# old logger\n",
    "src/legacy_app/common/runtime.py": "# old runtime\n",
    "src/legacy_app/common/dates.py": "from legacy_app.common.logger import DBRXLogger\n",
    "src/legacy_app/config/settings.json": json.dumps({env: {
        "client_id_key": "client-id", "client_secret_key": "client-secret", "CATALOG_NAME": env, "ENV": env, "SCOPE": env,
        "RAW_SCHEMA": "raw"} for env in ("dev", "prod")}),
    "src/legacy_app/config/setup_catalog.json": '{"schemas": ["raw"], "grants": {"dev": {}, "prod": {}}}',
    "src/legacy_app/main.py": "from .common import Settings\nfrom .commons import other\n",
    "src/ingest.py": "# Databricks notebook source\nfrom legacy_app.common import DBRXLogger, Settings\n"
                     "import legacy_app.common.runtime as rt\nfrom legacy_app.main import run\n",
    "tests/common/__init__.py": "",
    "tests/common/test_settings.py": "from legacy_app.common import Settings\n",
    "tests/test_dates.py": "from legacy_app.common.dates import DBRXLogger\n\n\ndef test_it():\n    assert DBRXLogger\n",
    "resources/setup.job.yml": "# --config ${workspace.file_path}/src/legacy_app/config/setup_catalog.json\n",
    "AGENTS.md": "`Settings(spark)` (`legacy_app.common`) reads `src/legacy_app/config/settings.json`.\n",
}


@pytest.fixture
def old_layout(dp_project):
    text = DP_FILES["pyproject.toml"] + '\n[tool.hatch.build.targets.wheel]\npackages = ["src/legacy_app"]\n'
    return _make(dp_project, {**OLD_LAYOUT, "pyproject.toml": text})


def _contents(root):
    return {name: (root / name).read_bytes() for name in _files(root)}


def test_add_common_force_moves_common_and_config_to_src(old_layout, answers, capsys):
    assert run("common", "--project", old_layout, "--force") == 0
    out = capsys.readouterr().out
    assert sorted(p.name for p in (old_layout / "src/legacy_app").iterdir()) == ["__init__.py", "main.py"]
    assert _settings(old_layout)["dev"]["RAW_SCHEMA"] == "raw"                 # your values
    assert _setup(old_layout)["schemas"] == ["raw"]
    assert "class Settings" in (old_layout / "src/common/settings.py").read_text(encoding="utf-8")

    def text(name):
        return (old_layout / name).read_text(encoding="utf-8")

    assert text("src/common/dates.py") == "from common.logger import DBRXLogger\n"                 # your own helper
    assert text("src/ingest.py").splitlines()[1:] == ["from common import DBRXLogger, Settings",
                                                      "import common.runtime as rt", "from legacy_app.main import run"]
    assert text("src/legacy_app/main.py") == "from common import Settings\nfrom .commons import other\n"
    assert "}/src/config/setup_catalog.json" in text("resources/setup.job.yml")
    assert text("AGENTS.md") == "`Settings(spark)` (`common`) reads `src/config/settings.json`.\n"
    assert 'packages = ["src/legacy_app", "src/common", "src/config"]' in text("pyproject.toml")
    listed = out[out.index("About to write:"):out.index("With:")]
    for name in ("src/common/dates.py", "src/config/settings.json", "src/ingest.py", "AGENTS.md", "pyproject.toml",
                 "src/legacy_app/common/settings.py"):
        assert name in listed, name                                             # all of it, before the question
    assert "from common import" in out


def test_the_moved_project_works(old_layout, answers):
    # The old tests/common/__init__.py would make pytest take tests/common for the package `common`.
    assert run("common", "--project", old_layout, "--force") == 0
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=old_layout,
                          env={**os.environ, "PYTHONPATH": str(old_layout / "src")}, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_moving_changes_nothing_when_you_answer_no(old_layout, answers, capsys):
    before = _contents(old_layout)
    answers["write these files"] = "no"
    assert run("common", "--project", old_layout, "--force") == 0
    assert _contents(old_layout) == before


@pytest.mark.parametrize("command", [("common",), ("job", "orders_daily"), ("catalog",), ("catalog", "--force")], ids=" ".join)
def test_an_old_layout_is_moved_before_anything_is_added(old_layout, answers, capsys, command):
    # A second common/ or config/ in src/ next to the old one: two sets of values, and code that reads either.
    before = _contents(old_layout)
    assert run(*command, "--project", old_layout) == 1
    assert "dab-init add common --force" in capsys.readouterr().err and _contents(old_layout) == before
    assert answers.asked == []


def test_moving_says_when_the_old_settings_py_held_the_values(old_layout, answers, capsys):
    # dab-init 0.3 and older had no settings.json, so replacing settings.py would lose values you added.
    assert run("common", "--project", old_layout, "--force") == 0
    assert "copy them" not in capsys.readouterr().out
    shutil.rmtree(old_layout / "src/common")
    shutil.rmtree(old_layout / "src/config")
    _make(old_layout, {"src/legacy_app/common/settings.py": "CONFIGS = {}\n"})
    answers["write these files"] = "no"
    assert run("common", "--project", old_layout, "--force") == 0
    out = capsys.readouterr().out
    assert "src/legacy_app/common/settings.py" in out and "copy them to src/config/settings.json" in out


def test_moving_stops_when_a_file_is_in_both_places(old_layout, answers, capsys):
    _make(old_layout, {"src/config/settings.json": "{}"})
    before = _contents(old_layout)
    assert run("common", "--project", old_layout, "--force") == 1
    err = capsys.readouterr().err
    assert "src/config/settings.json" in err and "src/legacy_app/config/settings.json" in err
    assert _contents(old_layout) == before


def test_moving_leaves_other_text_and_line_endings_alone(old_layout, answers):
    note = "# src/legacy_app/common/x and my_legacy_app.common, legacy_app.commonly\r\nx = 1\r\n".encode()
    (old_layout / "src/other.py").write_bytes(note)
    (old_layout / ".venv/lib").mkdir(parents=True)
    (old_layout / ".venv/lib/site.py").write_text("import legacy_app.common\n", encoding="utf-8")
    assert run("common", "--project", old_layout, "--force") == 0
    assert (old_layout / "src/other.py").read_bytes() == note.replace(b"src/legacy_app/common", b"src/common")
    assert "legacy_app.common" in (old_layout / ".venv/lib/site.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(("args", "rel"), [(("ai-gateway",), "resources/ai_gateway.yml"), (("genie", "orders"), "tools/genie_sync.py")])
def test_a_file_that_force_replaces_is_named_before_the_question(dp_project, answers, capsys, args, rel):
    answers["Tables"] = "orders"
    _make(dp_project, {rel: "# mine\n"})
    answers["Write these files?"] = "no"
    assert run(*args, "--project", dp_project, "--force") == 0
    out = capsys.readouterr().out
    assert f"{rel} (replaced: --force)" in out.replace("\\", "/") and (dp_project / rel).read_text(encoding="utf-8") == "# mine\n"
