"""yamlish: the standard-library YAML reader must read bundle files the way PyYAML does."""

import os
from pathlib import Path

import pytest
import yaml

from dab_init import yamlish

# Optional: a folder of bundle YAML templates to cross-check the parser against (set DAB_INIT_YAML_SAMPLES).
AGENTS_TEMPLATES = Path(os.environ["DAB_INIT_YAML_SAMPLES"]) if os.environ.get("DAB_INIT_YAML_SAMPLES") else None

FEATURES = """\
# a comment line
bundle:
  name: "quoted name"   # trailing comment
  other: 'it''s'
  hash_in_value: a#b
  url: https://adb-1.2.azuredatabricks.net
  interp: ${var.catalog}.${var.schema}
anchors:
  base: &base
    a: 1
    b: [x, "y, z", 3]
  derived:
    <<: *base
    b: overridden
list:
- a
- b: 1
  c: 2
-   - nested
    - seq
- {k: v, n: 2, ref: "${var.x}"}
-
  late: value
folded: >-
  line one
  line two

  after a blank
literal: |
  keep
    indent
  # not a comment
keep_trailing: |+
  text

empty:
nulls: ~
bools: [true, false, True]
number: 1.5
negative: -3
multi_plain: first
  second
quoted_multi: "one
  two"
escapes: "tab\\tquote\\" unicode \\u00e9"
seq_at_key_indent:
- one
- two
after_seq: done
nested:
  deeper:
    deepest: [a, [b, c], {d: e}]
"""


def _norm(value):
    """PyYAML (YAML 1.1) reads the key `on` as True; YAML 1.2 readers, like the Databricks CLI, keep 'on'."""
    if isinstance(value, dict):
        return {("on" if k is True else k): _norm(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_norm(v) for v in value]
    return value


def test_reads_the_features_bundle_files_use():
    assert yamlish.load(FEATURES) == yaml.safe_load(FEATURES)


@pytest.mark.parametrize("text, expected", [
    ("", None),
    ("# only a comment\n", None),
    ("\ufeffbundle:\n  name: x\n", {"bundle": {"name": "x"}}),
    ("---\na: 1\n", {"a": 1}),
    ("a: 1\n---\nb: 2\n", {"a": 1}),
    ("a: 1\r\nb:\r\n  - x\r\n", {"a": 1, "b": ["x"]}),
    ("k: v # c\n", {"k": "v"}),
    ("k: 'a # not a comment'\n", {"k": "a # not a comment"}),
    ("k: it's fine # comment\n", {"k": "it's fine"}),
])
def test_small_documents(text, expected):
    assert yamlish.load(text) == expected


@pytest.mark.parametrize("text", ["a:\n\tb: 1\n", "a: [1, 2\n", "a: 1\n  b: 2\n", "a: *missing\n"])
def test_invalid_documents_raise_with_a_line_number(text):
    with pytest.raises(yamlish.YamlError, match="line"):
        yamlish.load(text)


def test_reads_every_yaml_file_the_templates_render(render):
    answers = {"project_name": "orders_feed", "dev_host": "https://dev.example.com",
               "prod_host": "https://prod.example.com", "node_type_id": "i3.xlarge", "include_pipeline": "yes",
               "pr_checks": "yes"}
    files = list(render("project", answers).rglob("*.yml"))
    files += list(render("project", {**answers, "serverless": "no", "task_type": "python", "schedule": "daily",
                                     "package_manager": "pip"}).rglob("*.yml"))
    assert len(files) >= 12
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert yamlish.load(text) == _norm(yaml.safe_load(text)), path


def test_reads_the_existing_setups_yaml_templates():
    if AGENTS_TEMPLATES is None or not AGENTS_TEMPLATES.is_dir():
        pytest.skip("set DAB_INIT_YAML_SAMPLES to a folder of bundle YAML templates")
    files = [p for p in AGENTS_TEMPLATES.rglob("*.yml") if "templates" in p.parts]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert yamlish.load(text) == _norm(yaml.safe_load(text)), path
