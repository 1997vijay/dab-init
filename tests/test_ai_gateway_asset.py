"""ai_gateway asset: Unity AI Gateway provider and model services, with the person's answers written in."""

import itertools
import re

import pytest
import yaml

from dab_init import yamlish
from dab_init.steps import TEMPLATES
from helpers import load_yaml, merge, minimal_bundle_ai, schema_errors

BASE = {"bundle_name": "orders_feed", "providers": "both", "embedding": "yes", "primary": "anthropic",
        "anthropic_model": "claude-sonnet-5-5", "openai_model": "gpt-5", "anthropic_secret": "anthropic_api_key",
        "openai_secret": "team_openai_key", "ai_schema": "ai", "chat_service": "orders_feed_chat",
        "chat_limit": "60", "embedding_model": "text-embedding-3-small",
        "embedding_service": "orders_feed_embedding", "embedding_limit": "600", "readers_group": "analysts",
        "dev_target": "dev"}
PARENT = "schemas/${var.catalog}.ai"
PROVIDERS = "model-provider-services/${var.catalog}.ai."
P = "${var.ai_service_prefix}"                   # empty, except dev_<you>_ in the development target
COMBINATIONS = [dict(providers=p, embedding=e) for p, e in itertools.product(("both", "openai", "anthropic"),
                                                                           ("yes", "no"))]
GRANTS = [{"principal": "analysts", "privileges": ["EXECUTE"]}]


def _text(out):
    return (out / "resources" / "ai_gateway.yml").read_text(encoding="utf-8")


def _resources(out):
    return load_yaml(out / "resources" / "ai_gateway.yml")["resources"]


def test_answers_are_written_into_the_file(render):
    res = _resources(render("ai_gateway", BASE))
    providers = res["model_provider_services"]
    assert set(providers) == {"orders_feed_anthropic", "orders_feed_openai"}
    openai = providers["orders_feed_openai"]
    assert openai["parent"] == PARENT
    assert openai["config"]["openai"]["direct"]["api_key"]["secret_reference"]["name"] == (
        "secrets/${var.catalog}.ai.team_openai_key")
    assert providers["orders_feed_anthropic"]["config"]["anthropic"]["direct"]["api_key"]["secret_reference"][
        "name"] == "secrets/${var.catalog}.ai.anthropic_api_key"
    assert {t["model"] for t in openai["config"]["targets"]} == {"gpt-5", "text-embedding-3-small"}
    for svc in providers.values():
        config = svc["config"]
        assert config["allow_all_targets"] is False
        assert not (config["forward_headers"] or config["forward_query_parameters"] or config["forward_unmanaged_paths"])
    chat = res["model_services"]["chat"]
    assert {k: v["model_provider_service_id"] for k, v in providers.items()} == {
        "orders_feed_anthropic": P + "orders_feed_anthropic", "orders_feed_openai": P + "orders_feed_openai"}
    assert chat["model_service_id"] == P + "orders_feed_chat" and chat["parent"] == PARENT
    assert chat["config"]["inference_table"] == {"parent": PARENT, "table_name_prefix": P + "orders_feed_chat"}
    assert chat["config"]["rate_limits"][0] == {"key": "RATE_LIMIT_KEY_USER_DEFAULT",
                                                "renewal_period": "RATE_LIMIT_RENEWAL_PERIOD_MINUTE", "requests": 60}
    assert chat["grants"] == GRANTS
    routing = chat["config"]["routing"]
    primary = routing["destinations"][0]
    assert primary["name"] == "anthropic-primary"
    assert primary["external_model_config"] == {"model_provider_service": PROVIDERS + P + "orders_feed_anthropic",
                                                "target": {"model": "claude-sonnet-5-5"}}
    fallback = routing["fallback"]["destinations"][0]
    assert fallback["name"] == "openai-fallback"
    assert fallback["external_model_config"] == {"model_provider_service": PROVIDERS + P + "orders_feed_openai",
                                                 "target": {"model": "gpt-5"}}


def test_openai_primary_falls_back_to_anthropic(render):
    routing = _resources(render("ai_gateway", {**BASE, "primary": "openai"}))["model_services"]["chat"]["config"][
        "routing"]
    assert routing["destinations"][0]["name"] == "openai-primary"
    assert routing["destinations"][0]["external_model_config"]["target"]["model"] == "gpt-5"
    fallback = routing["fallback"]["destinations"][0]
    assert fallback["name"] == "anthropic-fallback"
    assert fallback["external_model_config"] == {"model_provider_service": PROVIDERS + P + "orders_feed_anthropic",
                                                 "target": {"model": "claude-sonnet-5-5"}}


@pytest.mark.parametrize("provider, model", [("openai", "gpt-5"), ("anthropic", "claude-sonnet-5-5")])
def test_single_provider_has_no_fallback(render, provider, model):
    # primary says anthropic, but with one provider that provider is the primary
    res = _resources(render("ai_gateway", {**BASE, "providers": provider}))
    assert set(res["model_provider_services"]) == {f"orders_feed_{provider}"}
    routing = res["model_services"]["chat"]["config"]["routing"]
    assert "fallback" not in routing
    assert routing["destinations"][0]["external_model_config"] == {
        "model_provider_service": PROVIDERS + P + f"orders_feed_{provider}", "target": {"model": model}}


@pytest.mark.parametrize("variant", COMBINATIONS)
def test_every_chat_service_logs_limits_and_grants(render, variant):
    res = _resources(render("ai_gateway", {**BASE, **variant}))
    chat = res["model_services"]["chat"]
    assert chat["config"]["inference_table"]["parent"] == PARENT
    assert chat["config"]["rate_limits"] and chat["grants"] == GRANTS
    assert chat["lifecycle"]["prevent_destroy"] == "${var.protect_data}"
    chosen = {"both": ["anthropic", "openai"]}.get(variant["providers"], [variant["providers"]])
    assert sorted(d["resource"] for d in chat["lifecycle"]["depends_on"]) == [
        f"model_provider_services.orders_feed_{p}" for p in chosen]
    for svc in res["model_provider_services"].values():
        assert svc["lifecycle"]["prevent_destroy"] == "${var.protect_data}"


def test_embedding_is_pinned_and_declares_its_api(render):
    res = _resources(render("ai_gateway", {**BASE, "embedding_limit": "900"}))
    emb = res["model_services"]["embedding"]
    assert emb["model_service_id"] == P + "orders_feed_embedding"
    routing = emb["config"]["routing"]
    (dest,) = routing["destinations"]
    assert dest["external_model_config"]["target"] == {"model": "text-embedding-3-small",
                                                       "native_api_types": ["openai/v1/embeddings"]}
    assert "fallback" not in routing and "inference_table" not in emb["config"]
    assert emb["config"]["rate_limits"][0]["requests"] == 900
    assert emb["grants"] == GRANTS
    for variant in ({"embedding": "no"}, {"providers": "anthropic"}):
        assert "embedding" not in _resources(render("ai_gateway", {**BASE, **variant}))["model_services"]


def test_group_with_spaces_and_quotes(render):
    res = _resources(render("ai_gateway", {**BASE, "readers_group": 'data \\"eng\\" team'}))
    assert res["model_services"]["chat"]["grants"][0]["principal"] == 'data "eng" team'


@pytest.mark.parametrize("variant", COMBINATIONS)
def test_only_catalog_and_protect_data_need_pasting(render, variant):
    text = _text(render("ai_gateway", {**BASE, **variant}))
    assert set(re.findall(r"\$\{var\.(\w+)\}", text)) <= {"catalog", "protect_data", "ai_service_prefix"}
    assert "ai_service_prefix" in yaml.safe_load(text)["variables"]       # declared here: nothing to paste


def _resolved(out, prefix):
    """The resources as the CLI resolves them in a target where ai_service_prefix is prefix."""
    return yaml.safe_load(_text(out).replace(P, prefix))["resources"]


def _names(res):
    providers = {v["model_provider_service_id"] for v in res["model_provider_services"].values()}
    services = {v["model_service_id"] for v in res["model_services"].values()}
    tables = {v["config"]["inference_table"]["table_name_prefix"] for v in res["model_services"].values()
              if "inference_table" in v["config"]}                    # chat only: embedding has no payload table
    routes = set()
    for svc in res["model_services"].values():
        routing = svc["config"]["routing"]
        for dest in routing["destinations"] + routing.get("fallback", {}).get("destinations", []):
            routes.add(dest["external_model_config"]["model_provider_service"].removeprefix(PROVIDERS))
    return providers, services, tables, routes


@pytest.mark.parametrize("variant", COMBINATIONS)
def test_dev_deploys_get_their_own_service_names(render, variant):
    # mode: development renames jobs, Genie spaces and schemas, but not model services: without the prefix,
    # every developer's dev deploy (and CI's) would create the same services in the shared ai schema.
    out = render("ai_gateway", {**BASE, **variant})
    doc = yaml.safe_load(_text(out))
    assert doc["variables"]["ai_service_prefix"]["default"] == ""
    assert doc["targets"] == {"dev": {"variables": {"ai_service_prefix": "dev_${workspace.current_user.short_name}_"}}}
    for prefix in ("", "dev_jdoe_"):
        providers, services, tables, routes = _names(_resolved(out, prefix))
        assert routes <= providers, routes                  # every route reaches a provider this file creates
        assert all(name.startswith(prefix) for name in providers | services | tables)
    _, services, tables, _ = _names(_resolved(out, ""))     # prod: exactly the names typed
    assert "orders_feed_chat" in services and tables <= {"orders_feed_chat", "orders_feed_embedding"}


def test_dev_target_follows_the_bundle(render):
    doc = yaml.safe_load(_text(render("ai_gateway", {**BASE, "dev_target": "sandbox"})))
    assert list(doc["targets"]) == ["sandbox"]
    doc = yaml.safe_load(_text(render("ai_gateway", {**BASE, "dev_target": ""})))   # no development target
    assert "targets" not in doc and doc["variables"]["ai_service_prefix"]["default"] == ""


@pytest.mark.parametrize("variant", COMBINATIONS)
def test_ai_gateway_validates_and_reads_the_same(render, bundle_schema, variant):
    text = _text(render("ai_gateway", {**BASE, **variant}))
    errors = schema_errors(bundle_schema, merge(minimal_bundle_ai(), yaml.safe_load(text)))
    assert not errors, "\n".join(errors[:10])
    assert yamlish.load(text) == yaml.safe_load(text)


def test_no_secret_or_host_in_the_template():
    text = (TEMPLATES / "ai_gateway" / "template" / "resources" / "ai_gateway.yml.tmpl").read_text(encoding="utf-8")
    for line in text.splitlines():
        if "api_key:" in line:
            assert line.strip() == "api_key:", line
    assert "@" not in text and "https://" not in text
