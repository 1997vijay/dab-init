"""Settings: config/settings.json, and which of its environments a run gets."""

import json

import pytest

import common.settings as settings_module
from common import Settings

KEYS = {"client_id_key", "client_secret_key", "CATALOG_NAME", "ENV", "SCOPE"}
CONFIGS = {env: {"client_id_key": "client-id", "client_secret_key": "client-secret", "CATALOG_NAME": f"{env}_cat",
                 "ENV": env, "SCOPE": f"orders-{env}"} for env in ("dev", "prod")}
SECRETS = {("orders-dev", "client-id"): "dev-app-id", ("orders-prod", "client-id"): "prod-app-id"}


class FakeDbutils:
    """Just enough of dbutils: widgets.get for job parameters and secrets.get."""

    def __init__(self, parameters):
        self.widgets = _Lookup(lambda name: parameters[name])
        self.secrets = _Lookup(lambda scope, key: SECRETS[(scope, key)])


class _Lookup:
    def __init__(self, get):
        self.get = get


@pytest.fixture
def run_with(monkeypatch, tmp_path):
    """run_with(env="prod") -> Settings as a notebook gets them in a job that passes these parameters."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(CONFIGS), encoding="utf-8")
    monkeypatch.setattr(settings_module, "_CONFIG_PATH", path)

    def _run_with(env_override=None, **parameters):
        monkeypatch.setattr(settings_module, "get_dbutils", lambda: FakeDbutils(parameters))
        return Settings(None, env_override=env_override)

    return _run_with


def test_this_projects_file_has_every_key_for_every_environment():
    configs = json.loads(settings_module._CONFIG_PATH.read_text(encoding="utf-8"))
    assert {"dev", "prod"} <= set(configs)
    for env, values in configs.items():
        assert KEYS <= set(values), env
        assert values["ENV"] == env


def test_the_job_parameter_picks_the_environment(run_with):
    settings = run_with(env="prod")
    assert (settings.ENV, settings.CATALOG_NAME, settings.SCOPE) == ("prod", "prod_cat", "orders-prod")


def test_without_a_parameter_it_is_dev(run_with):
    assert run_with().ENV == "dev"                    # a notebook opened by hand
    assert run_with(other="1").ENV == "dev"


def test_outside_databricks_it_is_dev_too(run_with, monkeypatch):
    run_with()
    monkeypatch.setattr(settings_module, "get_dbutils", lambda: 1 / 0)
    assert Settings(None).ENV == "dev"


def test_env_override_wins(run_with):
    assert run_with(env_override="prod", env="dev").CATALOG_NAME == "prod_cat"


def test_an_unknown_environment_names_the_known_ones(run_with):
    with pytest.raises(ValueError, match="qa.*dev, prod"):
        run_with(env="qa")


@pytest.mark.parametrize("content", [None, "{not json"], ids=["missing", "broken"])
def test_a_missing_or_broken_file_says_which_file(run_with, content):
    run_with()
    settings_module._CONFIG_PATH.unlink()
    if content:
        settings_module._CONFIG_PATH.write_text(content, encoding="utf-8")
    with pytest.raises(RuntimeError, match="settings.json"):
        run_with()


def test_every_value_is_an_attribute_and_secrets_come_from_the_scope(run_with):
    settings = run_with(env="prod")
    assert settings.client_id_key == "client-id"
    assert settings.CLIENT_ID == "prod-app-id"
    assert settings.CLIENT_SECRET == ""                   # missing in the scope: empty, never an error
