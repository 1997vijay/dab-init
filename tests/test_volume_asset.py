"""volume asset: a Unity Catalog volume as a bundle resource, optional in `new` and `add catalog`."""

import ast
import json
import re

import pytest

from conftest import TEMPLATES
from helpers import load_yaml, merge, minimal_bundle, schema_errors

HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}
FILE = "resources/landing.volume.yml"
OWN_SCHEMA = "${resources.schemas.orders_feed.name}"


def _volume(folder, name="landing"):
    return load_yaml(folder / "resources" / f"{name}.volume.yml")


def _project(render, **answers):
    return render("project", {"project_name": "orders_feed", **HOSTS, **answers}) / "orders_feed"


def test_the_volume_is_a_managed_protected_resource(render, bundle_schema):
    config = _volume(render("volume", {"volume_name": "landing", "volume_schema": "raw", "dev_target": "dev"}))
    assert not schema_errors(bundle_schema, merge(minimal_bundle(), config))
    volume = config["resources"]["volumes"]["landing"]
    assert volume["name"] == "landing" and volume["volume_type"] == "MANAGED"
    assert (volume["catalog_name"], volume["schema_name"]) == ("${var.catalog}", "raw")
    assert volume["lifecycle"] == {"prevent_destroy": True}          # deleting a managed volume deletes its files


def test_in_development_mode_each_deployer_gets_their_own(render):
    # Development mode renames schemas but not volumes, and creating one that exists fails the second deployer.
    config = _volume(render("volume", {"volume_name": "landing", "volume_schema": "raw", "dev_target": "develop"}))
    assert config["targets"] == {"develop": {"resources": {"volumes": {"landing": {
        "name": "dev_${workspace.current_user.short_name}_landing", "catalog_name": "${var.catalog}",
        "schema_name": "raw", "lifecycle": {"prevent_destroy": False}}}}}}


def test_without_development_mode_every_target_has_the_plain_name(render):
    assert "targets" not in _volume(render("volume", {"volume_name": "landing", "volume_schema": "raw", "dev_target": ""}))


def test_in_a_schema_that_development_mode_renames_the_name_stays_plain(render):
    config = _volume(render("volume", {"volume_name": "landing", "volume_schema": OWN_SCHEMA, "dev_target": "dev"}))
    assert config["resources"]["volumes"]["landing"]["schema_name"] == OWN_SCHEMA
    dev = config["targets"]["dev"]["resources"]["volumes"]["landing"]
    assert (dev["name"], dev["schema_name"]) == ("landing", OWN_SCHEMA)


# -- in a new project ------------------------------------------------------------------------------------------

def test_a_new_project_has_no_volume_unless_asked(render):
    p = _project(render)
    assert not list((p / "resources").glob("*.volume.yml"))
    for name in ("README.md", "AGENTS.md"):
        assert ".volume.yml" not in (p / name).read_text(encoding="utf-8"), name


def _lists(project):
    """SCHEMAS and VOLUMES of the project's setup script."""
    tree = ast.parse((project / "src/setup_catalog.py").read_text(encoding="utf-8"))
    values = {n.target.id: n.value for n in tree.body if isinstance(n, ast.AnnAssign)}
    return ast.literal_eval(values["SCHEMAS"]), ast.literal_eval(values["VOLUMES"])


def test_with_the_setup_job_volumes_go_into_the_schemas_you_name(render):
    # Not as bundle resources: a deploy fails on a volume that already exists.
    p = _project(render, schemas="bronze, silver,gold", volumes="bronze.inbox, silver.exports,bronze.archive")
    assert not list((p / "resources").glob("*.volume.yml"))
    assert _lists(p) == (["bronze", "silver", "gold"], {"bronze": ["inbox", "archive"], "silver": ["exports"]})
    assert "VOLUMES" in (p / "AGENTS.md").read_text(encoding="utf-8")
    answers = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]
    assert answers["volumes"] == "bronze.inbox, silver.exports,bronze.archive"


def test_a_schema_that_only_a_volume_names_is_created_too(render):
    # The setup job refuses a volume in a schema it does not create. The readers keep the last schema of the list.
    p = _project(render, schemas="raw,gold", volumes="docs.files,RAW.landing,raw.landing", readers_group="readers")
    assert _lists(p) == (["raw", "gold", "docs"], {"raw": ["landing"], "docs": ["files"]})
    assert '"gold": {"readers":' in (p / "src/setup_catalog.py").read_text(encoding="utf-8")


def test_an_answers_file_of_an_older_version_keeps_its_volume(render):
    p = _project(render, include_volume="yes", volume_name="inbox", schemas="bronze,silver")
    assert _lists(p) == (["bronze", "silver"], {"bronze": ["inbox"]})


def test_new_asks_one_question_about_volumes():
    asked = json.loads((TEMPLATES / "project/databricks_template_schema.json").read_text(encoding="utf-8"))["properties"]
    skipped = {name: q["skip_prompt_if"]["properties"] for name, q in asked.items() if "volume" in name and q["skip_prompt_if"]}
    # With the setup job: which volumes, in which schemas. Without it: one in the project's own schema.
    assert skipped == {"volumes": {"setup_catalog": {"const": "no"}}, "include_volume": {"setup_catalog": {"const": "yes"}},
                       "volume_name": {"include_volume": {"const": "no"}}}
    assert "first schema" not in json.dumps(asked) and "schema.volume" in asked["volumes"]["description"]


@pytest.mark.parametrize("value, ok", [("none", True), ("raw.landing", True), ("raw.landing, gold.exports", True),
                                       ("landing", False), ("raw.", False), ("raw.landing,checkpoint", False),
                                       ("raw.a.b", False), ("raw landing", False), ("", False), ("none,raw.a", False)])
def test_the_question_accepts_only_schema_and_volume(value, ok):
    from dab_init.cli import check_volumes
    for template in ("project", "catalog"):
        asked = json.loads((TEMPLATES / template / "databricks_template_schema.json").read_text(encoding="utf-8"))
        assert bool(re.search(asked["properties"]["volumes"]["pattern"], value)) == ok, template
    assert (check_volumes(value, ["raw", "gold"]) is None) == ok


def test_without_the_setup_job_the_volume_is_a_bundle_resource(render, bundle_schema):
    p = _project(render, include_volume="yes", setup_catalog="no")
    assert _volume(p)["resources"]["volumes"]["landing"]["schema_name"] == OWN_SCHEMA
    cfg = load_yaml(p / "databricks.yml")
    for f in sorted((p / "resources").glob("*.yml")):
        cfg = merge(cfg, load_yaml(f))
    assert not schema_errors(bundle_schema, cfg)
    assert list(cfg["targets"]) == ["dev", "prod"] and cfg["targets"]["dev"]["mode"] == "development"
    assert "resources.volumes.landing.volume_path" in (p / "AGENTS.md").read_text(encoding="utf-8")
