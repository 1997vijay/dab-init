"""Helpers shared by the template tests."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def schema_errors(bundle_schema: dict, cfg: dict) -> list[str]:
    jsonschema = pytest.importorskip("jsonschema")
    errors = sorted(jsonschema.Draft202012Validator(bundle_schema).iter_errors(cfg), key=lambda e: list(e.path))
    return [f"{'/'.join(map(str, e.path))}: {e.message[:200]}" for e in errors]


def minimal_bundle() -> dict:
    """A bundle that declares the variables an asset's resources use."""
    return {
        "bundle": {"name": "t", "engine": "direct"},
        "variables": {
            "catalog": {"default": "dev"},
            "schema": {"default": "orders"},
            "secret_scope": {"default": "orders-dev"},
        },
    }


def minimal_bundle_ai() -> dict:
    """minimal_bundle() plus every variable the ai_gateway and genie assets use."""
    bundle = minimal_bundle()
    bundle["variables"].update({
        "protect_data": {"default": False},
        "warehouse_id": {"default": "0123456789abcdef"},
    })
    return bundle
