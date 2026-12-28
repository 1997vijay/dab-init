"""Prompt helpers: numbered choices, checked answers, the confirm step."""

import pytest

from dab_init import cli


class Script:
    """Stands in for cli.ask: answers in turn; an empty answer (Enter) takes the default, as ask does."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, prompt, default, choices=None):
        self.asked.append(prompt)
        answer = self.answers.pop(0) if self.answers else ""
        return answer or default


def test_choose_maps_numbers_and_takes_typed_names(monkeypatch):
    for answer, expected in (("2", "b"), ("my-model.v1", "my-model.v1"), ("", "a")):
        script = Script(answer)
        monkeypatch.setattr(cli, "ask", script)
        assert cli.choose("Anthropic model", ["a", "b", "c"], "a", cli.check_model) == expected
        assert script.asked == ["Anthropic model (1 = a, 2 = b, 3 = c, or type a name)"]


def test_choose_rejects_out_of_range_numbers(monkeypatch):
    script = Script("7", "0", "1")
    monkeypatch.setattr(cli, "ask", script)
    assert cli.choose("Anthropic model", ["a", "b", "c"], "a", cli.check_model) == "a"
    assert len(script.asked) == 3


def test_ask_valid_stops_after_three_tries(monkeypatch):
    monkeypatch.setattr(cli, "ask", Script("bad-name", "bad name", "-x"))
    with pytest.raises(cli.GaveUp):
        cli.ask_valid("Schema", "ai", cli.check_name)


def test_checks():
    assert cli.check_name("ai") is None and cli.check_name("bad-name")
    assert cli.check_model("gpt-5") is None and cli.check_model("bad model")
    assert cli.check_group("data team") is None and cli.check_group(" ")
    assert cli.check_limit("60") is None
    for bad in ("0", "100001", "x", "-5"):
        assert cli.check_limit(bad), bad


def test_confirm_write_prints_files_and_answers(monkeypatch, capsys):
    monkeypatch.setattr(cli, "ask", Script("no"))
    assert cli.confirm_write(["resources/x.yml"], [("model", "gpt-5"), ("schema", "ai")]) is False
    out = capsys.readouterr().out
    assert "About to write:" in out and "resources/x.yml" in out and "model: gpt-5" in out and "schema: ai" in out
    monkeypatch.setattr(cli, "ask", Script("yes"))
    assert cli.confirm_write(["resources/x.yml"], []) is True


def test_main_reports_gave_up(monkeypatch, capsys):
    def gives_up(project, force):
        raise cli.GaveUp("No valid answer for: Schema.")

    monkeypatch.setattr(cli, "cmd_add_common", gives_up)
    assert cli.main(["add", "common"]) == 2
    err = capsys.readouterr().err
    assert "No valid answer for: Schema." in err and "Nothing was written." in err
