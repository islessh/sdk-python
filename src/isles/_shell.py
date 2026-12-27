from __future__ import annotations

import re
from typing import Any, Protocol, TypeAlias

# A leading - is left out: [[ reads an unquoted -n as an operator.
_PLAIN = re.compile(r"[A-Za-z0-9_/:.@%+][A-Za-z0-9_/:.@%+-]*")
# Unquoted, the shell reads these as syntax.
_RESERVED = frozenset(
    [
        "case",
        "coproc",
        "do",
        "done",
        "elif",
        "else",
        "esac",
        "fi",
        "for",
        "function",
        "if",
        "in",
        "select",
        "then",
        "time",
        "until",
        "while",
    ]
)
_NAME = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
# Before = or [, a plain word would name the variable to assign, and before < or > the descriptor to redirect.
_ASSIGNED = re.compile(r"[A-Za-z0-9_]*(\+?=|\[)|[0-9]*[<>]")
_SURROGATE = re.compile("[\ud800-\udfff]")
_IN_DOUBLE_QUOTES = re.compile(r'[\\"$`]')


class Raw:
    """Shell text that `run` inserts into a command without quoting. Create it with `raw()`."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"raw({self.text!r})"


def raw(text: str) -> Raw:
    """Mark shell text, such as a wildcard or a pipe, so that a template string inserts it without quoting.

    For example, `box.run(t"ls {raw('*.log')}")`. Never pass it user input, because the shell runs whatever is
    in it.
    """
    return Raw(text)


def _text(value: object) -> str:
    if value is None:
        raise TypeError("None is not a shell word: pass a string")
    try:
        text = value.decode() if isinstance(value, (bytes, bytearray)) else str(value)
    except UnicodeDecodeError:
        raise ValueError("a shell word must be valid UTF-8") from None
    if "\0" in text:
        raise ValueError("a shell word cannot contain a NUL character")
    # A lone surrogate has no UTF-8 form.
    if _SURROGATE.search(text):
        raise ValueError("a shell word cannot contain half of a surrogate pair")
    return text


def _in_quotes(text: str) -> str:
    # A quote is written '"'"' and not '\'': bash misreads the backslash in an array inside $(...).
    return text.replace("'", "'\"'\"'")


def _quoted(text: str) -> str:
    return "'" + _in_quotes(text) + "'"


def quote(value: object) -> str:
    """Quote a value so that a POSIX shell reads it as exactly one word. Use it for values you insert into a
    `box.sh()` script.

    A `Raw` value is returned unchanged.
    """
    if isinstance(value, Raw):
        return value.text
    text = _text(value)
    if _PLAIN.fullmatch(text) and text not in _RESERVED:
        return text
    return _quoted(text)


class Interpolation(Protocol):
    @property
    def value(self) -> object: ...
    @property
    def conversion(self) -> str | None: ...
    @property
    def format_spec(self) -> str: ...


class Template(Protocol):
    """A Python 3.14 template string, `t"..."`."""

    @property
    def strings(self) -> tuple[str, ...]: ...
    @property
    def interpolations(self) -> tuple[Interpolation, ...]: ...


Argv: TypeAlias = list[str] | tuple[str, ...]
"""A program and its arguments, run without a shell."""


def is_template(value: object) -> bool:
    return hasattr(value, "strings") and hasattr(value, "interpolations") and not isinstance(value, (str, list, tuple))


class _Scanner:
    """Follows the quoting of a shell script as it is built, to tell how a value must be escaped where it lands.

    It follows quotes, backslashes, comments, command substitutions and arithmetic. After anything it
    cannot follow, such as a here-document, it refuses every value: a wrong guess would let one run as code.
    """

    def __init__(self) -> None:
        # A $( in double quotes opens a level with its own quoting and count of open parentheses.
        # The quote is "", ', " or, for a comment, #.
        self._quotes = [""]
        self._depth = [0]
        # The last four characters, with x in place of an escaped one.
        self._seen = ""
        self._escaped = False
        self._backticks = False
        # Open ${ in double quotes, and outside quotes.
        self._braces = 0
        self._expansions = 0
        # Open [ after a name: an array subscript, which the shell evaluates as arithmetic.
        self._subscripts = 0
        # Inside (( ... )), as (level, depth): it ends when the level or its count of parentheses falls back to these.
        self._arithmetic: tuple[int, int] | None = None
        # Inside =( ... ), an array. bash skips to the next line at an operator in one, even if that line is
        # inside a quoted value, and inside $(...) it reads a backslash in one as text.
        self._array: tuple[int, int] | None = None
        # The text ends in a variable's name, as in $HOME, or a ~ prefix, as in ~user, which a value must not continue.
        self._named = False
        self._tilde = False
        self._lost = ""

    def feed(self, text: str) -> None:
        for char in text:
            quote, last = self._quotes[-1], self._seen[-1:]
            self._seen = self._seen[-3:] + char
            literal = self._escaped or quote == "'" or quote == "#"
            if self._escaped:
                self._escaped = False
                self._seen = self._seen[:-1] + "x"
            elif quote == "'":
                if char == "'":
                    self._quotes[-1] = ""
            elif quote == "#":
                if char == "\n":
                    self._quotes[-1] = ""
            elif char == "\\":
                self._escaped = True
                if self._backticks:
                    self._lost = "a backslash inside backticks"
                elif self._array and not quote:
                    self._lost = "a backslash inside =(...)"
            elif char == "$" and last == "$":
                self._seen = self._seen[:-1] + "x"
            elif char == "`":
                self._backticks = not self._backticks
                if quote:
                    self._lost = "backticks inside double quotes"
            elif char == "[" and last == "$":
                self._lost = "$[...] arithmetic"
            elif quote == '"':
                if char == '"':
                    self._quotes[-1] = ""
                    if self._braces:
                        self._lost = "a quote inside ${...} inside double quotes"
                elif char == "(" and last == "$":
                    self._quotes.append("")
                    self._depth.append(0)
                elif char == "{" and last == "$":
                    self._braces += 1
                elif char == "}" and self._braces:
                    self._braces -= 1
                    if last == ":":
                        self._lost = "a ${...} that ends in :"
            elif char in "'\"":
                self._quotes[-1] = char
                if char == "'" and last == "$":
                    self._lost = "$'...' quoting"
            elif char == "#" and (not last or last in " \t\n;&|()"):
                self._quotes[-1] = "#"
            elif self._array and (
                char in ";|&<>()"
                if self._subscripts
                else self._depth[-1] == self._array[1] + 1 and char in ";|&<>(" and not (char == "(" and last == "$")
            ):
                self._lost = "an operator inside =(...)"
            elif char == "<" and last == "<":
                # In arithmetic it shifts bits.
                if not self._arithmetic:
                    self._lost = "a here-document"
            elif char == "(":
                if last == "(" and not self._arithmetic:
                    self._arithmetic = (len(self._quotes), self._depth[-1] - 1)
                if last == "=" and not self._array:
                    self._array = (len(self._quotes), self._depth[-1])
                self._depth[-1] += 1
            elif char == ")":
                if self._depth[-1]:
                    self._depth[-1] -= 1
                elif len(self._quotes) > 1:
                    self._quotes.pop()
                    self._depth.pop()
            elif char == "[":
                if self._subscripts or last in _NAME or (self._array and last and last in " \t\n("):
                    self._subscripts += 1
            elif char == "]":
                if self._subscripts:
                    self._subscripts -= 1
            elif char == "{" and last == "$":
                self._expansions += 1
            elif char == "}":
                if self._expansions:
                    self._expansions -= 1
                if last == ":":
                    self._lost = "a ${...} that ends in :"
            elif len(self._quotes) > 1 and self._seen == "case":
                # A case pattern ends with an unmatched parenthesis.
                self._lost = "case inside $(...) inside double quotes"
            self._named = not literal and char in _NAME and (last == "$" or self._named)
            self._tilde = not literal and quote == "" and (char == "~" or (self._tilde and char not in " \t\n/;|&()<>"))
            if self._closed(self._arithmetic):
                self._arithmetic = None
            if self._closed(self._array):
                self._array = None

    def _closed(self, opened: tuple[int, int] | None) -> bool:
        if opened is None:
            return False
        level = len(self._quotes)
        return level < opened[0] or (level == opened[0] and self._depth[-1] <= opened[1])

    def place(self) -> str:
        """Return the quote a value here is inside, or "" for none. Raises ValueError where no escaping is safe."""
        quote = self._quotes[-1]
        if self._lost:
            where = f"after {self._lost} in a shell script"
        elif quote == "#":
            where = "inside a comment in a shell script"
        elif self._backticks:
            where = "inside backticks in a shell script. Use $(...) instead"
        elif self._arithmetic:
            where = "inside ((...)) arithmetic in a shell script"
        elif self._subscripts:
            where = "inside [...] after a name in a shell script"
        elif self._braces:
            where = "inside ${...} inside double quotes in a shell script"
        elif self._expansions:
            where = "inside ${...} in a shell script"
        elif self._escaped:
            where = "after a backslash in a shell script"
        elif quote != "'" and self._seen.endswith("$"):
            where = "after $ in a shell script"
        else:
            return quote
        raise ValueError(f"a value cannot go {where}")

    @property
    def named(self) -> bool:
        """True if a plain word here could continue a variable's name or a ~ prefix."""
        return self._named or self._tilde or (self._quotes[-1] == "" and self._seen.endswith("}"))


def _word(part: Interpolation, place: str, named: bool) -> str:
    """`named` is true where a plain word would read as part of a variable's name."""
    value: Any = part.value
    if isinstance(value, (list, tuple)) and not part.conversion and not part.format_spec:
        if place:
            raise ValueError("a list cannot go inside quotes in a shell script")
        return " ".join(
            _quoted(_text(item)) if named and index == 0 else quote(item) for index, item in enumerate(value)
        )
    if part.conversion == "r":
        value = repr(value)
    elif part.conversion == "s":
        value = str(value)
    elif part.conversion == "a":
        value = ascii(value)
    if part.format_spec:
        value = format(value, part.format_spec)
    if place == "'":
        return _in_quotes(_text(value))
    if place == '"':
        # Closing and opening the quotes again ends the name.
        return ('""' if named else "") + _IN_DOUBLE_QUOTES.sub(r"\\\g<0>", _text(value))
    return _quoted(_text(value)) if named else quote(value)


def script(template: Template) -> str:
    """Build a shell script from a template string. The shell reads each interpolated value as text, never as syntax.

    A value outside quotes becomes one quoted word, and a list or tuple one word per item. A value
    inside quotes is escaped for them. A `Raw` value goes in as it is. Raises ValueError where no
    escaping is safe: after a backslash or `$`, inside backticks, a comment, `${...}`, arithmetic or an
    array subscript, and after a here-document.
    """
    scanner = _Scanner()
    out = template.strings[0]
    scanner.feed(out)
    for part, text in zip(template.interpolations, template.strings[1:], strict=True):
        value = part.value
        if isinstance(value, Raw) and not part.conversion and not part.format_spec:
            word = value.text
            scanner.feed(word)
        else:
            place = scanner.place()
            word = _word(part, place, scanner.named or (not place and _ASSIGNED.match(text) is not None))
            if word:
                scanner.feed("x")
        out += word + text
        scanner.feed(text)
    return out
