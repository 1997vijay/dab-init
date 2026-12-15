"""workflows asset: branch-flow GitHub Actions (dev branch -> dev, main -> prod) and docs/CICD_SETUP.md."""

import pytest
import yaml

BASE = {"project_name": "orders_feed", "package_manager": "uv", "dev_host": "https://dev.example.com",
        "prod_host": "https://prod.example.com", "dev_catalog": "dev", "prod_catalog": "prod"}


def _read(path):
    return path.read_text(encoding="utf-8")


def test_default_branch_flow(render):
    out = render("workflows", BASE)
    wf = out / ".github" / "workflows"
    assert sorted(p.name for p in wf.iterdir()) == ["deploy-dev.yml", "deploy-prod.yml"]
    dev = yaml.safe_load(_read(wf / "deploy-dev.yml"))
    assert dev[True]["push"]["branches"] == ["develop"]      # PyYAML reads the key `on` as True
    assert dev["defaults"]["run"]["working-directory"] == "."
    assert "paths" not in dev[True]["push"]
    prod = yaml.safe_load(_read(wf / "deploy-prod.yml"))
    assert prod[True]["push"]["branches"] == ["main"]


def test_github_expressions_survive_rendering(render):
    text = _read(render("workflows", BASE) / ".github" / "workflows" / "deploy-dev.yml")
    assert "${{ vars.DATABRICKS_HOST }}" in text and "${{ vars.DATABRICKS_CLIENT_ID }}" in text
    assert "${{ secrets.DATABRICKS_CLIENT_SECRET }}" in text and "DATABRICKS_TOKEN" not in text


def test_ci_deploys_and_plans_dev(render):
    out = render("workflows", {**BASE, "pr_checks": "yes"})
    dev, pr = _read(out / ".github/workflows/deploy-dev.yml"), _read(out / ".github/workflows/pr-checks.yml")
    for cmd in ("validate", "deploy", "summary"):
        assert f"databricks bundle {cmd} -t dev" in dev, cmd
    assert 'databricks bundle run -t dev "$SMOKE_JOB"' in dev and "databricks bundle plan -t dev" in pr
    assert "dev_shared" not in dev + pr
    doc = _read(out / "docs" / "CICD_SETUP.md")
    assert "[dev <sp-name>]" in doc and "dev_shared" not in doc


def _workflows(out):
    return {p.name: _read(p) for p in (out / ".github" / "workflows").iterdir()}


def test_workflows_sign_in_with_a_client_secret_by_default(render):
    # Federation policies need a Databricks account admin; a client secret works without one.
    for name, text in _workflows(render("workflows", {**BASE, "pr_checks": "yes"})).items():
        for job in yaml.safe_load(text)["jobs"].values():
            assert job["env"]["DATABRICKS_AUTH_TYPE"] == "oauth-m2m", name
            assert job["env"]["DATABRICKS_CLIENT_SECRET"] == "${{ secrets.DATABRICKS_CLIENT_SECRET }}", name
            assert "id-token" not in job["permissions"], name
        assert "OIDC" not in text.upper(), name


def test_workflows_sign_in_with_oidc_when_chosen(render):
    for name, text in _workflows(render("workflows", {**BASE, "pr_checks": "yes", "ci_auth": "oidc"})).items():
        for job in yaml.safe_load(text)["jobs"].values():
            assert job["env"]["DATABRICKS_AUTH_TYPE"] == "github-oidc", name
            assert job["permissions"]["id-token"] == "write", name
        assert "SECRET" not in text, name


def test_cicd_doc_follows_the_sign_in(render):
    secret = _read(render("workflows", BASE) / "docs" / "CICD_SETUP.md")
    assert "gh secret set DATABRICKS_CLIENT_SECRET --env dev" in secret
    assert "gh secret set DATABRICKS_CLIENT_SECRET --env prod" in secret
    assert "federation-policy create" not in secret and "github-oidc" not in secret
    oidc = _read(render("workflows", {**BASE, "ci_auth": "oidc"}) / "docs" / "CICD_SETUP.md")
    assert "service-principal-federation-policy create" in oidc and "CLIENT_SECRET" not in oidc


def test_pinned_actions(render):
    out = render("workflows", {**BASE, "pr_checks": "yes"})
    text = "\n".join(_read(p) for p in (out / ".github").rglob("*.yml"))
    for pin in ("actions/checkout@v5", "databricks/setup-cli@v1.23.0", "astral-sh/setup-uv@v10.4.2"):
        assert pin in text, pin


@pytest.mark.parametrize("pm", ["uv", "pip"])
def test_pr_checks_follow_the_package_manager_and_dev_branch(render, pm):
    out = render("workflows", {**BASE, "pr_checks": "yes", "package_manager": pm, "dev_branch": "dev"})
    pr = _read(out / ".github" / "workflows" / "pr-checks.yml")
    assert yaml.safe_load(pr)[True]["pull_request"]["branches"] == ["dev", "main"]
    assert ("uv sync" in pr) == (pm == "uv") and ("pip install" in pr) == (pm == "pip")


def test_subfolder_bundle_gets_suffixed_files_and_a_paths_filter(render):
    out = render("workflows", {**BASE, "working_directory": "pipelines/orders_feed", "workflow_suffix": "-orders_feed"})
    dev = yaml.safe_load(_read(out / ".github" / "workflows" / "deploy-dev-orders_feed.yml"))
    assert dev["defaults"]["run"]["working-directory"] == "pipelines/orders_feed"
    assert dev[True]["push"]["paths"] == ["pipelines/orders_feed/**", ".github/workflows/deploy-dev-orders_feed.yml"]
    assert "orders_feed" in dev["name"] and "orders_feed" in str(dev.get("concurrency", ""))


def test_cicd_doc_names_this_projects_values(render):
    doc = _read(render("workflows", BASE) / "docs" / "CICD_SETUP.md")
    for needle in ("https://dev.example.com", "https://prod.example.com", "develop", "federation",
                   "/Workspace/Users/${workspace.current_user.userName}"):
        assert needle in doc, needle
    for gone in ("team_folder", "team folder", "run_as", "runtime", "Service Principal User"):
        assert gone not in doc, gone


def test_the_staging_workflow_is_optional(render):
    assert not (render("workflows", BASE) / ".github/workflows/deploy-staging.yml").exists()
    out = render("workflows", {**BASE, "include_staging": "yes", "staging_host": "https://staging.example.com",
                               "staging_catalog": "stg"})
    text = _read(out / ".github/workflows/deploy-staging.yml")
    assert "databricks bundle deploy -t staging --plan plan.json" in text and "environment: staging" in text
    assert "https://staging.example.com" in _read(out / "docs" / "CICD_SETUP.md")
    oidc = render("workflows", {**BASE, "include_staging": "yes", "ci_auth": "oidc"})
    assert "environment:staging" in _read(oidc / "docs" / "CICD_SETUP.md")      # the staging SP's federation policy
