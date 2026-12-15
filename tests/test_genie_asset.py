"""genie asset: a Genie space the bundle creates, its definition inline, and tools/genie_sync.py."""

import re

import yaml

from dab_init import yamlish
from dab_init.steps import TEMPLATES
from helpers import load_yaml, merge, minimal_bundle_ai, schema_errors

REF = "${resources.schemas.orders_feed.name}"
TABLE = "${var.catalog}." + REF + ".orders"
BASE = {"genie_name": "orders_analyst", "title": "Orders analyst", "description": "Ask about orders.",
        "schema_ref": REF, "tables_flow": '[{"identifier": "' + TABLE + '"}]'}
MARKER = (f"      # genie_sync: tables use ${{var.catalog}}.{REF}; everything below is rewritten by "
          "tools/genie_sync.py")


def _file(out):
    return out / "resources" / "orders_analyst.genie.yml"


def test_genie_space_is_created_by_the_bundle(render):
    space = load_yaml(_file(render("genie", BASE)))["resources"]["genie_spaces"]["orders_analyst"]
    assert space["title"] == "Orders analyst" and space["description"] == "Ask about orders."
    assert space["warehouse_id"] == "${var.warehouse_id}"
    assert space["parent_path"] == "${workspace.root_path}"
    assert space["lifecycle"]["prevent_destroy"] == "${var.protect_data}"
    assert "file_path" not in space
    definition = space["serialized_space"]
    assert definition["version"] == 2
    assert definition["data_sources"]["tables"] == [{"identifier": TABLE}]
    (instruction,) = definition["instructions"]["text_instructions"]
    assert re.fullmatch(r"[0-9a-f]{32}", instruction["id"])


def test_prod_readers_can_run(render):
    for given, expected in (("BI users", "BI users"), ('data \\"eng\\" team', 'data "eng" team')):
        cfg = load_yaml(_file(render("genie", {**BASE, "readers_group": given})))
        assert cfg["targets"]["prod"]["resources"]["genie_spaces"]["orders_analyst"]["permissions"] == [
            {"group_name": expected, "level": "CAN_RUN"}]
        assert set(cfg["targets"]) == {"prod"}


def test_only_catalog_warehouse_and_protect_data_variables(render):
    text = _file(render("genie", BASE)).read_text(encoding="utf-8")
    assert set(re.findall(r"\$\{var\.(\w+)\}", text)) <= {"catalog", "warehouse_id", "protect_data"}


def test_definition_is_last_after_the_marker(render):
    lines = _file(render("genie", BASE)).read_text(encoding="utf-8").splitlines()
    at = lines.index(MARKER)
    assert lines[at + 1] == "      serialized_space:"
    assert all(line.startswith(" " * 8) or not line.strip() for line in lines[at + 2:])


def test_title_with_yaml_characters_stays_a_string(render):
    space = load_yaml(_file(render("genie", {**BASE, "title": 'Orders: \\"daily\\" #1'})))
    assert space["resources"]["genie_spaces"]["orders_analyst"]["title"] == 'Orders: "daily" #1'


def test_genie_validates_against_the_bundle_schema(render, bundle_schema):
    path = _file(render("genie", BASE))
    errors = schema_errors(bundle_schema, merge(minimal_bundle_ai(), load_yaml(path)))
    assert not errors, "\n".join(errors[:10])
    text = path.read_text(encoding="utf-8")
    assert yamlish.load(text) == yaml.safe_load(text)


def test_genie_sync_tool_ships(render):
    out = render("genie", BASE)
    shipped = TEMPLATES / "genie" / "template" / "tools" / "genie_sync.py"
    assert (out / "tools" / "genie_sync.py").read_bytes() == shipped.read_bytes()
