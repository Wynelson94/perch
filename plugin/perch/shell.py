"""Reads a command the way a shell would, without running anything: which programs it starts, and
with which words. A "$" in a word stands for something that only the shell can fill in."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

Place = tuple[int, ...]  # the subshells around a command, from the outside in

_RESERVED = ("if", "then", "elif", "else", "while", "until", "do", "!", "coproc")
_ASSIGNMENT = re.compile(r"\w+(\[[^\]]*\])?\+?=")
_REDIRECT = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||[<>]")
_OPERATOR = re.compile(r"&&|\|\||\|&|;;|[;&|]")
_numbers = itertools.count(1)


class Unreadable(Exception):
    """A quote or a bracket stays open, or a bracket seems to close in the middle of an if."""


@dataclass
class Command:
    place: Place
    words: list[str] = field(default_factory=list)  # the program first
    names: dict[str, str] = field(default_factory=dict)  # or what it is: NAME=plain text
    stdin: str | None = None  # text for it that stands in the command itself
    certain: bool = True  # not inside an if, a loop or a function
    before: str = ""  # the sign between it and the one before
    then: str = ""  # the sign between it and the next one

    @property
    def piped(self) -> bool:
        """Whether it reads what another program writes."""
        return self.before in ("|", "|&")


def commands(text: str, shell: str) -> list[Command]:
    reader = (_PowerShell if shell == "PowerShell" else _Bash)(text)
    reader.script()
    return reader.found


class _Line:
    """The command that is being read right now."""

    def __init__(self, reader: _Bash, place: Place) -> None:
        self.reader, self.command = reader, Command(place)
        self.word: str | None = None
        self.quoted = False
        self.role = ""  # a sign like > makes the next word a file, not a word of the command
        self.depth = 0  # of ifs, loops and braces

    def add(self, text: str, quoted: bool = False) -> None:
        self.word = (self.word or "") + text
        self.quoted = self.quoted or quoted

    def close_word(self) -> None:
        word, quoted, role = self.word, self.quoted, self.role
        if word is None:
            return
        self.word, self.quoted, self.role = None, False, ""
        if role in ("<<", "<<-"):
            self.reader.promised.append((self.command, word, quoted, role == "<<-"))
        elif role == "<<<":
            self.command.stdin = word
        elif not role and word in ("{", "}") and not quoted:
            self.close(word)
        elif not role:
            self.command.words.append(word)

    def close(self, sign: str) -> None:
        self.close_word()
        self.role = ""
        command, words = self.command, self.command.words
        command.then, given = sign, []
        while words and (words[0] in _RESERVED or _ASSIGNMENT.match(words[0])):
            self.depth += words[0] in self.reader.blocks
            given.append(words.pop(0))
        first = words[0] if words else ""
        self.depth += (first in self.reader.blocks) - (first in ("fi", "done", "esac"))
        command.certain = not self.depth
        self.depth += (sign == "{") - (sign == "}")
        if not words:
            pairs = [word.partition("=") for word in given if "$" not in word]
            command.names = {name: text for name, eq, text in pairs if eq and name.isidentifier()}
        if words[1:2] == ["="] and words[0][0] == "$":  # PowerShell's way to assign
            del words[:2]
        if words or command.names:
            self.reader.found.append(command)
        elif sign == "&" and self.reader.found:  # as in { one; } &
            self.reader.found[-1].then = sign
        self.command = Command(command.place, before=sign)


class _Bash:
    escape, single, double, spaces, breaks = "\\", "'", '"', "", ""
    blocks: tuple[str, ...] = ("if", "while", "until", "for", "case", "select")
    plain = re.compile(r"""[^\s'"\\$`#;&|()<>]+""")
    within_quotes = re.compile(r"""[^"\\$`]+""")

    def __init__(self, text: str) -> None:
        self.text, self.at = text, 0
        self.found: list[Command] = []
        self.promised: list[tuple[Command, str, bool, bool]] = []  # here-documents still to come

    def script(self, end: str = "", place: Place = (), sums: bool = False) -> None:
        """Commands up to `end`. In sums, < and > are not about files."""
        line = _Line(self, place)
        while True:
            ch, plain = self.text[self.at : self.at + 1], self.plain.match(self.text, self.at)
            if not ch and end:
                raise Unreadable
            if ch == end:
                self.at += 1
                line.close("")
                if end and line.depth:
                    raise Unreadable
                return
            if plain:
                line.add(plain[0])
                self.at = plain.end()
            elif ch == "\n":
                line.close(ch)
                self.at += 1
                self.here_documents(place)
            elif ch.isspace() or ch in self.spaces:
                line.close_word()
                self.at += 1
            elif ch == self.escape:
                if self.text[self.at + 1 : self.at + 2] != "\n":
                    line.add(self.text[self.at + 1 : self.at + 2], True)
                self.at += 2
            elif ch in self.single:
                line.add(self.single_quotes(), True)
            elif ch in self.double:
                self.at += 1
                line.add(self.double_quotes(self.double, place), True)
            elif ch in "$`@":
                line.add(self.special(place))
            elif ch == "#" and line.word is None and not sums:
                self.at = self.line_end()
            elif ch == "#" or (sums and ch in "<>"):
                line.add(ch)
                self.at += 1
            elif ch in "<>":
                self.redirect(line, place)
            elif ch in self.breaks or ch in "()":
                line.close(ch)
                self.at += 1
                if ch == "(":
                    self.inside(place, sums or self.text.startswith("(", self.at))
            elif self.text.startswith("&>", self.at):
                self.at += 1
            else:
                sign = _OPERATOR.match(self.text, self.at)
                line.close(sign[0] if sign else ch)
                self.at += len(sign[0]) if sign else 1

    def inside(self, place: Place, sums: bool = False) -> None:
        self.script(")", (*place, next(_numbers)), sums)

    def line_end(self) -> int:
        end = self.text.find("\n", self.at)
        return end if end >= 0 else len(self.text)

    def single_quotes(self) -> str:
        end = self.text.find("'", self.at + 1)
        if end < 0:
            raise Unreadable
        start, self.at = self.at + 1, end + 1
        return self.text[start:end]

    def double_quotes(self, end: str, place: Place) -> str:
        """Text in which the shell still fills things in, up to one of the characters in `end`."""
        parts: list[str] = []
        while True:
            ch = self.text[self.at : self.at + 1]
            plain = self.within_quotes.match(self.text, self.at)
            if not ch and end:
                raise Unreadable
            if ch in end:
                self.at += 1
                return "".join(parts)
            if plain:
                parts.append(plain[0])
                self.at = plain.end()
            elif ch == self.escape:
                following = self.text[self.at + 1 : self.at + 2]
                parts.append(following if following in f'"$`{self.escape}' else ch + following)
                self.at += 2
            elif ch in "$`":
                parts.append(self.special(place, False))
            else:
                parts.append(ch)
                self.at += 1

    def special(self, place: Place, outside: bool = True) -> str:
        """$(commands), $((sums)), `commands`, $'text', or the $ of a name."""
        if self.text.startswith("$(", self.at):
            self.at += 2
            self.inside(place, self.text.startswith("(", self.at))
            return "$"
        body = re.compile(r"`((?:[^`\\]|\\.)*)`", re.S).match(self.text, self.at)
        text = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S).match(self.text, self.at)
        if body:
            self.at = body.end()
            self.also(re.sub(r"\\([`$\\])", r"\1", body[1]), place)
            return "$"
        if text and outside:
            self.at = text.end()
            return re.sub(r"\\(['\"\\])", r"\1", text[1])
        ch = self.text[self.at]
        if ch == "`" or (outside and self.text.startswith("$'", self.at)):
            raise Unreadable
        self.at += 1
        return ch

    def also(self, text: str, place: Place) -> None:
        """Commands in a text that was taken out of this one."""
        inner = type(self)(text)
        inner.script(place=(*place, next(_numbers)))
        self.found += inner.found

    def redirect(self, line: _Line, place: Place) -> None:
        if self.text.startswith(("<(", ">("), self.at):
            self.at += 2
            self.inside(place)
            return line.add("$")
        sign = _REDIRECT.match(self.text, self.at)
        assert sign
        if (line.word or "").isdigit():  # the 2 of 2>
            line.word = None
        line.close_word()
        line.role = sign[0]
        self.at = sign.end()

    def here_documents(self, place: Place) -> None:
        for command, name, quoted, tabs in self.promised:
            body = ""
            while self.at < len(self.text):
                end = self.line_end()
                row, self.at = self.text[self.at : end], end + 1
                if (row.lstrip("\t") if tabs else row) == name:
                    break
                body += row + "\n"
            command.stdin = body
            if not quoted:
                self.filled_in(body, place)
        self.promised = []

    def filled_in(self, text: str, place: Place) -> None:
        """The $(commands) in a text that the shell reads as if it stood in double quotes."""
        inner = type(self)(text)
        inner.double_quotes("", place)
        self.found += inner.found


class _PowerShell(_Bash):
    escape, spaces, breaks, blocks = "`", ",", "{}", ()
    single, double = "'\u2018\u2019\u201a\u201b", '"\u201c\u201d\u201e'
    plain = re.compile("[^\\s'\"\u2018-\u201e`$#;&|()<>{},@]+")
    within_quotes = re.compile('[^"\u201c-\u201e`$]+')
    in_single_quotes = re.compile(
        f"[{single}]((?:[^{single}]|[{single}]{{2}})*)[{single}](?![{single}])"
    )
    in_two_lines = re.compile(r"@(['\"])[ \t]*\r?\n(.*?)\r?\n\1@", re.S)

    def single_quotes(self) -> str:
        text = self.in_single_quotes.match(self.text, self.at)
        if not text:
            raise Unreadable
        self.at = text.end()
        return re.sub(f"([{self.single}])[{self.single}]", r"\1", text[1])

    def special(self, place: Place, outside: bool = True) -> str:
        if outside and self.text.startswith(("@'", '@"'), self.at):
            text = self.in_two_lines.match(self.text, self.at)
            if not text:
                raise Unreadable
            self.at = text.end()
            if text[1] == '"':
                self.filled_in(text[2], place)
            return text[2]
        return super().special(place, outside)

    def redirect(self, line: _Line, place: Place) -> None:
        if not self.text.startswith("<#", self.at):
            return super().redirect(line, place)
        end = self.text.find("#>", self.at)
        if end < 0:
            raise Unreadable
        self.at = end + 2
