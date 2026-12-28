"""How dab-init looks: colours, symbols, wrapped text and questions.

In a log, a pipe or CI, and with NO_COLOR set, everything is plain text and nothing is wrapped. Text marks a command with
`backticks`: a terminal shows it in colour and never breaks it over two lines.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sys
import textwrap

LABEL_WIDTH = 36                                                 # where the answers start, so that they form a column
_CODES = {"bold": "1", "dim": "90", "red": "31", "green": "32", "yellow": "33", "cyan": "36"}
_SYMBOLS = "✓✗●○›─█╗╔╝╚═║"
LOGO = [
    "██████╗  █████╗ ██████╗         ██╗███╗   ██╗██╗████████╗",
    "██╔══██╗██╔══██╗██╔══██╗        ██║████╗  ██║██║╚══██╔══╝",
    "██║  ██║███████║██████╔╝ █████╗ ██║██╔██╗ ██║██║   ██║   ",
    "██║  ██║██╔══██║██╔══██╗ ╚════╝ ██║██║╚██╗██║██║   ██║   ",
    "██████╔╝██║  ██║██████╔╝        ██║██║ ╚████║██║   ██║   ",
    "╚═════╝ ╚═╝  ╚═╝╚═════╝         ╚═╝╚═╝  ╚═══╝╚═╝   ╚═╝   ",
]
_answered = 0                                                    # rows of the last folded answer, for reject()
_rejected = 0                                                    # rows of the reason below it, for the next answer


# -- the terminal --------------------------------------------------------------------------------------------------

def fancy(stream=None) -> bool:
    """True when the stream is a terminal that shows colours and symbols."""
    stream = stream or sys.stdout
    try:
        if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb" or not stream.isatty():
            return False
        _SYMBOLS.encode(stream.encoding or "ascii")
        return _ansi(stream)
    except (AttributeError, LookupError, OSError, ValueError):
        return False


def _ansi(stream) -> bool:
    """Colour codes work everywhere but in a Windows console that has them switched off: switch them on."""
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt

    console, mode = ctypes.windll.kernel32, ctypes.c_ulong()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    if not console.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(mode.value & 4 or console.SetConsoleMode(handle, mode.value | 4))      # 4: virtual terminal processing


def _keyboard() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def _width() -> int:
    return shutil.get_terminal_size().columns


def _paint(text: str, colour: str) -> str:
    return f"\x1b[{_CODES[colour]}m{text}\x1b[0m"


def _rows(length: int) -> int:
    return max(1, -(-length // _width()))


def _wrap(text: str, first: str = "", rest: str | None = None) -> list[str]:
    """The lines of one paragraph, at most 100 columns; a `command` stays in one piece."""
    rest = " " * len(first) if rest is None else rest
    glued = re.sub(r"`[^`]+`", lambda m: m[0].replace(" ", "\0"), text)
    lines = textwrap.wrap(glued, max(20, min(_width() - 1, 100)), initial_indent=first, subsequent_indent=rest,
                          break_long_words=False, break_on_hyphens=False)
    return lines or [first.rstrip()]


def whole(path) -> str:
    """A path for say(): not broken over two lines at its spaces."""
    return str(path).replace(" ", "\0")


def _commands(text: str) -> str:
    return re.sub(r"`([^`]+)`", lambda m: _paint(m[1], "cyan"), text)


# -- messages --------------------------------------------------------------------------------------------------------

def say(text: str = "", mark: str = "", colour: str = "", stream=None) -> None:
    """Print text, each line wrapped under its own start. ``mark`` goes in front of it, in a terminal only."""
    stream = stream or sys.stdout
    if fancy(stream):
        lines = []
        for line in text.split("\n"):
            indent = re.match(r"\s*(?:- |\d+\. )?", line)[0]
            if mark and line:
                first, *others = _wrap(line, f"{mark} ")
                lines += [first.replace(mark, _paint(mark, colour), 1), *others]
                mark = ""
            else:
                lines += _wrap(line[len(indent):], indent) if line.strip() else [""]
        text = _commands("\n".join(lines))
    print(text.replace("\0", " "), file=stream, flush=True)


def done(text: str) -> None:
    say(text, "✓", "green")


def note(text: str) -> None:
    say(text, "!", "yellow")


def error(text: str) -> None:
    if fancy(sys.stderr):
        text = text.removeprefix("Error: ")
    say(text, "✗", "red", sys.stderr)


def banner(description: str, version: str) -> None:
    """The name of the tool in the centre of the window, with what it does and its version below it."""
    if not fancy():
        print(f"\ndab-init {version}: {description}\n", flush=True)
        return
    width = _width()
    logo = LOGO if len(LOGO[0]) < width else ["dab-init"]

    def centre(text: str, colour: str) -> str:
        return " " * ((width - len(text)) // 2) + _paint(text, colour)

    lines = [centre(line, "cyan") for line in logo]
    print("\n" + "\n".join([*lines, "", centre(description, "bold"), centre(f"v{version}", "dim")]) + "\n", flush=True)


def heading(text: str) -> None:
    print("\n" + (_paint(text.rstrip(":"), "bold") if fancy() else text), flush=True)


def section(text: str) -> None:
    """The start of a group of questions."""
    if fancy():
        text = _paint(f"── {text} ", "cyan") + _paint("─" * max(0, min(_width() - 1, 72) - len(text) - 4), "dim")
    print("\n" + text, flush=True)


def step(command: str) -> None:
    """A command that dab-init runs now; its own output follows."""
    print("\n" + (_paint(f"› {command}", "cyan") if fancy() else f"==> {command}"), flush=True)


def commands(text: str) -> None:
    """The overview of commands: a title, "  command   what it does" lines and a last sentence."""
    if fancy():
        def line(found: re.Match) -> str:
            return "\n".join(_wrap(found[2], " " * len(found[1]))).replace(" " * len(found[1]), _paint(found[1], "cyan"), 1)
        text = re.sub(r"^(  dab-init .*?  +)(.*)$", line, text, flags=re.M)
        text = _commands(re.sub(r"^(.*):$", lambda m: _paint(m[1], "bold"), text, count=1, flags=re.M))
    print(text.replace("\0", " "), flush=True)


def block(text: str) -> None:
    """YAML, SQL or commands to copy: never wrapped, never changed."""
    print("\n".join(_paint(line, "cyan") if line else line for line in text.split("\n")) if fancy() else text, flush=True)


def steps(title: str, items: list[tuple[str, list[str]]]) -> None:
    """Numbered steps, each with the lines to copy under it."""
    heading(title)
    for number, (text, lines) in enumerate(items, 1):
        say(f"  {number}. {text}")
        for line in lines:
            block(f"       {line}")


FILE_MARKS = {"(replaced": ("~", "yellow"), "(its imports": ("~", "yellow"), "(already there": ("=", "dim"),
              "(moved": (">", "cyan"), "(deleted": ("-", "red")}


def files(paths: list[str]) -> None:
    """Files with what happens to them; no note after the name means a new file."""
    for path in paths:
        if fancy():
            name, bracket, rest = path.partition(" (")
            mark, colour = next((m for key, m in FILE_MARKS.items() if f"({rest}".startswith(key)), ("+", "green"))
            path = f"{_paint(mark, colour)} {name}" + (_paint(f" ({rest}", "dim") if bracket else "")
        print(f"  {path}", flush=True)


def pairs(items: list[tuple[str, str]]) -> None:
    """Names and values; in a terminal the values form a column."""
    width = max(len(name) for name, _ in items)
    for name, value in items:
        print(f"  {_paint(name.ljust(width), 'dim')}  {value}" if fancy() else f"  {name}: {value}", flush=True)


@contextlib.contextmanager
def waiting(text: str):
    """Shows text while something slow runs, and takes it away afterwards."""
    show = fancy() and len(text) < _width()
    if show:
        print(_paint(text, "dim"), end="", flush=True)
    try:
        yield
    finally:
        if show:
            print("\r\x1b[2K", end="", flush=True)


# -- questions -------------------------------------------------------------------------------------------------------

def ask(prompt: str, default: str, choices: list[str] | None = None) -> str:
    """Ask; Enter (or no terminal) takes the default. An ending in brackets is the hint of the question."""
    global _answered, _rejected
    above, _answered, _rejected = _rejected, 0, 0
    if fancy() and _keyboard():
        found = re.fullmatch(r"(.*?) \((.*)\)", prompt, re.S)
        label, hint = found.groups() if found else (prompt, "")
        if choices and len("   ".join(choices)) + 2 * len(choices) + 2 < _width():
            answer, below = _pick(label, hint, default, choices)
        else:
            answer, below = _type(label, hint, default)
        line = f"✓ {label.ljust(LABEL_WIDTH)}{answer}"
        if below is not None:                                    # fold the question to one line
            print(f"\x1b[{below + above}A\r\x1b[J", end="")
        print(_paint("✓", "green") + f" {label.ljust(LABEL_WIDTH)}" + _paint(answer, "cyan"), flush=True)
        _answered = _rows(len(line)) if len(line) % _width() else 0
        if choices and answer not in choices:
            reject(f"Choose one of: {', '.join(choices)}")
            return ask(prompt, default, choices)
        return answer
    hint = f" ({', '.join(choices)})" if choices else ""
    while True:
        try:
            answer = input(f"{prompt}{hint} [{default}]: ").strip()
        except EOFError:
            answer = ""
        answer = answer or default
        if not choices or answer in choices:
            return answer
        print(f"  Choose one of: {', '.join(choices)}")


def amend(prompt: str, answer: str) -> None:
    """Show what the last answer stands for, for example the name behind a number."""
    if fancy() and _answered:
        label = prompt.split(" (")[0]
        print(f"\x1b[{_answered}A\r\x1b[J" + _paint("✓", "green") + f" {label.ljust(LABEL_WIDTH)}" + _paint(answer, "cyan"), flush=True)


def reject(reason: str) -> None:
    """Say why the last answer cannot be used; in a terminal, in its place."""
    global _rejected
    if not fancy():
        print(f"  {reason}")
        return
    if _answered:
        print(f"\x1b[{_answered}A\r\x1b[J", end="")
    say(reason, "✗", "red")
    _rejected = len(_wrap(reason, "✗ "))


def _question(label: str, hint: str) -> int:
    """Print a question with its hint; returns how many rows it takes."""
    lines = _wrap(label, "? ")
    if hint and len(lines[-1]) + 2 + len(hint) < _width():
        shown = [*lines[:-1], f"{lines[-1]}  " + _paint(hint, "dim")]
        rows = len(lines)
    else:
        below = _wrap(hint, "  ") if hint else []
        shown, rows = [*lines, *(_paint(line, "dim") for line in below)], len(lines) + len(below)
    print("\n".join(shown).replace("\0", " ").replace("?", _paint("?", "cyan"), 1), flush=True)
    return rows


def _type(label: str, hint: str, default: str) -> tuple[str, int | None]:
    """The typed answer, and how many rows up the question starts (None: unknown, leave it on the screen)."""
    rows = _question(label, hint)
    before = f"  ({default}) › " if default else "  › "
    try:
        typed = input(_paint(before, "dim"))
    except EOFError:
        print()
        typed = ""
    length = len(before) + len(typed)
    return typed.strip() or default, None if length % _width() == 0 else rows + _rows(length)


def _pick(label: str, hint: str, default: str, choices: list[str]) -> tuple[str, int]:
    """The choice made with the arrow keys or by typing its first letters. It starts on the default."""
    at, typed = choices.index(default) if default in choices else 0, ""
    rows = _question(label, hint)
    print("\x1b[?25l", end="")                                   # hides the cursor
    try:
        while True:
            row = "   ".join(_paint(f"● {name}", "cyan") if n == at else _paint(f"○ {name}", "dim")
                             for n, name in enumerate(choices))
            print(f"\r\x1b[2K  {row}", end="", flush=True)
            key = read_key()
            if key == "enter":
                return choices[at], rows
            if key in ("left", "up", "right", "down"):
                at, typed = (at + (1 if key in ("right", "down") else -1)) % len(choices), ""
                continue
            for start in (typed + key, key) if key else ():
                match = next((n for n, name in enumerate(choices) if name.startswith(start)), None)
                if match is not None:
                    at, typed = match, start
                    break
    finally:
        print("\x1b[?25h", end="", flush=True)


def read_key() -> str:
    """One key press: enter, left, right, up, down, or the character."""
    if os.name == "nt":
        import msvcrt

        key = msvcrt.getwch()
        if key in ("\0", "\xe0"):                                # an arrow or function key sends two codes
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(msvcrt.getwch(), "")
    else:
        import select
        import termios
        import tty

        source = sys.stdin.fileno()
        before = termios.tcgetattr(source)
        try:
            tty.setcbreak(source, termios.TCSADRAIN)             # keeps what was typed ahead
            read = os.read(source, 1)
            if read == b"\x1b" and select.select([source], [], [], 0.05)[0]:
                read += os.read(source, 2)                       # an arrow key sends three codes
        finally:
            termios.tcsetattr(source, termios.TCSADRAIN, before)
        if len(read) > 1:
            return {b"A": "up", b"B": "down", b"C": "right", b"D": "left"}.get(read[2:], "")
        if not read:                                             # the input was closed: take what is there
            return "enter"
        key = read.decode("ascii", errors="ignore")
    if key == "\x03":
        raise KeyboardInterrupt
    return "enter" if key in ("\r", "\n") else key
