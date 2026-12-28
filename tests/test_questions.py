"""questions: what `dab-init new` asks, and that its answers make a project."""

import builtins
import json
import subprocess

import pytest

from dab_init import cli, questions, ui

HOST = "https://dev.example.com"


@pytest.fixture
def asked(monkeypatch):
    """asked(**typed): answer the questions of these names, press Enter on the others; .log is [(prompt, default, choices)]."""
    def _asked(**typed):
        log, order = [], {}

        def ask(prompt, default, choices=None):
            log.append((prompt, default, choices))
            name = next((n for n, q in schema.items() if prompt.startswith(q["description"].split(" (")[0])), None)
            order.setdefault(name, 0)
            answers = typed.get(name, default)
            answers = answers if isinstance(answers, list) else [answers]
            order[name] += 1
            return answers[min(order[name], len(answers)) - 1]

        schema = dict(questions.project_questions())
        monkeypatch.setattr(cli, "ask", ask)
        return questions.new_project(HOST, cli.ask_valid), log
    return _asked


def test_enter_everywhere_gives_the_defaults(asked):
    # The Databricks CLI's own prompts started on "yes", so Enter switched on a pipeline, staging and pull request checks.
    answers, log = asked()
    assert {name: answers[name] for name in ("include_job", "include_pipeline", "include_staging", "pr_checks", "setup_catalog")} == {
        "include_job": "yes", "include_pipeline": "no", "include_staging": "no", "pr_checks": "no", "setup_catalog": "yes"}
    assert answers["dev_host"] == answers["prod_host"] == HOST and answers["volumes"] == "none"
    assert "staging_host" not in answers and "include_volume" not in answers and "node_type_id" not in answers
    assert not any("{{" in f"{prompt}{default}" for prompt, default, _ in log)


def test_questions_follow_the_answers(asked):
    answers, log = asked(include_staging="yes", prod_host="https://prod.example.com", schemas="bronze, gold")
    assert answers["staging_host"] == "https://prod.example.com" and answers["staging_catalog"] == "staging"
    assert any("bronze.landing,bronze.checkpoint" in prompt for prompt, _, _ in log)
    answers, _ = asked(setup_catalog="no", include_volume="yes")
    assert answers["volume_name"] == "landing" and "schemas" not in answers and "volumes" not in answers


def test_a_wrong_answer_is_asked_again(asked, capsys):
    answers, log = asked(project_name=["Orders Feed", "orders_feed"], dev_catalog=["", "dev"])
    assert answers["project_name"] == "orders_feed" and answers["dev_catalog"] == "dev"
    assert dict(questions.project_questions())["project_name"]["pattern_match_failure_message"] in capsys.readouterr().out


def test_every_section_starts_at_a_question_that_is_always_asked():
    schema = dict(questions.project_questions())
    assert all("skip_prompt_if" not in schema[name] for name in questions.SECTIONS)


def test_labels_fit_the_column_of_answers():
    for name, question in questions.project_questions():
        if question.get("skip_prompt_if") != {}:
            assert len(question["description"].split(" (")[0]) < ui.LABEL_WIDTH, name


@pytest.mark.parametrize("typed", [{}, {"include_staging": "yes", "setup_catalog": "no", "include_volume": "yes", "package_manager": "pip"}],
                         ids=["enter everywhere", "staging, own volume, pip"])
def test_the_answers_make_the_project(asked, cli_env, spaced_tmp, typed):
    answers, _ = asked(**typed)
    # node_type_id asks the workspace for its smallest node; there is none here
    out = questions_render({**answers, "node_type_id": "i3.xlarge"}, spaced_tmp)
    saved = json.loads((out / "my_project/.dab-init.json").read_text(encoding="utf-8"))["answers"]
    assert {name: saved[name] for name in answers if name in saved} == {n: v for n, v in answers.items() if n in saved}
    assert (out / "my_project/.github/workflows/deploy-staging.yml").exists() == ("include_staging" in typed)


def questions_render(answers, folder):
    from dab_init.steps import render_template
    return render_template("project", answers, folder / "out")


def test_new_asks_after_the_sign_in_and_builds_the_project(cli_env, spaced_tmp, monkeypatch, capsys):
    def run(cmd, **kwargs):
        if "describe" in cmd:
            assert cmd[-2:] == ["--profile", "dev"]
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "success", "details": {"host": HOST + "/"}}), "")
        if "init" in cmd:                                             # as the workspace would answer smallest_node_type
            config = cmd[cmd.index("--config-file") + 1]
            given = json.loads(open(config, encoding="utf-8").read())
            assert "node_type_id" not in given
            open(config, "w", encoding="utf-8").write(json.dumps({**given, "node_type_id": "i3.xlarge"}))
            cmd = [part for part in cmd if part not in ("--profile", "dev")]
        return subprocess.run(cmd, **kwargs)

    monkeypatch.setattr(builtins, "input", lambda prompt: "")
    assert cli.cmd_new(spaced_tmp, "dev", None, False, False, False, run=run) == 0
    out = capsys.readouterr().out
    assert out.index(f"Signed in to {HOST}") < out.index("\nProject\n") < out.index("\nGitHub\n") < out.index("Created")
    assert not (spaced_tmp / "my_project/.github/workflows/deploy-staging.yml").exists()
