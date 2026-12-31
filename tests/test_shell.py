"""The catch can only judge what it reads the way a real shell does."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from perch.shell import Unreadable, commands

LITERAL = [
    "one a b",
    "one 'a b' \"c d\" e\\ f",
    "o\"n\"'e' x",
    "\\one x",
    "one a; two b",
    "one a && two b || three c",
    "one a | two b |& three",
    "one a & two b; wait",
    "one a \\\n  b",
    "one a # two b\nthree",
    "one a#b",
    "(one a; two) ; three",
    "{ one a; two; }",
    "if one; then two a; else three; fi",
    "for x in two three; do one; done",
    "while one a; do break; done",
    "case a in a) one x;; *) two;; esac",
    "f() { one x; }; f",
    "one a > out 2>&1 < /dev/null",
    "one a 2>out >>more",
    "one &> out; two",
    "one <<'EOF'\ntwo x\n\"'\nEOF\nthree",
    "one <<EOF\ntwo x\nEOF\nthree",
    "one <<-EOF\n\ttwo\n\tEOF\nthree",
    "one <<A; two <<B\nthree\nA\nthree\nB\none",
    "one <<< 'two; three'",
    "one $'a\\'b' c",
    "one '' \"\"",
    "one 'a\nb'",
    "echo $(( 5 > 3 )) $((1 << 3)); one",
    "[[ b > a ]] && one",
    "one a\n\n\ntwo b\n",
    'one "a \\"b\\" \\\\"; two',
    'one "a\\b \\n"',
    "one '{' a '}'",
    "echo $((1 << 3))\none",
    "((1 << 3))\none",
]
NESTED = [
    "echo $(one a) `two`",
    'echo "x $(one a) `two`"',
    "echo $(one $(two a))",
    'echo "$(one "$(two "a")")"',
    "one <<EOF\n$(two a) `three`\nEOF",
    "one \"$(two <<'EOF'\nit's $(three) )\nEOF\n)\"; two",
    "cat <(one a) <(two)",
    "x=$(one a) two",
    "echo $(( $(one | wc -l) + 1 ))",
]


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    """Stand-ins that write down how they were started. Made once: a Mac checks each new program."""
    folder = tmp_path_factory.mktemp("programs")
    first = folder / "one"
    line = """line=$(printf '%s\\037' "${0##*/}" "$@"); printf '%s\\n' "$line" >> "$STARTED"\n"""
    first.write_text("#!/bin/sh\n" + line)
    first.chmod(0o755)
    for name in ("two", "three"):
        (folder / name).symlink_to(first)
    return folder


@pytest.fixture
def ran(programs, tmp_path):
    def run(text):
        """What a real shell starts."""
        log = tmp_path / "started"
        where = {"PATH": f"{programs}{os.pathsep}/bin:/usr/bin", "STARTED": str(log)}
        work = tmp_path / "work"
        work.mkdir()
        subprocess.run([shutil.which("bash"), "-c", text], cwd=work, env=where, timeout=20)
        lines = log.read_text().split("\037\n")[:-1] if log.exists() else []
        return [line.split("\037") for line in lines]

    return run


@pytest.mark.skipif(not shutil.which("bash") or os.name == "nt", reason="needs a real shell")
@pytest.mark.parametrize("text", LITERAL + NESTED)
def test_every_program_the_shell_starts_is_seen(ran, text):
    seen = [[word for word in c.words if word and "$" not in word] for c in commands(text, "Bash")]
    for words in ran(text):
        words = [word for word in words if word]
        assert any(words == found[-len(words) :] for found in seen), (words, seen)


@pytest.mark.parametrize(
    "text",
    [
        *["one 'a", 'one "a', "echo $(one", "echo `one", "(one", 'echo "$(one"', "one $'a"],
        *["$(case a in a) one;; esac)", "(case a in b) one;; esac)", "(if one)"],
    ],
)
def test_a_command_with_an_open_end_is_called_unreadable(text):
    with pytest.raises(Unreadable):
        commands(text, "Bash")


def test_text_for_a_program_comes_along():
    found = commands("one <<'A' | two\nx y\nA\nthree <<< 'z'", "Bash")
    assert [(c.words, c.stdin) for c in found] == [
        (["one"], "x y\n"),
        (["two"], None),
        (["three"], "z"),
    ]


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("one <<'E'O\n$(two)\nEO", [["one"]]),  # quoted in part is quoted
        ('one <<E\nit says "$(two)"\nE', [["one"], ["two"]]),
        ("if one; then two", [["one"], ["two"]]),
        ("one $(( (1 + 2) > 3 )); two", [["one", "$"], ["two"]]),
        ('one "$\'a\'" "a$\'"', [["one", "$'a'", "a$'"]]),
        ("one a>b c 2>d", [["one", "a", "c"]]),
    ],
)
def test_small_print(text, wanted):
    found = [c.words for c in commands(text, "Bash")]
    assert [words for words in found if words[0] in ("one", "two")] == wanted


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("a=1 b='x y'\nc=~/z; one $a", [{"a": "1", "b": "x y"}, {"c": "~/z"}]),
        ("one && a=1", [{"a": "1"}]),
        ("a=1 one", []),
        (
            "export a=1 b=2; local -r c=3; readonly d=4",
            [{"a": "1", "b": "2"}, {"c": "3"}, {"d": "4"}],
        ),
        ("echo 'x\na=1'", []),
        # nobody knows
        ("a+=1; b[1]=2; local c; export ''", [{"a": "$"}, {"b": "$"}, {"c": "$"}, {"": "$"}]),
        ('a=$b; c="$(d=1)"; e=x$(f)', [{"a": "$b"}, {"d": "1"}, {"c": "$"}, {"e": "x$"}]),
    ],
)
def test_names_and_their_values(text, names):
    assert [c.names for c in commands(text, "Bash") if c.names] == names


@pytest.mark.parametrize(
    ("text", "files", "fed"),
    [
        ("one < a > b 2>&1 >> c", [("<", "a"), (">", "b"), (">&", "1"), (">>", "c")], True),
        ("one 2>/dev/null &> d", [(">", "/dev/null"), (">", "d")], False),
        ("one <<< a", [], False),
        ("two | one", [], True),
        ("two || one", [], False),
    ],
)
def test_the_files_of_a_command(text, files, fed):
    *_, one = commands(text, "Bash")
    assert one.files == files and one.fed == fed


@pytest.mark.parametrize(
    ("text", "certain"),
    [
        ("one; two && one", [True, True, True]),
        ("if one; then two; one; fi; three", [False, False, False, True, True]),
        ("while one; do two; done; three", [False, False, True, True]),
        ("for a in b; do two; one; done; three", [False, False, False, True, True]),
        ("case a in b) one;; esac; three", [False, False, True, True]),
        ("f() { one; two; }; three", [True, False, False, True]),
        ("if one; then (two; three); fi", [False, True, True, True]),
    ],
)
def test_what_may_not_happen_is_marked(text, certain):
    assert [c.certain for c in commands(text, "Bash")] == certain


def test_a_group_in_the_background_is_marked():
    assert [c.then for c in commands("{ one; two; } & three", "Bash")] == [";", "&", ""]


def test_a_long_command_is_read_quickly():
    text = "one <<'EOF'\n" + "it's $(a) long text\n" * 20_000 + "EOF\n" + "two 'a b' $(c); " * 2_000
    assert len(commands(text, "Bash")) == 1 + 2 * 2_000


POWERSHELL = [
    ("one a 'b c' \"d e\"", [["one", "a", "b c", "d e"]]),
    ("one 'it''s' \"a `\" b\"", [["one", "it's", 'a " b']]),
    ("one a; two | three && one || two", [["one", "a"], ["two"], ["three"], ["one"], ["two"]]),
    ("one a `\n b\ntwo", [["one", "a", "b"], ["two"]]),
    ("& one a", [["one", "a"]]),
    ("& 'one' a", [["one", "a"]]),
    ("one | % { two $_ }", [["one"], ["%"], ["two", "$_"]]),
    ("one a # two", [["one", "a"]]),
    ("one <# two #> a", [["one", "a"]]),
    ("one a,b", [["one", "a", "b"]]),
    ("one @'\nit's\n'@ a", [["one", "it's", "a"]]),
    ('one "a $(two b) c"', [["two", "b"], ["one", "a $ c"]]),
    ("$x = one a", [["one", "a"]]),
    ("if ($a) { one a } else { two }", [["$a"], ["one", "a"], ["two"]]),
    ("one 'a’; two ‘b'", [["one", "a"], ["two", "b"]]),
    ("one C:\\work\\a", [["one", "C:\\work\\a"]]),
    ("one a > out 2>&1", [["one", "a"]]),
]


@pytest.mark.parametrize(("text", "wanted"), POWERSHELL)
def test_powershell_has_its_own_rules(text, wanted):
    known = {"one", "two", "three", "%", "$a"}
    found = [command.words for command in commands(text, "PowerShell")]
    assert [words for words in found if words and words[0] in known] == wanted


@pytest.mark.parametrize("text", ["one 'a", 'one "a', "one @'\na", "one <# a"])
def test_an_open_end_in_powershell(text):
    with pytest.raises(Unreadable):
        commands(text, "PowerShell")
