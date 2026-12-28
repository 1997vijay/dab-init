"""volume asset: a Unity Catalog volume as a bundle resource, optional in `new` and `add catalog`."""

import json

import pytest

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


def test_with_the_setup_job_the_volume_is_created_there(render):
    # Not as a bundle resource: a deploy fails on a volume that already exists.
    p = _project(render, include_volume="yes", volume_name="inbox", schemas="bronze, silver")
    assert not list((p / "resources").glob("*.volume.yml"))
    script = (p / "src/setup_catalog.py").read_text(encoding="utf-8")
    assert '"bronze": ["inbox"],' in script[script.index("\nVOLUMES"):script.index("_DEV_GRANTS")]
    readme = (p / "README.md").read_text(encoding="utf-8")
    assert "/Volumes/{settings.CATALOG_NAME}/bronze/inbox" in readme and "resources.volumes" not in readme
    assert "VOLUMES" in (p / "AGENTS.md").read_text(encoding="utf-8")
    answers = json.loads((p / ".dab-init.json").read_text(encoding="utf-8"))["answers"]
    assert (answers["include_volume"], answers["volume_name"]) == ("yes", "inbox")


def test_without_the_setup_job_the_volume_is_a_bundle_resource(render, bundle_schema):
    p = _project(render, include_volume="yes", setup_catalog="no")
    assert _volume(p)["resources"]["volumes"]["landing"]["schema_name"] == OWN_SCHEMA
    cfg = load_yaml(p / "databricks.yml")
    for f in sorted((p / "resources").glob("*.yml")):
        cfg = merge(cfg, load_yaml(f))
    assert not schema_errors(bundle_schema, cfg)
    assert list(cfg["targets"]) == ["dev", "prod"] and cfg["targets"]["dev"]["mode"] == "development"
    assert "resources.volumes.landing.volume_path" in (p / "README.md").read_text(encoding="utf-8")
