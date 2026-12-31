"""Reads a command the way a shell would, without running anything: which programs it starts, and
with which words. A "$" in a word stands for something that only the shell can fill in."""

from __future__ import annotations

import itertools
import re

Place = tuple[int, ...]  # the subshells around a command, from the outside in

_ASSIGNMENT = re.compile(r"\w+(\[[^\]]*\])?\+?=")
_SETS = ("export", "local", "declare", "typeset", "readonly")  # NAME=text may follow these too
_REDIRECT = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||[<>]")
_OPERATOR = re.compile(r"&&|\|\||\|&|;;|[;&|]")
_numbers = itertools.count(1)


class Unreadable(Exception):
    """A quote or a bracket stays open, or a bracket seems to close in the middle of an if."""


class Command:
    """A program and its words, or names that are given a value."""

    def __init__(self, place: Place, before: str = "") -> None:
        self.place = place
        self.words: list[str] = []  # the program first
        self.names: dict[str, str] = {}  # with their text; a plain "$" when that isn't known
        self.files: list[tuple[str, str]] = []  # what stands after a < or a >, with that sign
        self.stdin: str | None = None  # text for it that stands in the command itself
        self.certain = True  # not inside an if, a loop or a function
        self.before = before  # the sign between it and the one before
        self.then = ""  # the sign between it and the next one

    @property
    def fed(self) -> bool:
        """Whether it reads what another program writes, or a file."""
        return self.before in ("|", "|&") or any(sign == "<" for sign, _ in self.files)


def commands(text: str, shell: str) -> list[Command]:
    reader = (_PowerShell if shell == "PowerShell" else _Bash)(text.replace("\r\n", "\n"))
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
        elif role:
            self.command.files.append((role, word))
        elif word in ("{", "}") and not quoted:
            self.close(word)
        else:
            self.command.words.append(word)

    def close(self, sign: str) -> None:
        self.close_word()
        self.role = ""
        command, words = self.command, self.command.words
        command.then, given = sign, []
        self.reader.unwrap(words)
        while words and (words[0] in self.reader.reserved or _ASSIGNMENT.match(words[0])):
            self.depth += words[0] in self.reader.blocks
            word = words.pop(0)
            given += [] if word in self.reader.reserved else [word]
        first = words[0] if words else ""
        self.depth += (first in self.reader.blocks) - (first in ("fi", "done", "esac"))
        command.certain = not self.depth and first != "local"  # it fails outside a function
        self.depth += (sign == "{") - (sign == "}")
        if first in _SETS:
            given, words[:] = [word for word in words[1:] if word[:1] != "-"], []
        if not words:
            pairs = [word.partition("=") for word in given]
            command.names = {
                re.split(r"\W", name)[0]: text if eq and name.isidentifier() else "$"
                for name, eq, text in pairs
            }
        if words or command.names:
            self.reader.found.append(command)
        elif sign == "&" and self.reader.found:  # as in { one; } &
            self.reader.found[-1].then = sign
        self.command = Command(command.place, before=sign)


class _Bash:
    escape, single, double, spaces = "\\", "'", '"', ""
    blocks: tuple[str, ...] = ("if", "while", "until", "for", "case", "select", "foreach", "repeat")
    reserved = ("if", "then", "elif", "else", "while", "until", "do", "!", "coproc")
    plain = re.compile(r"""[^\s'"\\$`#;&|()<>]+""")
    within_quotes = re.compile(r"""[^"\\$`]+""")

    def __init__(self, text: str) -> None:
        self.text, self.at = text, 0
        self.found: list[Command] = []
        self.promised: list[tuple[Command, str, bool, bool]] = []  # here-documents still to come

    def unwrap(self, words: list[str]) -> None:
        """Take off what stands before a command in this shell only."""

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
            elif ch == "#" and line.word is None:
                self.at = self.line_end()
            elif ch == "#" or (sums and ch in "<>"):
                line.add(ch)
                self.at += 1
            elif ch in "<>":
                self.redirect(line, place)
            elif ch in "()":
                line.close(ch)
                self.at += 1
                if ch == "(":
                    self.inside(place, sums or self.text.startswith("(", self.at))
            elif self.text.startswith("&>", self.at):
                self.at += 1
            else:
                sign = _OPERATOR.match(self.text, self.at)
                line.close(sign[0] if sign else ch)  # in PowerShell also { and }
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
            else:
                parts.append(self.special(place, False))

    def special(self, place: Place, outside: bool = True) -> str:
        """$(commands), $((sums)), `commands`, $'text', or a character that means nothing here."""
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
        if ch == "`":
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
    escape, spaces, blocks = "`", ",", ()
    single, double = "'\u2018\u2019\u201a\u201b", '"\u201c\u201d\u201e'
    plain = re.compile("[^\\s'\"\u2018-\u201e`$#;&|()<>{},@]+")
    within_quotes = re.compile('[^"\u201c-\u201e`$]+')
    in_single_quotes = re.compile(
        f"[{single}]((?:[^{single}]|[{single}]{{2}})*)[{single}](?![{single}])"
    )
    in_two_lines = re.compile(r"@(['\"])[ \t]*\n(.*?)\n\1@", re.S)
    assignment = re.compile(r"([\[\]\w$:.{}]*[-+*/%?]{0,2}=)*")  # `[int]$a=`, or `=` alone

    def unwrap(self, words: list[str]) -> None:
        """`$a = rm x`, `@{ a = rm x }` and `return rm x` all run rm."""
        at = 0
        while at < len(words):
            words[at] = self.assignment.sub("", words[at], count=1)
            following = words[at + 1] if at + 1 < len(words) else ""
            if words[at] and words[at].lower() not in ("return", "throw", "exit"):
                if not re.match("[-+*/%?]{0,2}=", following):
                    break
            at += 1
        del words[:at]

    def single_quotes(self) -> str:
        text = self.in_single_quotes.match(self.text, self.at)
        if not text:
            raise Unreadable
        self.at = text.end()
        return re.sub(f"([{self.single}])[{self.single}]", r"\1", text[1])

    def special(self, place: Place, outside: bool = True) -> str:
        if self.text.startswith(("@'", '@"'), self.at):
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
