"""ui: colours, wrapped text and questions in a terminal; plain text everywhere else."""

import builtins
import re
import sys

import pytest

from dab_init import cli, ui


class Screen:
    """A small terminal: what is left on it after the escape codes ui uses."""

    def __init__(self, width):
        self.width, self.rows, self.row, self.col = width, [""], 0, 0

    def write(self, text):
        for code, char in re.findall(r"(\x1b\[[0-9;?]*[A-Za-z])|(.|\n)", text):
            if code:
                self._code(code[-1], code[2:-1])
            elif char == "\n":
                self._down()
            elif char == "\r":
                self.col = 0
            else:
                if self.col == self.width:
                    self._down()
                line = self.rows[self.row].ljust(self.col)
                self.rows[self.row] = line[:self.col] + char + line[self.col + 1:]
                self.col += 1
        return self

    def _down(self):
        self.row, self.col = self.row + 1, 0
        if self.row == len(self.rows):
            self.rows.append("")

    def _code(self, kind, number):
        if kind == "A":
            self.row -= int(number or 1)
            assert self.row >= 0, "moved above the first line"
        elif kind == "J":
            self.rows = self.rows[:self.row] + [self.rows[self.row][:self.col]]
        elif kind == "K":
            self.rows[self.row] = "" if number == "2" else self.rows[self.row][:self.col]
        else:
            assert kind in "mhl", kind

    def lines(self):
        return [line.rstrip() for line in self.rows if line.strip()]


@pytest.fixture
def terminal(monkeypatch, capsys):
    """terminal(*typed, keys=[...], width=80): ui as in a terminal; .lines() is what the user sees at the end."""
    def _terminal(*typed, keys=(), width=80):
        typed, keys = list(typed), list(keys)

        def fake_input(prompt=""):
            answer = typed.pop(0)
            sys.stdout.write(f"{prompt}{answer}\n")                  # the terminal echoes the answer and Enter
            return answer

        monkeypatch.setattr(ui, "fancy", lambda stream=None: True)
        monkeypatch.setattr(ui, "_keyboard", lambda: True)
        monkeypatch.setattr(ui, "_width", lambda: width)
        monkeypatch.setattr(ui, "read_key", lambda: keys.pop(0))
        monkeypatch.setattr(builtins, "input", fake_input)
        screen = Screen(width)
        return lambda: screen.write(capsys.readouterr().out).lines()
    return _terminal


# -- plain ------------------------------------------------------------------------------------------------------

def test_without_a_terminal_everything_is_plain_text(capsys, monkeypatch):
    asked = []
    monkeypatch.setattr(builtins, "input", lambda prompt: asked.append(prompt) or "")
    ui.say("Run `uv sync` " + "now " * 60)
    ui.done("Created x")
    ui.section("Project")
    ui.heading("Next steps:")
    ui.step("uv sync")
    ui.block("bundle:\n  engine: direct")
    ui.files(["a.py", "b.py (deleted)"])
    assert ui.ask("Schedule", "none", ["none", "daily"]) == "none" and ui.ask("Schemas (comma-separated)", "raw") == "raw"
    ui.error("Error: no")
    out, err = capsys.readouterr()
    assert "\x1b" not in out + err and err == "Error: no\n"
    for text in ("Run `uv sync` now now", "Created x\n", "\nProject\n", "\nNext steps:\n", "==> uv sync", "  a.py\n  b.py (deleted)\n"):
        assert text in out, text
    assert max(map(len, out.splitlines())) > 200                           # nothing wrapped: logs are searched, not read
    assert asked == ["Schedule (none, daily) [none]: ", "Schemas (comma-separated) [raw]: "]


@pytest.mark.parametrize(("tty", "env", "encoding", "expected"), [
    (True, {}, "utf-8", True), (False, {}, "utf-8", False), (True, {"NO_COLOR": "1"}, "utf-8", False),
    (True, {"TERM": "dumb"}, "utf-8", False), (True, {}, "cp1252", False)])
def test_fancy_only_where_it_shows_correctly(monkeypatch, tty, env, encoding, expected):
    class Stream:
        def isatty(self):
            return tty
    stream = Stream()
    stream.encoding = encoding
    monkeypatch.setattr(ui, "_ansi", lambda stream: True)
    for name in ("NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert ui.fancy(stream) is expected


# -- text in a terminal ---------------------------------------------------------------------------------------------

def test_long_text_wraps_between_words_and_keeps_commands_whole(terminal):
    lines = terminal(width=60)
    ui.say("The deploy workflows don't run it yet. Run this once, and commit it: `dab-init add workflows --force` adds it.\n"
           "  - an indented line that is much longer than the sixty columns of this terminal")
    shown = lines()
    assert max(map(len, shown)) <= 60 and any("dab-init add workflows --force" in line for line in shown)
    assert not any("`" in line for line in shown)                          # a colour marks the command instead
    assert [line for line in shown if line.startswith("    ")]             # the rest of an indented line stays under its text


def test_blocks_to_paste_are_never_wrapped(terminal, capsys):
    terminal(width=40)
    sql = "GRANT CREATE CATALOG ON METASTORE TO `<deploy-sp-application-id>`;"
    ui.block(sql)
    assert re.sub(r"\x1b\[\d+m", "", capsys.readouterr().out) == sql + "\n"


def test_files_show_what_happens_to_them(terminal):
    lines = terminal()
    ui.files(["new.py", "old.py (replaced: --force)", "same.py (already there, kept)", "gone.py (deleted)"])
    assert [line.split()[0] for line in lines()] == ["+", "~", "=", "-"]


@pytest.mark.parametrize("width", [80, 121, 200])
def test_the_banner_is_centred_name_description_version(terminal, width):
    lines = terminal(width=width)
    ui.banner("What it does", "1.2.3")
    shown = lines()
    assert len(shown) == len(ui.LOGO) + 2 and "█" in shown[0]
    assert shown[-2].strip() == "What it does" and shown[-1].strip() == "v1.2.3"
    logo = max(map(len, ui.LOGO))
    for line, length in ((shown[0], logo), (shown[-2], len("What it does")), (shown[-1], len("v1.2.3"))):
        assert len(line) - len(line.lstrip()) == (width - length) // 2


def test_the_banner_in_a_narrow_window_has_the_name_in_letters(terminal):
    lines = terminal(width=40)
    ui.banner("What it does", "1.2.3")
    assert [line.strip() for line in lines()] == ["dab-init", "What it does", "v1.2.3"]


def test_the_banner_is_one_line_without_a_terminal(capsys):
    ui.banner("What it does", "1.2.3")
    assert capsys.readouterr().out == "\ndab-init 1.2.3: What it does\n\n"


# -- questions in a terminal ------------------------------------------------------------------------------------------

def test_an_answer_folds_the_question_to_one_line(terminal):
    lines = terminal("raw,gold", "")
    assert ui.ask("Schemas to create (comma-separated, " + "a long explanation " * 9 + "that wraps)", "raw") == "raw,gold"
    assert ui.ask("Dev catalog", "dev") == "dev"
    shown = lines()
    assert len(shown) == 2 and all(line.startswith("✓") for line in shown)
    assert shown[0].split()[-1] == "raw,gold" and shown[1].split()[-1] == "dev"
    assert shown[0].index("raw,gold") == shown[1].index("dev", 8)          # the answers form a column


def test_a_choice_starts_on_its_default(terminal):
    # The Databricks CLI starts on the first choice, so Enter gave you a staging environment that defaults to no.
    lines = terminal(keys=["enter"])
    assert ui.ask("Add staging?", "no", ["yes", "no"]) == "no"
    assert lines() == ["✓ Add staging?".ljust(ui.LABEL_WIDTH + 2) + "no"]


@pytest.mark.parametrize(("keys", "expected"), [
    (["right", "enter"], "openai"), (["left", "enter"], "both"), (["down", "down", "enter"], "both"),
    (["o", "enter"], "openai"), ([*"both", "enter"], "both"), (["x", "enter"], "anthropic")])
def test_a_choice_takes_arrows_and_typing(terminal, keys, expected):
    lines = terminal(keys=keys)
    assert ui.ask("Providers (which models)", "anthropic", ["anthropic", "openai", "both"]) == expected
    assert len(lines()) == 1


def test_other_keys_do_not_move_a_choice(terminal):
    terminal(keys=["", "\x1b", "\x08", "enter"])                           # F5 or Delete, Esc, Backspace
    assert ui.ask("Add staging?", "no", ["yes", "no"]) == "no"


def test_the_reason_takes_the_place_of_a_refused_answer_until_the_next_one(terminal):
    lines = terminal("bad name", "bad", "ai")
    ui.say("above")
    ui.ask("Schema", "raw")
    ui.reject("Use letters, digits and underscores.")
    assert lines() == ["above", "✗ Use letters, digits and underscores."]
    ui.ask("Schema", "raw")
    ui.reject("Still not a name.")
    ui.ask("Schema", "raw")
    assert lines()[-1].split() == ["✓", "Schema", "ai"]


def test_a_corrected_answer_leaves_one_line(terminal):
    lines = terminal("bad name", "bad", "ai")
    ui.say("above")
    ui.ask("Schema", "raw")
    ui.reject("Use letters, digits and underscores. " * 5)                 # takes more than one row
    ui.ask("Schema", "raw")
    ui.reject("Still not a name.")
    ui.ask("Schema", "raw")
    assert [line.split() for line in lines()] == [["above"], ["✓", "Schema", "ai"]]


def test_a_path_with_spaces_stays_in_one_piece(terminal, monkeypatch, capsys):
    lines = terminal(width=55)
    ui.done(f"Created {ui.whole('C:/Users/First Last/Desktop/New folder/my_project')}")
    assert lines() == ["✓ Created", "  C:/Users/First Last/Desktop/New folder/my_project"]
    monkeypatch.setattr(ui, "fancy", lambda stream=None: False)
    ui.done(f"Created {ui.whole('C:/New folder')}")
    assert capsys.readouterr().out == "Created C:/New folder\n"


@pytest.mark.parametrize("length", range(55, 62))
def test_an_answer_that_fills_the_line_never_erases_the_lines_above(terminal, length):
    lines = terminal("x" * length, width=60)
    ui.say("the line above")
    assert ui.ask("Dev catalog", "dev") == "x" * length
    assert lines()[0] == "the line above"


def test_ctrl_c_at_a_typed_question_stops_the_command(terminal, monkeypatch, tmp_path, capsys):
    def stop(prompt):
        raise KeyboardInterrupt
    terminal()
    monkeypatch.setattr(builtins, "input", stop)
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: orders\n", encoding="utf-8")
    assert cli.main(["add", "genie", "orders", "--project", str(tmp_path)]) == 130
    assert "Stopped." in capsys.readouterr().err and [p.name for p in tmp_path.iterdir()] == ["databricks.yml"]


def test_ctrl_c_in_a_choice_stops_and_shows_the_cursor_again(terminal, monkeypatch, capsys):
    def stop():
        raise KeyboardInterrupt
    terminal()
    monkeypatch.setattr(ui, "read_key", stop)
    with pytest.raises(KeyboardInterrupt):
        ui.ask("Add staging?", "no", ["yes", "no"])
    assert capsys.readouterr().out.endswith("\x1b[?25h")


def test_more_choices_than_fit_on_a_row_are_typed(terminal):
    lines = terminal("25", "17")
    ui.say("above")
    assert ui.ask("Hour of the daily run (UTC, 0-23)", "6", [str(hour) for hour in range(24)]) == "17"
    assert [line.split()[-1] for line in lines()] == ["above", "17"]


def test_a_model_picked_by_number_shows_its_name(terminal):
    lines = terminal("2")
    ui.say("above")
    assert cli.choose("Chat model", ["model-a", "model-b"], "model-a", cli.check_model) == "model-b"
    assert [line.split()[-1] for line in lines()] == ["above", "model-b"]


@pytest.mark.skipif(sys.platform == "win32", reason="reads the keys of a macOS or Linux terminal")
def test_keys_of_a_unix_terminal(monkeypatch):
    import os
    import pty

    ours, theirs = pty.openpty()
    with os.fdopen(theirs, "r", closefd=False) as stream:
        monkeypatch.setattr(sys, "stdin", stream)
        # all at once, as when someone types faster than the screen is drawn
        os.write(ours, "y\x1b[C\x1bOD\u00e9\r".encode())
        assert [ui.read_key() for _ in range(6)] == ["y", "right", "left", "", "", "enter"]
