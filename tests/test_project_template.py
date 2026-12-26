"""project template: a whole bundle project with the common, job and workflows assets synced into it."""

import itertools
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from conftest import ROOT
from dab_init import project
from helpers import load_yaml, merge, schema_errors

HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}
CHOICES = {
    "include_job": ["yes", "no"],
    "include_pipeline": ["no", "yes"],
    "serverless": ["yes", "no"],
    "package_manager": ["uv", "pip"],
    "pr_checks": ["no", "yes"],
}
COMBOS = [dict(zip(CHOICES, values)) for values in itertools.product(*CHOICES.values())]
SCHEMA_REF = "${resources.schemas.orders_feed.name}"
# An address like team@company.com; action pins such as setup-cli@v1.23.0 are not addresses.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}\b")
ALLOWED_HOSTS = (r"dev\.example\.com", r"prod\.example\.com", r"docs\.databricks\.com", r"github\.com",
                 r"docs\.astral\.sh", r"token\.actions\.githubusercontent\.com",
                 r"accounts\.(azuredatabricks\.net|cloud\.databricks\.com|gcp\.databricks\.com)")
OTHER_HOST = re.compile(r"https://(?!(" + "|".join(ALLOWED_HOSTS) + r")\b)")


def _ids(combo):
    return "-".join(f"{key.split('_')[-1]}={value}" for key, value in combo.items())


def _merged_bundle(project):
    cfg = load_yaml(project / "databricks.yml")
    for path in sorted((project / "resources").glob("*.yml")):
        cfg = merge(cfg, load_yaml(path))
    return cfg


@pytest.mark.parametrize("combo", COMBOS, ids=_ids)
def test_project_files_follow_the_answers(render, combo):
    p = render("project", {"project_name": "orders_feed", **HOSTS, **combo}) / "orders_feed"
    assert (p / "src/orders_feed/common/settings.py").is_file()
    assert (p / "src/orders_feed/__init__.py").is_file()
    assert (p / "tests/common/test_settings.py").is_file()
    assert (p / ".github/workflows/deploy-dev.yml").is_file()
    assert (p / "docs/CICD_SETUP.md").is_file()
    assert (p / "resources/orders_feed_job.job.yml").is_file() == (combo["include_job"] == "yes")
    assert (p / "src/orders_feed_job.py").is_file() == (combo["include_job"] == "yes")
    assert (p / "resources/orders_feed_etl.pipeline.yml").is_file() == (combo["include_pipeline"] == "yes")
    assert (p / "src/orders_feed_etl").is_dir() == (combo["include_pipeline"] == "yes")
    assert (p / ".github/workflows/pr-checks.yml").is_file() == (combo["pr_checks"] == "yes")
    assert (p / "requirements-dev.txt").is_file() == (combo["package_manager"] == "pip")
    answers = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))
    assert answers["template"] == "project"
    assert answers["answers"] == {**answers["answers"], "project_name": "orders_feed", **combo}


@pytest.mark.parametrize("combo", COMBOS, ids=_ids)
def test_project_bundle_validates_and_follows_the_house_rules(render, bundle_schema, combo):
    p = render("project", {"project_name": "orders_feed", **HOSTS, **combo}) / "orders_feed"
    cfg = _merged_bundle(p)
    assert not schema_errors(bundle_schema, cfg)
    prod = cfg["targets"]["prod"]
    assert prod["mode"] == "production"
    # Each deployer's own home folder (the deploy service principal's in CI); jobs run as the deployer.
    home = "/Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}"
    assert prod["workspace"]["root_path"] == home == cfg["targets"]["dev"]["workspace"]["root_path"]
    assert "run_as" not in prod and "run_as" not in cfg
    # The deploy service principal is whoever deploys: GitHub Actions signs in with DATABRICKS_CLIENT_ID.
    assert {"service_principal_name": "${workspace.current_user.userName}", "level": "CAN_MANAGE"} in prod["permissions"]
    assert "<prod-deploy-sp-application-id>" not in (p / "databricks.yml").read_text(encoding="utf-8")
    assert {"group_name": "data-engineers", "level": "CAN_VIEW"} in prod["permissions"]
    assert cfg["targets"]["dev"]["mode"] == "development" and cfg["bundle"]["engine"] == "direct"
    assert cfg["targets"]["dev"]["workspace"]["host"] == "https://dev.example.com"
    assert prod["workspace"]["host"] == "https://prod.example.com"
    if combo["include_pipeline"] == "yes":      # otherwise the setup_catalog job creates the schemas
        assert cfg["resources"]["schemas"]["orders_feed"]["lifecycle"]["prevent_destroy"] == "${var.protect_data}"
    agents = (p / "AGENTS.md").read_text(encoding="utf-8")
    assert "databricks-core" not in agents and "aitools install" not in agents


def _settings_config(project):
    """_DEV_CONFIG, _PROD_CONFIG and _WORKSPACE_MAP from the project's common/settings.py, as the project imports it."""
    code = ("import json; from orders_feed.common import settings as s; "
            "print(json.dumps([s._DEV_CONFIG, s._PROD_CONFIG, s._WORKSPACE_MAP]))")
    r = subprocess.run([sys.executable, "-c", code], cwd=project, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(project / "src")})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize("shared", [False, True], ids=["two workspaces", "one workspace"])
def test_settings_holds_each_environments_values_from_databricks_yml(render, shared):
    hosts = {**HOSTS, "prod_host": HOSTS["dev_host"] + "/"} if shared else HOSTS
    p = render("project", {"project_name": "orders_feed", **hosts, "dev_catalog": "rag_dev",
                           "prod_catalog": "rag"}) / "orders_feed"
    dev, prod, workspaces = _settings_config(p)
    keys = {"client_id_key": "client-id", "client_secret_key": "client-secret"}
    assert dev == {**keys, "CATALOG_NAME": "rag_dev", "ENV": "dev", "SCOPE": "orders_feed-dev"}
    assert prod == {**keys, "CATALOG_NAME": "rag", "ENV": "prod", "SCOPE": "orders_feed-prod"}
    text = (p / "src" / "orders_feed" / "common" / "settings.py").read_text(encoding="utf-8")
    prod_host = "dev.example.com" if shared else "prod.example.com"
    noqa = "  # noqa: F601" if shared else ""       # the same key twice: lint would fail the PR checks
    assert ('    "dev.example.com": ("orders_feed Dev",  _DEV_CONFIG),\n'
            f'    "{prod_host}":  ("orders_feed Prod", _PROD_CONFIG),{noqa}\n') in text    # the user's two lines
    for gone in ("SCHEMA_NAME", "_folder_config", "_display_name", "_HOME", "def table"):
        assert gone not in text, gone
    if shared:      # one workspace, listed twice: Python keeps the second line
        assert workspaces == {"dev.example.com": ["orders_feed Prod", prod]}
    else:
        assert workspaces == {"dev.example.com": ["orders_feed Dev", dev], "prod.example.com": ["orders_feed Prod", prod]}
    targets = load_yaml(p / "databricks.yml")["targets"]
    assert (dev["CATALOG_NAME"], dev["SCOPE"]) == (targets["dev"]["variables"]["catalog"],
                                                   targets["dev"]["variables"]["secret_scope"])
    assert (prod["CATALOG_NAME"], prod["SCOPE"]) == (targets["prod"]["variables"]["catalog"],
                                                     targets["prod"]["variables"]["secret_scope"])
    notebook = (p / "src" / "orders_feed_job.py").read_text(encoding="utf-8")
    assert "settings = Settings(spark)" in notebook and "widgets" not in notebook


@pytest.mark.parametrize("serverless", ["yes", "no"])
def test_job_passes_nothing_and_pipeline_uses_the_deployed_schema_name(render, serverless):
    # Development mode renames bundle-managed schemas (dev_<user>_orders_feed): the pipeline names the resource.
    p = render("project", {"project_name": "orders_feed", **HOSTS, "include_pipeline": "yes",
                           "serverless": serverless}) / "orders_feed"
    cfg = _merged_bundle(p)
    job = cfg["resources"]["jobs"]["orders_feed_job"]
    assert "parameters" not in job
    pipeline = cfg["resources"]["pipelines"]["orders_feed_etl"]
    assert pipeline["schema"] == SCHEMA_REF and pipeline["catalog"] == "${var.catalog}"
    assert pipeline.get("serverless", False) == (serverless == "yes")
    assert ("clusters" in pipeline) == (serverless == "no")


def test_no_email_or_other_host_in_the_project(render):
    p = render("project", {"project_name": "orders_feed", **HOSTS, "include_pipeline": "yes",
                           "pr_checks": "yes"}) / "orders_feed"
    for f in (x for x in p.rglob("*") if x.is_file()):
        text = f.read_text(encoding="utf-8", errors="replace")
        assert not EMAIL.search(text), (f, EMAIL.search(text).group(0))
        assert not OTHER_HOST.search(text), (f, text[OTHER_HOST.search(text).start():][:60])


@pytest.mark.parametrize("combo", [COMBOS[0], COMBOS[-1]], ids=_ids)
def test_project_variables_are_only_the_per_target_values(render, combo):
    # Only values that differ per target are variables; the rest is written where it is used.
    p = render("project", {"project_name": "orders_feed", **HOSTS, **combo}) / "orders_feed"
    declared = set(load_yaml(p / "databricks.yml")["variables"])
    pipeline = combo["include_pipeline"] == "yes"
    assert declared == {"catalog", "secret_scope"} | ({"protect_data"} if pipeline else set())
    used = set()
    for f in (x for x in p.rglob("*") if x.is_file() and x.suffix in (".yml", ".py", ".md", ".json", ".toml")):
        used |= set(re.findall(r"\$\{var\.(\w+)", f.read_text(encoding="utf-8")))
    assert used <= declared, used - declared
    cfg = _merged_bundle(p)
    if pipeline:
        assert cfg["resources"]["schemas"]["orders_feed"]["name"] == "orders_feed"
    for job in (cfg["resources"].get("jobs") or {}).values():
        assert "email_notifications" not in job


def test_dev_and_prod_are_the_only_targets_and_ci_deploys_dev(render):
    # No shared dev copy: whoever deploys -t dev (a person, or the dev deploy service principal in CI) gets
    # their own development-mode copy: [dev <who>] names, dev_<who>_ schemas, schedules paused.
    p = render("project", {"project_name": "orders_feed", **HOSTS, "include_pipeline": "yes",
                           "pr_checks": "yes"}) / "orders_feed"
    text = (p / "databricks.yml").read_text(encoding="utf-8")
    targets = load_yaml(p / "databricks.yml")["targets"]
    assert "dev_shared" not in text and "team_folder" not in text and "run_as" not in text
    assert list(targets) == ["dev", "prod"]
    assert list(targets["dev"]) == ["mode", "default", "workspace", "presets", "variables"]
    assert list(targets["prod"]) == ["mode", "workspace", "variables", "permissions"]
    assert targets["dev"]["mode"] == "development" and targets["dev"]["default"] is True
    assert targets["dev"]["presets"] == {"trigger_pause_status": "PAUSED"}
    assert targets["dev"]["variables"]["secret_scope"] == "orders_feed-dev"
    assert targets["dev"]["variables"]["protect_data"] is False
    assert set(targets["prod"]["variables"]) == {"catalog", "secret_scope"}
    assert targets["prod"]["permissions"] == [
        {"group_name": "data-engineers", "level": "CAN_VIEW"},
        {"service_principal_name": "${workspace.current_user.userName}", "level": "CAN_MANAGE"}]
    wf = p / ".github" / "workflows"
    ci = (wf / "deploy-dev.yml").read_text(encoding="utf-8") + (wf / "pr-checks.yml").read_text(encoding="utf-8")
    for cmd in ("validate", "deploy", "plan"):
        assert f"databricks bundle {cmd} -t dev" in ci, cmd
    assert "dev_shared" not in ci
    # Staging is optional and off by default: no workflow, no target, no _STAGING_CONFIG, nothing in the doc.
    assert not (wf / "deploy-staging.yml").exists() and "staging" not in ci
    assert "_STAGING_CONFIG" not in (p / "src/orders_feed/common/settings.py").read_text(encoding="utf-8")
    assert "staging" not in (p / "docs/CICD_SETUP.md").read_text(encoding="utf-8")
    assert "ci_dev_target" not in (p / ".dab-init.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("auth", ["secret", "oidc"])
def test_project_follows_the_github_sign_in(render, auth):
    p = render("project", {"project_name": "orders_feed", **HOSTS, "ci_auth": auth}) / "orders_feed"
    dev = (p / ".github" / "workflows" / "deploy-dev.yml").read_text(encoding="utf-8")
    assert ("oauth-m2m" in dev) == (auth == "secret") and ("github-oidc" in dev) == (auth == "oidc")
    assert json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]["ci_auth"] == auth
    agents = (p / "AGENTS.md").read_text(encoding="utf-8")
    readme = (p / "README.md").read_text(encoding="utf-8")
    assert ("OIDC" in agents) == (auth == "oidc") and ("federation" in readme) == (auth == "oidc")


def test_project_template_holds_the_current_assets():
    r = subprocess.run([sys.executable, "scripts/sync_templates.py", "--check"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_full_project_installs_and_its_tests_pass(render):
    if not shutil.which("uv"):
        pytest.skip("uv not installed")
    p = render("project", {"project_name": "orders_feed", **HOSTS, "include_pipeline": "yes"}) / "orders_feed"
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    # uv's hardlinks fail on some Windows machines (os error 396). dab-init new retries with --link-mode=copy,
    # and this test is about the project, not uv's linking.
    env["UV_LINK_MODE"] = "copy"

    def run(*args):
        proc = subprocess.run(["uv", *args], cwd=p, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=900)
        assert proc.returncode == 0, (args, proc.stdout[-3000:], proc.stderr[-3000:])
        return proc.stdout

    run("sync")
    assert " passed" in run("run", "pytest", "-q", "tests/common")
    run("run", "ruff", "check", ".")          # the PR checks run this


STAGING = {"include_staging": "yes", "staging_host": "https://staging.example.com", "staging_catalog": "rag_staging"}


@pytest.mark.parametrize("shared", [False, True], ids=["three workspaces", "one workspace"])
def test_staging_branch_deploys_the_staging_workspace_like_prod(render, bundle_schema, shared):
    one = "https://one.example.com"
    hosts = {"dev_host": one, "prod_host": one, "staging_host": one + "/"} if shared else {**HOSTS, **STAGING}
    p = render("project", {"project_name": "orders_feed", "node_type_id": "i3.xlarge", **STAGING, **hosts,
                           "pr_checks": "yes"}) / "orders_feed"
    assert not schema_errors(bundle_schema, _merged_bundle(p))
    targets = load_yaml(p / "databricks.yml")["targets"]
    assert list(targets) == ["dev", "staging", "prod"]
    staging, prod = targets["staging"], targets["prod"]
    assert list(staging) == list(prod) and staging["mode"] == "production"
    assert staging["workspace"] == {**prod["workspace"], "host": hosts["staging_host"]}
    assert staging["variables"] == {"catalog": "rag_staging", "secret_scope": "orders_feed-staging"}
    assert staging["permissions"] == prod["permissions"]
    assert project.house_rule_findings(project.bundle_with_resources(p)) == []

    wf = p / ".github" / "workflows"
    deploy = (wf / "deploy-staging.yml").read_text(encoding="utf-8")
    assert 'branches: ["staging"]' in deploy and "environment: staging" in deploy
    for cmd in ("validate -t staging", "plan -t staging -o json > plan.json", "deploy -t staging --plan plan.json"):
        assert f"databricks bundle {cmd}" in deploy, cmd
    assert "-t prod" not in deploy and "-t dev" not in deploy
    assert '"staging"' in (wf / "pr-checks.yml").read_text(encoding="utf-8")       # PRs into staging are checked
    assert "staging" in (wf / "deploy-prod.yml").read_text(encoding="utf-8")      # the branch flow names it

    text = (p / "src/orders_feed/common/settings.py").read_text(encoding="utf-8")
    assert ('_STAGING_CONFIG: Dict[str, str] = {\n    "client_id_key":    "client-id",\n'
            '    "client_secret_key":"client-secret",\n    "CATALOG_NAME":     "rag_staging",\n'
            '    "ENV":              "staging",\n    "SCOPE":            "orders_feed-staging"\n}\n\n_PROD_CONFIG') in text
    assert 'mapping = {"dev": _DEV_CONFIG, "staging": _STAGING_CONFIG, "prod": _PROD_CONFIG}' in text
    assert "env_override must be 'dev', 'staging' or 'prod'" in text
    code = ("import json; from orders_feed.common import settings as s; "
            "print(json.dumps([s._STAGING_CONFIG, s._WORKSPACE_MAP]))")
    r = subprocess.run([sys.executable, "-c", code], cwd=p, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(p / "src")})
    assert r.returncode == 0, r.stderr
    staging_cfg, workspaces = json.loads(r.stdout)
    assert staging_cfg["CATALOG_NAME"] == "rag_staging" and staging_cfg["ENV"] == "staging"
    if shared:      # one host three times: Python keeps the last line (prod); lint is told that is intended
        assert text.count("  # noqa: F601") == 2 and list(workspaces) == ["one.example.com"]
        assert workspaces["one.example.com"][0] == "orders_feed Prod"
    else:
        assert workspaces["staging.example.com"] == ["orders_feed Staging", staging_cfg] and "noqa" not in text
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/common"], cwd=p,
                       env={**os.environ, "PYTHONPATH": str(p / "src")}, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr

    doc = (p / "docs" / "CICD_SETUP.md").read_text(encoding="utf-8")
    for needle in ("deploy-staging.yml", "repos/OWNER/REPO/environments/staging", "ON METASTORE TO `<staging-deploy-sp-application-id>`",
                   "orders_feed-staging", "--env staging", "sp-orders_feed-deploy-staging"):
        assert needle in doc, needle
    assert json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]["include_staging"] == "yes"
    for guide in ("AGENTS.md", "README.md"):
        assert "staging" in (p / guide).read_text(encoding="utf-8"), guide
