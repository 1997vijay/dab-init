"""common asset: logger, runtime and settings from the user's Scripts_New, adapted to bundles."""

import json
import os
import subprocess
import sys


def test_common_and_config_go_directly_into_src(render):
    out = render("common", {"project_name": "orders_feed"})
    for f in ("__init__.py", "logger.py", "runtime.py", "settings.py"):
        assert (out / "src" / "common" / f).is_file(), f
    assert (out / "src" / "config" / "settings.json").is_file()
    assert (out / "tests" / "common" / "test_settings.py").is_file()
    assert (out / "tests" / "common" / "test_logger.py").is_file()
    # With an __init__.py, pytest would import tests/common as `common`, and the tests would never see src/common.
    assert not (out / "tests" / "common" / "__init__.py").exists()


def test_generated_common_tests_pass(render):
    out = render("common", {"project_name": "orders_feed"})
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/common"], cwd=out,
                       env={**os.environ, "PYTHONPATH": str(out / "src")}, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert " passed" in r.stdout


def test_settings_json_holds_the_values_and_settings_py_holds_none(render):
    out = render("common", {"project_name": "orders_feed", "dev_catalog": "sales_dev", "prod_catalog": "sales",
                            "dev_scope": "sales-dev", "prod_scope": "sales-prod"})
    configs = json.loads((out / "src/config/settings.json").read_text(encoding="utf-8"))
    keys = {"client_id_key": "client-id", "client_secret_key": "client-secret"}
    assert configs == {"dev": {**keys, "CATALOG_NAME": "sales_dev", "ENV": "dev", "SCOPE": "sales-dev"},
                       "prod": {**keys, "CATALOG_NAME": "sales", "ENV": "prod", "SCOPE": "sales-prod"}}
    # The code is the same file in every project; nothing in it names one.
    code = (out / "src/common/settings.py").read_text(encoding="utf-8")
    assert "sales" not in code and "orders_feed" not in code
    assert code == (render("common", {"project_name": "other"}) / "src/common/settings.py").read_text(encoding="utf-8")


def test_staging_is_one_more_block(render):
    out = render("common", {"project_name": "orders_feed", "include_staging": "yes", "staging_catalog": "stg"})
    configs = json.loads((out / "src/config/settings.json").read_text(encoding="utf-8"))
    assert list(configs) == ["dev", "staging", "prod"]
    assert (configs["staging"]["CATALOG_NAME"], configs["staging"]["ENV"]) == ("stg", "staging")


def test_a_missing_settings_file_does_not_break_the_logger(render):
    # A folder that was not committed or deployed must not stop code that only needs the logger.
    out = render("common", {"project_name": "orders_feed"})
    (out / "src/config/settings.json").unlink()
    r = subprocess.run([sys.executable, "-c", "from common import DBRXLogger; DBRXLogger()"], cwd=out,
                       env={**os.environ, "PYTHONPATH": str(out / "src")}, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_common_has_no_workspace_or_secret_names(render):
    out = render("common", {"project_name": "orders_feed"})
    text = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*.py"))
    for needle in ("azuredatabricks.net", "cloud.databricks.com", "kv-"):
        assert needle not in text, needle
