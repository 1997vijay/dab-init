"""tools/genie_sync.py: export a tuned Genie space and put the references back (no workspace)."""

import importlib.util
import json
import subprocess

import pytest
import yaml

from dab_init import yamlish
from dab_init.steps import TEMPLATES
from helpers import load_yaml, merge, minimal_bundle_ai, schema_errors

REF = "${resources.schemas.orders_feed.name}"
BASE = {"genie_name": "orders_analyst", "title": "Orders analyst", "description": "Ask about orders.",
        "schema_ref": REF, "tables_flow": '[{"identifier": "${var.catalog}.' + REF + '.orders"}]'}
SUMMARY = {"variables": {"catalog": {"default": "dev", "value": "dev"}},
           "resources": {"schemas": {"orders_feed": {"name": "dev_jdoe_orders_feed", "catalog_name": "dev"}}}}
EXPORT = {
    "version": 2,
    "data_sources": {"tables": [{"identifier": "dev.dev_jdoe_orders_feed.orders"},
                                {"identifier": "dev.sales.daily"}]},
    "instructions": {
        "text_instructions": [{"id": "00000000000000000000000000000001",
                               "content": ["Revenue is the sum of amount. The dev team owns it."]}],
        "example_question_sqls": [{"id": "00000000000000000000000000000002",
                                   "question": ["Revenue by month?"],
                                   "sql": ["-- dev notes: monthly\n",
                                           "SELECT sum(amount) FROM dev.dev_jdoe_orders_feed.orders\n",
                                           "JOIN dev.sales.daily USING (day)"]}],
    },
}


def _tool():
    spec = importlib.util.spec_from_file_location("genie_sync", TEMPLATES / "genie" / "template" / "tools" /
                                                  "genie_sync.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCli:
    def __init__(self, project, export=EXPORT, summary_rc=0, generate_rc=0, write_export=True):
        self.project, self.export, self.calls = project, export, []
        self.summary_rc, self.generate_rc, self.write_export = summary_rc, generate_rc, write_export

    def __call__(self, cmd, **kwargs):
        line = " ".join(map(str, cmd[1:]))
        self.calls.append(line)
        if line.startswith("bundle summary"):
            out = json.dumps(SUMMARY) if self.summary_rc == 0 else ""
            return subprocess.CompletedProcess(cmd, self.summary_rc, out, "Error: no deployment" * self.summary_rc)
        if line.startswith("bundle generate genie-space"):
            assert "--existing-id 01ef-space --key orders_analyst" in line
            if self.write_export and self.generate_rc == 0:
                folder = self.project / "build" / "genie"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "orders_analyst.geniespace.json").write_text(json.dumps(self.export), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, self.generate_rc, "", "Error: space not found" * self.generate_rc)
        raise AssertionError(line)


@pytest.fixture
def project(render, monkeypatch):
    out = render("genie", BASE)
    monkeypatch.chdir(out)
    return out


def _yaml(project):
    return project / "resources" / "orders_analyst.genie.yml"


def _sync(project, cli, *extra):
    return _tool().main(["orders_analyst", "--space-id", "01ef-space", *extra], run=cli)


def _definition(project):
    return load_yaml(_yaml(project))["resources"]["genie_spaces"]["orders_analyst"]["serialized_space"]


def test_sync_restores_the_references(project):
    before = _yaml(project).read_text(encoding="utf-8").splitlines()
    marker = next(i for i, line in enumerate(before) if "# genie_sync:" in line)
    assert _sync(project, FakeCli(project)) == 0
    after = _yaml(project).read_text(encoding="utf-8").splitlines()
    assert after[:marker + 1] == before[:marker + 1]
    definition = _definition(project)
    assert {"identifier": "${var.catalog}." + REF + ".orders"} in definition["data_sources"]["tables"]
    sql = "".join(definition["instructions"]["example_question_sqls"][0]["sql"])
    assert "FROM ${var.catalog}." + REF + ".orders" in sql
    assert definition["instructions"]["text_instructions"][0]["content"] == EXPORT["instructions"][
        "text_instructions"][0]["content"]


def test_sync_maps_other_schemas_in_the_dev_catalog(project):
    assert _sync(project, FakeCli(project)) == 0
    definition = _definition(project)
    assert {"identifier": "${var.catalog}.sales.daily"} in definition["data_sources"]["tables"]
    assert "JOIN ${var.catalog}.sales.daily" in "".join(definition["instructions"]["example_question_sqls"][0]["sql"])


def test_sync_replaces_only_qualified_names(project):
    assert _sync(project, FakeCli(project)) == 0
    definition = _definition(project)
    assert definition["instructions"]["example_question_sqls"][0]["sql"][0] == "-- dev notes: monthly\n"
    assert "The dev team owns it." in definition["instructions"]["text_instructions"][0]["content"][0]


def test_sync_refuses_a_left_over_dev_name(project, capsys):
    export = json.loads(json.dumps(EXPORT))
    export["instructions"]["example_question_sqls"][0]["sql"].append("UNION SELECT 1 FROM dev_jdoe_orders_feed.x")
    before = _yaml(project).read_bytes()
    assert _sync(project, FakeCli(project, export=export)) == 1
    assert "dev_jdoe_orders_feed" in capsys.readouterr().err
    assert _yaml(project).read_bytes() == before


@pytest.mark.parametrize("cli_kwargs, hint", [
    ({"summary_rc": 1}, "databricks bundle deploy -t dev"),
    ({"generate_rc": 1}, "space not found"),
    ({"write_export": False}, "orders_analyst.geniespace.json"),
])
def test_sync_failure_leaves_the_file_unchanged(project, capsys, cli_kwargs, hint):
    before = _yaml(project).read_bytes()
    assert _sync(project, FakeCli(project, **cli_kwargs)) == 1
    assert hint in capsys.readouterr().err
    assert _yaml(project).read_bytes() == before


def test_sync_uses_from_without_summary(project):
    cli = FakeCli(project)
    assert _sync(project, cli, "--from", "dev.dev_jdoe_orders_feed") == 0
    assert not any(call.startswith("bundle summary") for call in cli.calls)
    assert {"identifier": "${var.catalog}." + REF + ".orders"} in _definition(project)["data_sources"]["tables"]


def test_synced_file_still_parses_and_validates(project, bundle_schema):
    assert _sync(project, FakeCli(project)) == 0
    text = _yaml(project).read_text(encoding="utf-8")
    assert yamlish.load(text) == yaml.safe_load(text)
    errors = schema_errors(bundle_schema, merge(minimal_bundle_ai(), yaml.safe_load(text)))
    assert not errors, "\n".join(errors[:10])


def test_sync_in_a_target_that_does_not_rename_the_schema(project):
    # No development mode: the schema's deployed name is also the key inside the reference itself.
    export = json.loads(json.dumps(EXPORT).replace("dev_jdoe_orders_feed", "orders_feed"))
    assert _sync(project, FakeCli(project, export=export), "--from", "dev.orders_feed") == 0
    assert {"identifier": "${var.catalog}." + REF + ".orders"} in _definition(project)["data_sources"]["tables"]
