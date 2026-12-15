"""common asset: logger, runtime and settings from the user's Scripts_New, adapted to bundles."""

from pathlib import Path

import os
import subprocess
import sys


def test_common_lands_in_the_package(render):
    out = render("common", {"package_name": "orders_feed"})
    for f in ("__init__.py", "logger.py", "runtime.py", "settings.py"):
        assert (out / "src" / "orders_feed" / "common" / f).is_file(), f
    assert (out / "tests" / "common" / "test_settings.py").is_file()
    assert (out / "tests" / "common" / "test_logger.py").is_file()


def test_generated_common_tests_pass(render):
    out = render("common", {"package_name": "orders_feed"})
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/common"], cwd=out,
                       env={**os.environ, "PYTHONPATH": str(out / "src")}, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert " passed" in r.stdout


def test_settings_is_the_users_script_line_for_line(render):
    # The user's own settings.py: only the per-project values differ (placeholders here, with no bundle to read),
    # plus `from exc` on the RuntimeError so the project's lint passes. tests/golden holds the expected file.
    text = (render("common", {"package_name": "orders_feed"}) / "src/orders_feed/common/settings.py").read_text(
        encoding="utf-8")
    assert text == (Path(__file__).parent / "golden" / "common_settings.py.txt").read_text(encoding="utf-8")


def test_common_has_no_workspace_or_secret_names(render):
    out = render("common", {"package_name": "orders_feed"})
    text = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*.py"))
    for needle in ("azuredatabricks.net", "cloud.databricks.com", "kv-"):
        assert needle not in text, needle
