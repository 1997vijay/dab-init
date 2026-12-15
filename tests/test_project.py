"""project: reading an existing project (bundle, git root, package manager, package, house rules)."""

import shutil
import subprocess

import pytest

from dab_init import project
from dab_init.steps import StepError

HOSTS = {"dev_host": "https://dev.example.com", "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge"}


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_read_bundle_accepts_a_byte_order_mark(spaced_tmp):
    (spaced_tmp / "databricks.yml").write_bytes("﻿bundle:\n  name: legacy_app\n".encode("utf-8"))
    assert project.read_bundle(spaced_tmp) == {"bundle": {"name": "legacy_app"}}


def test_read_bundle_explains_a_missing_or_broken_file(spaced_tmp):
    with pytest.raises(StepError, match="databricks.yml"):
        project.read_bundle(spaced_tmp)
    _write(spaced_tmp / "databricks.yml", "bundle:\n\tname: x\n")
    with pytest.raises(StepError, match="line 2"):
        project.read_bundle(spaced_tmp)


def test_bundle_with_resources_merges_the_included_files(spaced_tmp):
    _write(spaced_tmp / "databricks.yml", "bundle:\n  name: b\ninclude:\n  - resources/*.yml\n")
    _write(spaced_tmp / "resources" / "a.job.yml", "resources:\n  jobs:\n    a: {name: a}\n")
    _write(spaced_tmp / "resources" / "b.pipeline.yml", "resources:\n  pipelines:\n    b: {name: b}\n")
    merged = project.bundle_with_resources(spaced_tmp)
    assert set(merged["resources"]) == {"jobs", "pipelines"} and merged["bundle"]["name"] == "b"


@pytest.mark.parametrize("files, expected", [
    ({"uv.lock": ""}, "uv"),
    ({"pyproject.toml": "[project]\nname = 'x'\n\n[dependency-groups]\ndev = ['pytest']\n"}, "uv"),
    ({"pyproject.toml": "[project]\nname = 'x'\n\n[tool.uv]\n"}, "uv"),
    ({"pyproject.toml": "[project]\nname = 'x'\n", "requirements-dev.txt": "pytest\n"}, "pip"),
    ({"pyproject.toml": "[project]\nname = 'x'\n"}, None),
    ({}, None),
])
def test_package_manager_detection(spaced_tmp, files, expected):
    for name, text in files.items():
        _write(spaced_tmp / name, text)
    assert project.package_manager(spaced_tmp) == expected


def test_package_names_from_pyproject_and_src(spaced_tmp):
    a = spaced_tmp / "a"
    _write(a / "pyproject.toml", '[project]\nname = "Orders-Feed"\nversion = "1"\n')
    (a / "src" / "orders_feed").mkdir(parents=True)
    (a / "src" / "other").mkdir()
    assert project.package_names(a) == ["orders_feed"]
    b = spaced_tmp / "b"
    _write(b / "src" / "beta" / "__init__.py", "")
    _write(b / "src" / "alpha" / "__init__.py", "")
    (b / "src" / "not_a_package").mkdir()
    assert project.package_names(b) == ["alpha", "beta"]
    assert project.package_names(spaced_tmp / "empty") == []


def test_package_names_match_the_folder_case_exactly(spaced_tmp):
    # Windows and macOS answer is_dir() for src/consumerreviews when the folder is src/ConsumerReviews.
    _write(spaced_tmp / "pyproject.toml", '[project]\nname = "ConsumerReviews"\nversion = "1"\n')
    _write(spaced_tmp / "src" / "ConsumerReviews" / "01_ingest.py", "# Databricks notebook source\n")
    (spaced_tmp / "src" / "utils").mkdir()
    assert project.package_names(spaced_tmp) == []
    _write(spaced_tmp / "src" / "ConsumerReviews" / "__init__.py", "")
    assert project.package_names(spaced_tmp) == ["ConsumerReviews"]


@pytest.mark.parametrize("host, node", [
    ("https://adb-1.2.azuredatabricks.net", "Standard_D4ds_v5"),
    ("https://1.2.gcp.databricks.com", "n2-highmem-4"),
    ("https://dbc-1.cloud.databricks.com", "i3.xlarge"),
])
def test_node_type_for_each_cloud(host, node):
    assert project.node_type_for(host) == node


def _bundle(prod):
    return {"bundle": {"name": "b"}, "resources": {"jobs": {"j": {"name": "j"}}},
            "targets": {"dev": {"mode": "development"}, "prod": prod}}


HOME = "/Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}"


def test_house_rules_flag_a_persons_prod_folder_and_people_only_permissions():
    findings = project.house_rule_findings(_bundle({
        "mode": "production",
        "workspace": {"root_path": "/Workspace/Users/jdoe/.bundle/${bundle.name}/${bundle.target}"},
        "permissions": [{"user_name": "jdoe", "level": "CAN_MANAGE"}],
    }))
    text = "\n".join(findings)
    assert len(findings) == 2
    assert f"root_path: {HOME}" in text
    assert "service_principal_name: ${workspace.current_user.userName}" in text
    assert "group_name: data-engineers" in text and "${var." not in text
    assert "run_as" not in text and "team_folder" not in text          # jobs run as whoever deploys


@pytest.mark.parametrize("root_path", ["/Workspace/Shared/.bundle/b", None])
def test_house_rules_flag_shared_and_default_prod_folders(root_path):
    prod = {"mode": "production", "permissions": [{"group_name": "g", "level": "CAN_VIEW"}]}
    if root_path:
        prod["workspace"] = {"root_path": root_path}
    findings = project.house_rule_findings(_bundle(prod))
    assert len(findings) == 1 and f"root_path: {HOME}" in findings[0]


@pytest.mark.parametrize("root_path", [HOME, "/Workspace/Users/0f5a3c2e-1111-4222-8333-944455556666/.bundle",
                                       "/Workspace/data-engineering/.bundle/b/prod"])
def test_house_rules_accept_the_deployers_home_a_service_principal_home_and_a_team_folder(root_path):
    bundle = _bundle({"mode": "production", "workspace": {"root_path": root_path},
                      "permissions": [{"service_principal_name": "abc", "level": "CAN_MANAGE"}]})
    assert project.house_rule_findings(bundle) == []


def test_house_rules_pass_the_project_template(render):
    p = render("project", {"project_name": "orders_feed", **HOSTS, "include_pipeline": "yes"}) / "orders_feed"
    assert project.house_rule_findings(project.bundle_with_resources(p)) == []


def test_missing_variables():
    bundle = {"variables": {"catalog": {}, "schema": {"default": "s"}}}
    assert project.missing_variables(bundle, ["catalog", "schema", "secret_scope"]) == ["secret_scope"]
    assert project.missing_variables({}, ["catalog"]) == ["catalog"]


def test_git_root_of_a_subfolder(spaced_tmp):
    if not shutil.which("git"):
        pytest.skip("git not installed")
    subprocess.run(["git", "init", "-q", str(spaced_tmp)], check=True)
    sub = spaced_tmp / "pipelines" / "legacy app"
    sub.mkdir(parents=True)
    assert project.git_root(sub).resolve() == spaced_tmp.resolve()
    outside = spaced_tmp.parent / "not a repo"
    outside.mkdir()
    assert project.git_root(outside) is None
