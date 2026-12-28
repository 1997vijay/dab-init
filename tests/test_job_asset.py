"""job asset: resources/NAME.job.yml and src/NAME.py, wired to the project's settings."""

import re

import pytest

from helpers import load_yaml, merge, minimal_bundle, schema_errors

BASE = {"job_name": "orders_daily", "package_name": "orders_feed"}


def _job(out, name="orders_daily"):
    return load_yaml(out / "resources" / f"{name}.job.yml")["resources"]["jobs"][name]


def test_notebook_job_passes_its_environment(render):
    # Settings(spark) reads the job parameter env; without it a prod job would quietly use dev's values.
    out = render("job", BASE)
    job = _job(out)
    assert job["parameters"] == [{"name": "env", "default": "${bundle.target}"}]
    assert "${var." not in (out / "resources" / "orders_daily.job.yml").read_text(encoding="utf-8")
    (task,) = job["tasks"]
    assert task["notebook_task"]["notebook_path"] == "../src/orders_daily.py"
    assert job["max_concurrent_runs"] == 1 and job["queue"]["enabled"] is True
    assert "email_notifications" not in job                    # a commented example: no variable to declare
    assert job["tags"]["team"] == "data-engineering"
    assert "schedule" not in job


def test_notebook_reads_settings_without_widgets(render):
    text = (render("job", BASE) / "src" / "orders_daily.py").read_text(encoding="utf-8")
    assert text.startswith("# Databricks notebook source")
    assert "widgets" not in text
    assert "from orders_feed.common import" in text and re.search(r"^settings = Settings\(spark\)$", text, re.M)
    assert "SCHEMA_NAME" not in text and "settings.table" not in text      # the user's Settings has no schema


def test_python_file_job_on_serverless(render):
    out = render("job", {**BASE, "task_type": "python"})
    job = _job(out)
    (task,) = job["tasks"]
    assert task["spark_python_task"]["python_file"] == "../src/orders_daily.py"
    # A Python file gets arguments, not widgets, so the task passes it and the file hands it to Settings.
    assert task["spark_python_task"]["parameters"] == ["--env", "${bundle.target}"] and "parameters" not in job
    assert task["environment_key"] == "default"
    assert job["environments"][0]["spec"]["environment_version"] == "5"
    text = (out / "src" / "orders_daily.py").read_text(encoding="utf-8")
    assert "settings = Settings(spark, env_override=args.env)" in text and "# Databricks notebook source" not in text
    assert "SCHEMA_NAME" not in text and "settings.table" not in text


def test_classic_compute_uses_the_given_node_type(render):
    job = _job(render("job", {**BASE, "serverless": "no", "node_type_id": "Standard_D4ds_v5"}))
    assert "environments" not in job
    cluster = job["job_clusters"][0]
    assert cluster["new_cluster"]["node_type_id"] == "Standard_D4ds_v5"
    assert job["tasks"][0]["job_cluster_key"] == cluster["job_cluster_key"]


def test_daily_schedule(render):
    job = _job(render("job", {**BASE, "schedule": "daily", "schedule_hour": "7"}))
    assert job["schedule"]["quartz_cron_expression"] == "0 0 7 * * ?"
    assert job["schedule"]["timezone_id"] == "UTC"


def test_include_job_no_renders_nothing(render):
    out = render("job", {**BASE, "include_job": "no"})
    assert not [p for p in out.rglob("*") if p.is_file()]


@pytest.mark.parametrize("variant", [{}, {"task_type": "python"}, {"serverless": "no"},
                                     {"serverless": "no", "task_type": "python"}, {"schedule": "daily"}],
                         ids=["notebook", "python", "classic", "classic-python", "scheduled"])
def test_job_validates_against_the_bundle_schema(render, bundle_schema, variant):
    out = render("job", {**BASE, **variant})
    cfg = merge(minimal_bundle(), load_yaml(out / "resources" / "orders_daily.job.yml"))
    errors = schema_errors(bundle_schema, cfg)
    assert not errors, "\n".join(errors[:10])
