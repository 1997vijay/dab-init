"""A small YAML reader for databricks.yml and resource files.

dab-init uses only the Python standard library, which has no YAML parser. This reads the YAML that bundle
files use: block mappings and sequences, flow [..] and {..}, plain, quoted and block (| >) scalars, comments,
anchors, aliases and `<<` merges, a byte order mark and `---`. Scalars resolve as in YAML 1.2 (the Databricks
CLI's reading): true/false, null/~, decimal integers, floats; everything else is a string. Anything else raises
YamlError with a line number, and callers fall back to asking.
"""

from __future__ import annotations

import re
from typing import Any

_INT = re.compile(r"[-+]?(0|[1-9][0-9]*)$")
_FLOAT = re.compile(r"[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?$")
_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
            "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0"}


class YamlError(ValueError):
    """The text is not YAML this reader understands."""

    def __init__(self, message: str, line: int | None = None):
        self.line = line
        super().__init__(f"line {line}: {message}" if line else message)


def load(text: str) -> Any:
    """Parse one YAML document (the first, if there are several)."""
    return _Parser(text).parse()


def resolve(plain: str) -> Any:
    """The value of a plain (unquoted) scalar."""
    if plain in ("", "~", "null", "Null", "NULL"):
        return None
    if plain in ("true", "True", "TRUE"):
        return True
    if plain in ("false", "False", "FALSE"):
        return False
    if _INT.match(plain):
        return int(plain)
    if _FLOAT.match(plain):
        return float(plain)
    return plain


def _strip_comment(s: str) -> str:
    """Drop a trailing # comment; quotes that start a value protect a # inside them."""
    quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if quote == "'":
            if c == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    i += 1
                else:
                    quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
        elif c in "'\"":
            before = s[:i].rstrip()
            if not before or before[-1] in "[{,-?" or (before[-1] == ":" and s[i - 1] in " \t"):
                quote = c
        i += 1
    return s.rstrip()


class _Parser:
    def __init__(self, text: str):
        lines = text.lstrip("﻿").splitlines()
        started = False
        for n, line in enumerate(lines):
            if re.match(r"(---|\.\.\.)(\s|$)", line):
                if started or line.startswith("..."):
                    lines = lines[:n]
                    break
                lines[n] = ""
            elif line.strip() and not line.lstrip().startswith("#"):
                started = True
        self.lines = lines
        self.anchors: dict[str, Any] = {}

    # -- lines ---------------------------------------------------------------------------------------------

    def _next(self, i: int) -> int:
        """Index of the next line with content (not blank, not only a comment)."""
        while i < len(self.lines):
            stripped = self.lines[i].strip()
            if stripped and not stripped.startswith("#"):
                return i
            i += 1
        return i

    def _indent(self, i: int) -> int:
        line = self.lines[i]
        width = len(line) - len(line.lstrip(" "))
        if line[width:width + 1] == "\t":
            raise YamlError("a tab is used for indentation; use spaces", i + 1)
        return width

    def _content(self, i: int) -> str:
        return _strip_comment(self.lines[i][self._indent(i):])

    def _is_dash(self, i: int) -> bool:
        content = self._content(i)
        return content == "-" or content.startswith("- ")

    # -- structure -----------------------------------------------------------------------------------------

    def parse(self) -> Any:
        i = self._next(0)
        if i >= len(self.lines):
            return None
        value, i = self._node(i, self._indent(i), -1)
        i = self._next(i)
        if i < len(self.lines):
            raise YamlError("unexpected content (check the indentation)", i + 1)
        return value

    def _node(self, i: int, indent: int, parent: int) -> tuple[Any, int]:
        content = self._content(i)
        if content == "-" or content.startswith("- "):
            return self._sequence(i, indent)
        if self._split_key(content, i) is not None:
            return self._mapping(i, indent)
        return self._inline(content, i, parent)

    def _sequence(self, i: int, indent: int) -> tuple[list, int]:
        items: list = []
        while True:
            i = self._next(i)
            if i >= len(self.lines) or self._indent(i) < indent:
                break
            if self._indent(i) > indent:
                raise YamlError("unexpected indentation in a list", i + 1)
            content = self._content(i)
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].lstrip(" ")
            if not rest:
                j = self._next(i + 1)
                if j < len(self.lines) and self._indent(j) > indent:
                    value, i = self._node(j, self._indent(j), indent)
                else:
                    value, i = None, i + 1
            else:
                item_indent = indent + len(content) - len(rest)
                self.lines[i] = " " * item_indent + rest
                value, i = self._node(i, item_indent, indent)
            items.append(value)
        return items, i

    def _mapping(self, i: int, indent: int) -> tuple[dict, int]:
        explicit: dict = {}
        merged: dict = {}
        while True:
            i = self._next(i)
            if i >= len(self.lines) or self._indent(i) < indent:
                break
            if self._indent(i) > indent:
                raise YamlError("unexpected indentation", i + 1)
            content = self._content(i)
            split = self._split_key(content, i)
            if split is None:
                if content == "-" or content.startswith("- "):
                    raise YamlError("a list item where a 'key: value' was expected", i + 1)
                raise YamlError(f"expected 'key: value', found {content[:40]!r}", i + 1)
            key, rest = split
            if rest:
                value, i = self._inline(rest, i, indent)
            else:
                value, i = self._block_value(i, indent)
            if key == "<<":
                for source in value if isinstance(value, list) else [value]:
                    if not isinstance(source, dict):
                        raise YamlError("<< merges a mapping", i)
                    merged.update({k: v for k, v in source.items() if k not in merged})
            else:
                explicit[key] = value
        return {**merged, **explicit}, i

    def _block_value(self, i: int, indent: int) -> tuple[Any, int]:
        """The value of `key:` with nothing after the colon: the indented block below, or null."""
        j = self._next(i + 1)
        if j < len(self.lines) and (self._indent(j) > indent or (self._indent(j) == indent and self._is_dash(j))):
            return self._node(j, self._indent(j), indent)
        return None, i + 1

    def _split_key(self, content: str, i: int) -> tuple[Any, str] | None:
        if content[:1] in ('"', "'"):
            try:
                key, end = _quoted_token(content, 0)
            except YamlError:
                return None
            rest = content[end:].lstrip(" ")
            if rest == ":" or rest.startswith(": "):
                return key, rest[1:].strip()
            return None
        if content[:1] in "[{|>&*!%@`" or content.startswith("- ") or content in ("-", "?") or \
                content.startswith("? "):
            return None
        for m in re.finditer(r":(\s|$)", content):
            return resolve(content[:m.start()].rstrip()), content[m.end():].strip()
        return None

    # -- values on a line ----------------------------------------------------------------------------------

    def _inline(self, rest: str, i: int, parent: int) -> tuple[Any, int]:
        anchor = None
        if rest.startswith("&"):
            m = re.match(r"&(\S+)\s*", rest)
            anchor, rest = m.group(1), rest[m.end():]
        if rest.startswith("!"):
            rest = re.sub(r"^!\S*\s*", "", rest)
        if not rest:
            value, nxt = self._block_value(i, parent) if parent >= 0 else (None, i + 1)
        elif rest.startswith("*"):
            name = rest[1:].strip()
            if name not in self.anchors:
                raise YamlError(f"unknown alias *{name}", i + 1)
            value, nxt = self.anchors[name], i + 1
        elif rest[0] in "|>":
            value, nxt = self._block_scalar(rest, i, parent)
        elif rest[0] in "[{":
            value, nxt = self._flow(rest, i)
        elif rest[0] in "\"'":
            value, nxt = self._quoted(rest, i, parent)
        else:
            value, nxt = self._plain(rest, i, parent)
        if anchor:
            self.anchors[anchor] = value
        return value, nxt

    def _plain(self, rest: str, i: int, parent: int) -> tuple[Any, int]:
        parts = [rest]
        j = i + 1
        blanks = 0
        while j < len(self.lines):
            line = self.lines[j]
            stripped = line.strip()
            if not stripped:
                blanks += 1
            elif stripped.startswith("#") or self._indent(j) <= parent:
                break
            elif self._split_key(_strip_comment(stripped), j) is not None:
                raise YamlError("a 'key: value' is indented under a value (check the indentation)", j + 1)
            else:
                parts.append("\n" * blanks if blanks else " ")
                parts.append(_strip_comment(stripped))
                blanks = 0
                i = j
            j += 1
        if len(parts) == 1:
            return resolve(rest), i + 1
        return "".join(parts), i + 1

    def _quoted(self, rest: str, i: int, parent: int) -> tuple[Any, int]:
        text = rest
        j = i
        while True:
            try:
                value, end = _quoted_token(text, 0)
                break
            except YamlError:
                j += 1
                if j >= len(self.lines) or (self.lines[j].strip() and self._indent(j) <= parent):
                    raise YamlError("a quoted string is not closed", i + 1) from None
                line = self.lines[j].strip()
                text = text + (" " + line if line else "\n")
        if _strip_comment(text[end:]).strip():
            raise YamlError(f"unexpected text after a quoted string: {text[end:].strip()[:30]!r}", j + 1)
        return value, j + 1

    def _block_scalar(self, header: str, i: int, parent: int) -> tuple[str, int]:
        m = re.match(r"([|>])([-+]?)([1-9]?)([-+]?)\s*$", header)
        if not m:
            raise YamlError(f"bad block scalar header {header!r}", i + 1)
        style, chomp, explicit = m.group(1), m.group(2) or m.group(4), m.group(3)
        base = max(parent, 0)
        content_indent = base + int(explicit) if explicit else None
        lines: list[str] = []
        j = i + 1
        while j < len(self.lines):
            line = self.lines[j]
            if not line.strip():
                lines.append("")
                j += 1
                continue
            width = len(line) - len(line.lstrip(" "))
            if content_indent is None:
                if width <= parent:
                    break
                content_indent = width
            if width < content_indent:
                break
            lines.append(line[content_indent:])
            j += 1
        trailing = 0
        while lines and lines[-1] == "":
            lines.pop()
            trailing += 1
        body = "\n".join(lines) if style == "|" else _fold(lines)
        if not body:
            return ("\n" * trailing if chomp == "+" else ""), j
        if chomp == "-":
            return body, j
        if chomp == "+":
            return body + "\n" * (trailing + 1), j
        return body + "\n", j

    def _flow(self, rest: str, i: int) -> tuple[Any, int]:
        text = rest
        j = i
        while not _balanced(text):
            j += 1
            if j >= len(self.lines):
                raise YamlError("a [ or { is not closed", i + 1)
            text += " " + _strip_comment(self.lines[j].strip())
        value, end = _FlowReader(text, self.anchors, i + 1).node(0)
        if text[end:].strip():
            raise YamlError(f"unexpected text after {text[:end].strip()[-20:]!r}", j + 1)
        return value, j + 1


def _fold(lines: list[str]) -> str:
    out = ""
    for k, line in enumerate(lines):
        if k == 0:
            out = line
            continue
        prev = lines[k - 1]
        if line == "":
            out += "\n"
        elif prev == "":
            out += line
        elif line[:1] in " \t" or prev[:1] in " \t":
            out += "\n" + line
        else:
            out += " " + line
    return out


def _quoted_token(s: str, pos: int) -> tuple[str, int]:
    """The string of the quoted scalar starting at s[pos], and the index after its closing quote."""
    quote = s[pos]
    out: list[str] = []
    i = pos + 1
    while i < len(s):
        c = s[i]
        if quote == "'":
            if c == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), i + 1
            out.append(c)
        else:
            if c == '"':
                return "".join(out), i + 1
            if c == "\\" and i + 1 < len(s):
                e = s[i + 1]
                if e in _ESCAPES:
                    out.append(_ESCAPES[e])
                    i += 2
                    continue
                size = {"x": 2, "u": 4, "U": 8}.get(e)
                if size and re.fullmatch(r"[0-9A-Fa-f]+", s[i + 2:i + 2 + size] or "-"):
                    out.append(chr(int(s[i + 2:i + 2 + size], 16)))
                    i += 2 + size
                    continue
                raise YamlError(f"unknown escape \\{e}")
            out.append(c)
        i += 1
    raise YamlError("a quoted string is not closed")


def _balanced(text: str) -> bool:
    depth = 0
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 1
            elif c == quote:
                if quote == "'" and text[i + 1:i + 2] == "'":
                    i += 1
                else:
                    quote = None
        elif c in "'\"" and (i == 0 or text[i - 1] in "[{, :"):
            quote = c
        elif c == "$" and text[i + 1:i + 2] == "{":
            end = text.find("}", i)
            i = end if end > 0 else i
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        i += 1
    return depth <= 0 and quote is None


class _FlowReader:
    def __init__(self, text: str, anchors: dict, line: int):
        self.s, self.anchors, self.line = text, anchors, line

    def _ws(self, pos: int) -> int:
        while pos < len(self.s) and self.s[pos] in " \t":
            pos += 1
        return pos

    def _error(self, message: str) -> YamlError:
        return YamlError(message, self.line)

    def node(self, pos: int, stops: str = ",]}") -> tuple[Any, int]:
        pos = self._ws(pos)
        if pos >= len(self.s):
            raise self._error("a [ or { is not closed")
        c = self.s[pos]
        if c == "[":
            return self._sequence(pos + 1)
        if c == "{":
            return self._mapping(pos + 1)
        if c in "\"'":
            try:
                return _quoted_token(self.s, pos)
            except YamlError as exc:
                raise self._error(str(exc)) from None
        return self._plain(pos, stops)

    def _sequence(self, pos: int) -> tuple[list, int]:
        items: list = []
        while True:
            pos = self._ws(pos)
            if pos >= len(self.s):
                raise self._error("a [ is not closed")
            if self.s[pos] == "]":
                return items, pos + 1
            value, pos = self.node(pos)
            items.append(value)
            pos = self._ws(pos)
            if pos < len(self.s) and self.s[pos] == ",":
                pos += 1
            elif pos >= len(self.s) or self.s[pos] != "]":
                raise self._error("expected , or ] in a list")

    def _mapping(self, pos: int) -> tuple[dict, int]:
        out: dict = {}
        while True:
            pos = self._ws(pos)
            if pos >= len(self.s):
                raise self._error("a { is not closed")
            if self.s[pos] == "}":
                return out, pos + 1
            key, pos = self.node(pos, stops=",}:")
            pos = self._ws(pos)
            value = None
            if pos < len(self.s) and self.s[pos] == ":":
                value, pos = self.node(pos + 1, stops=",}")
            out[key] = value
            pos = self._ws(pos)
            if pos < len(self.s) and self.s[pos] == ",":
                pos += 1
            elif pos >= len(self.s) or self.s[pos] != "}":
                raise self._error("expected , or } in a mapping")

    def _plain(self, pos: int, stops: str) -> tuple[Any, int]:
        start = pos
        while pos < len(self.s):
            c = self.s[pos]
            if c == "$" and self.s[pos + 1:pos + 2] == "{":       # ${var.x}: keep its braces
                end = self.s.find("}", pos)
                pos = end + 1 if end > 0 else pos + 1
                continue
            if c == ":" and ":" in stops and (pos + 1 >= len(self.s) or self.s[pos + 1] in " ,}]"):
                break
            if c in stops and c != ":":
                break
            pos += 1
        token = self.s[start:pos].strip()
        if token.startswith("*"):
            if token[1:] not in self.anchors:
                raise self._error(f"unknown alias {token}")
            return self.anchors[token[1:]], pos
        return resolve(token), pos
