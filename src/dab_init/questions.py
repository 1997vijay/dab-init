"""The questions of `dab-init new`, read from the project template.

`databricks bundle init` can ask them too, but it starts every choice on the first answer instead of the default, so Enter
would switch on everything that is off by default.
"""

from __future__ import annotations

import json
import re

from . import ui
from .steps import TEMPLATES

SECTIONS = {"project_name": "Project", "dev_host": "Workspaces", "developers_group": "Catalog and access",
            "dev_branch": "GitHub"}
FIRST_SCHEMA = '{{index ((regexp " *, *").Split .schemas -1) 0}}'


def project_questions() -> list[tuple[str, dict]]:
    schema = json.loads((TEMPLATES / "project" / "databricks_template_schema.json").read_text(encoding="utf-8"))
    return sorted(schema["properties"].items(), key=lambda item: item[1]["order"])


def new_project(host: str, ask_valid) -> dict[str, str]:
    """Ask for everything the template needs. ``host`` is the workspace the user is signed in to.

    Returns only what was asked: the template fills in the rest itself.
    """
    answers: dict[str, str] = {}
    known = {"workspace_host": host}                             # with the defaults of what is not asked

    def fill(text: str) -> str:
        if ".schemas" in text and "schemas" in known:
            text = text.replace(FIRST_SCHEMA, known["schemas"].split(",")[0].strip())
        return re.sub(r"\{\{\.?(\w+)\}\}", lambda m: known.get(m[1], m[0]), text)

    for name, question in project_questions():
        default = "none" if name == "volumes" else fill(question.get("default", ""))
        condition = question.get("skip_prompt_if")
        if condition is not None and all(known.get(key) == rule["const"]
                                         for key, rule in condition.get("properties", {}).items()):
            known[name] = default
            continue
        if name in SECTIONS:
            ui.section(SECTIONS[name])

        def check(answer: str, question=question) -> str | None:
            if not answer:
                return "This one needs an answer."
            if "pattern" in question and not re.search(question["pattern"], answer):
                return question["pattern_match_failure_message"]
            return None

        known[name] = answers[name] = ask_valid(fill(question["description"]), default, check, question.get("enum"))
    return answers
