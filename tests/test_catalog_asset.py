"""catalog asset: the setup_catalog job, its script with the grants per environment, and its tests."""

import json
import os
import subprocess
import sys

import pytest

from helpers import load_yaml, merge, minimal_bundle, schema_errors

HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}
READ = ["USE CATALOG", "USE SCHEMA", "SELECT", "READ VOLUME"]
SCRIPT = "src/setup_catalog.py"
JOB = "resources/setup_catalog.job.yml"
TEST = "tests/common/test_setup_catalog.py"


def _config(folder):
    """SCHEMAS and GRANTS, as Python reads them from the generated script."""
    code = "import json, setup_catalog as s; print(json.dumps([s.SCHEMAS, s.GRANTS]))"
    done = subprocess.run([sys.executable, "-c", code], cwd=folder, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(folder / "src")})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _generated_tests(folder):
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/common"], cwd=folder,
                          env={**os.environ, "PYTHONPATH": str(folder / "src")}, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_the_job_runs_the_script_with_the_targets_catalog_and_name(render, bundle_schema):
    out = render("catalog", {})
    resources = load_yaml(out / JOB)
    assert not schema_errors(bundle_schema, merge(minimal_bundle(), resources))
    job = resources["resources"]["jobs"]["setup_catalog"]
    (task,) = job["tasks"]
    assert task["spark_python_task"] == {"python_file": "../src/setup_catalog.py",
                                         "parameters": ["--catalog", "${var.catalog}", "--env", "${bundle.target}"]}
    # Default Storage can only be used from serverless compute, so this job never takes a cluster.
    assert task["environment_key"] == job["environments"][0]["environment_key"]
    assert "job_clusters" not in job and "schedule" not in job
    assert job["max_concurrent_runs"] == 1 and job["timeout_seconds"] <= 1800


def test_dev_and_prod_have_their_own_grants(render):
    schemas, grants = _config(render("catalog", {"schemas": "landing, clean,mart", "developers_group": "Data Team",
                                                "readers_group": "bi-readers"}))
    assert schemas == ["landing", "clean", "mart"]
    assert list(grants) == ["dev", "prod"]
    assert grants["dev"] == {"catalog": {"Data Team": ["ALL PRIVILEGES"]}, "schemas": {}}
    assert grants["prod"] == {"catalog": {"Data Team": READ, "bi-readers": ["USE CATALOG"]},
                              "schemas": {"mart": {"bi-readers": ["USE SCHEMA", "SELECT"]}}}     # the last schema only
    assert "MANAGE" not in json.dumps(grants)            # MANAGE can drop the catalog and grants no read access


def test_readers_and_staging_are_optional(render):
    schemas, grants = _config(render("catalog", {}))
    assert schemas == ["raw", "silver", "gold"]
    assert grants["prod"] == {"catalog": {"data-engineers": READ}, "schemas": {}}
    _, grants = _config(render("catalog", {"include_staging": "yes", "readers_group": "readers"}))
    assert list(grants) == ["dev", "staging", "prod"] and grants["staging"] == grants["prod"]


def _volumes(folder):
    code = "import json, setup_catalog as s; print(json.dumps(s.VOLUMES))"
    done = subprocess.run([sys.executable, "-c", code], cwd=folder, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(folder / "src")})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_volumes_go_into_the_schemas_you_name(render):
    assert _volumes(render("catalog", {})) == {}
    out = render("catalog", {"schemas": "bronze,gold", "volumes": "gold.exports,bronze.inbox,gold.reports"})
    assert _volumes(out) == {"bronze": ["inbox"], "gold": ["exports", "reports"]}


def test_the_script_warns_about_volumes_the_bundle_manages(render):
    # Taking a volume's YAML out of the bundle makes the next deploy delete it, prevent_destroy or not.
    text = (render("catalog", {}) / SCRIPT).read_text(encoding="utf-8")
    assert "bundle deployment unbind" in text and "deletes" in text


def test_one_group_for_both_keeps_the_teams_access(render):
    # Listed twice, Python would keep only the second line: USE CATALOG.
    _, grants = _config(render("catalog", {"developers_group": "team", "readers_group": "team"}))
    assert grants["prod"] == {"catalog": {"team": READ}, "schemas": {}}


@pytest.mark.parametrize("answers", [{}, {"include_staging": "yes", "readers_group": "readers", "schemas": "one",
                                           "volumes": "one.landing,one.checkpoint"}],
                         ids=["defaults", "staging and readers"])
def test_generated_tests_pass(render, answers):
    assert " passed" in _generated_tests(render("catalog", answers))


def test_the_script_is_a_documented_class_without_a_drop(render):
    import ast
    text = (render("catalog", {}) / SCRIPT).read_text(encoding="utf-8")
    tree = ast.parse(text)
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    assert set(classes) == {"CatalogSetup", "CatalogSetupError"}
    for node in [tree, *classes.values(), *(n for c in classes.values() for n in c.body if isinstance(n, ast.FunctionDef)),
                 *(n for n in tree.body if isinstance(n, ast.FunctionDef))]:
        name = getattr(node, "name", "module")
        assert ast.get_docstring(node) or name == "__init__", name       # a class's docstring covers its __init__
    assert "orders_feed" not in text and "from ." not in text      # it runs first, so it imports nothing of the project
    assert "DROP " not in text.replace("UNDROP VOLUME", "") and max(map(len, text.splitlines())) <= 120


# -- in a new project ------------------------------------------------------------------------------------------

def _project(render, **answers):
    return render("project", {"project_name": "orders_feed", **HOSTS, **answers}) / "orders_feed"


def test_a_new_project_sets_up_its_catalog_before_the_rest_deploys(render):
    p = _project(render, include_staging="yes", staging_host="https://staging.example.com")
    for name in (SCRIPT, JOB, TEST):
        assert (p / name).is_file(), name
    for env in ("dev", "staging", "prod"):
        text = (p / f".github/workflows/deploy-{env}.yml").read_text(encoding="utf-8")
        order = [text.index(step) for step in (f"bundle validate -t {env}",
                                               f"bundle deploy -t {env} --select jobs.setup_catalog",
                                               f"bundle run -t {env} setup_catalog")]
        # The plan is made after the setup job is deployed, so it still matches when it is applied.
        rest = text.index("--plan plan.json") if env != "dev" else text.index("bundle deploy -t dev --auto-approve")
        first_plan = text.index(f"bundle plan -t {env}") if env != "dev" else rest
        assert order == sorted(order) and order[-1] < first_plan <= rest, env
    answers = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]
    assert answers["setup_catalog"] == "yes" and answers["schemas"] == "raw,silver,gold"


def test_the_setup_job_replaces_the_schema_resource_unless_a_pipeline_needs_it(render):
    schema = "resources/orders_feed.schema.yml"
    p = _project(render)
    assert not (p / schema).exists() and "protect_data" not in (p / "databricks.yml").read_text(encoding="utf-8")
    assert "resources.schemas" not in (p / "AGENTS.md").read_text(encoding="utf-8")
    assert (_project(render, include_pipeline="yes") / schema).is_file()


def test_without_the_setup_job_the_project_is_as_before(render):
    p = _project(render, setup_catalog="no")
    assert not any((p / name).exists() for name in (SCRIPT, JOB, TEST))
    assert (p / "resources/orders_feed.schema.yml").is_file()
    for f in (x for x in p.rglob("*") if x.is_file() and x.name != ".dab-init.json"):
        assert "setup_catalog" not in f.read_text(encoding="utf-8", errors="replace"), f


def test_the_team_group_is_used_everywhere(render):
    p = _project(render, developers_group="SALES_DEVELOPER", readers_group="SALES_READER")
    prod = load_yaml(p / "databricks.yml")["targets"]["prod"]
    assert {"group_name": "SALES_DEVELOPER", "level": "CAN_VIEW"} in prod["permissions"]
    assert set(_config(p)[1]["prod"]["catalog"]) == {"SALES_DEVELOPER", "SALES_READER"}
    for name in ("databricks.yml", SCRIPT):
        assert "data-engineers" not in (p / name).read_text(encoding="utf-8"), name


def test_the_cicd_doc_grants_what_the_setup_job_needs(render):
    doc = (_project(render) / "docs/CICD_SETUP.md").read_text(encoding="utf-8")
    assert "GRANT CREATE CATALOG ON METASTORE TO `<prod-deploy-sp-application-id>`" in doc
    assert "account" in doc and "setup_catalog" in doc
    without = (_project(render, setup_catalog="no") / "docs/CICD_SETUP.md").read_text(encoding="utf-8")
    assert "CREATE CATALOG ON METASTORE" not in without and "CREATE_SCHEMA ON CATALOG" in without
