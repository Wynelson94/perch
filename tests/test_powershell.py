"""bin/perch.ps1, run by a real PowerShell when there is one."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys

import pytest
from perch import server

BIN = server.HERE.parent / "bin"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

pytestmark = pytest.mark.skipif(not POWERSHELL, reason="needs PowerShell")


@pytest.fixture
def programs(tmp_path):
    """The only Pythons there are. Each is this one with a few lines of its own."""
    folder = tmp_path / "bin"
    folder.mkdir()

    def add(name, code):
        script = folder / f"{name}.code.py"
        script.write_text(code, encoding="utf-8")
        if os.name == "nt":
            start = f'@"{sys.executable}" "{script}" %*\r\n'
            (folder / f"{name}.cmd").write_text(start)
        else:
            (folder / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            (folder / name).chmod(0o755)

    add.folder = folder
    return add


NOTE = """import json, os, sys
with open(os.environ["WORDS"], "w") as f: json.dump(sys.argv[1:], f)
"""


@pytest.fixture
def run(programs, tmp_path):
    def run(text):
        system = os.environ["PATH"] if os.name == "nt" else "/usr/bin:/bin"
        env = {**os.environ, "PATH": os.pathsep.join([str(programs.folder), str(BIN), system])}
        if os.name != "nt":
            env["PATH"] = os.pathsep.join([str(programs.folder), str(BIN)])
        env["WORDS"] = str(tmp_path / "words")
        if os.name != "nt":  # there PowerShell takes the other launcher, which works as well
            text = re.sub(r"^perch\b", "perch.ps1", text)
        done = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", text],
            env=env,
            capture_output=True,
        )
        return done.returncode, done.stdout.decode().strip(), done.stderr.decode().strip()

    return run


def arrived(tmp_path):
    """The words, and what stood before them."""
    given = json.loads((tmp_path / "words").read_text())
    assert given[-2] == "--words"
    return json.loads(base64.b64decode(given[-1])), given[:-2]


@pytest.mark.parametrize(
    "typed, words",
    [
        ("perch post hello there", ["post", "hello", "there"]),
        ("perch post 'it''s \"here\" & $HOME; | \\ %PATH% \u00e9 \U0001f389'",
         ["post", "it's \"here\" & $HOME; | \\ %PATH% \u00e9 \U0001f389"]),
        ("perch post ''", ["post", ""]),
        ("perch card --job 'Fix it' --step 2", ["card", "--job", "Fix it", "--step", "2"]),
        ("perch react 12 \U0001f389", ["react", "12", "\U0001f389"]),
        ("perch card --job=x -y '--'", ["card", "--job=x", "-y", "--"]),
        ("perch", []),
        ("perch post '[\"a\"]'", ["post", '["a"]']),
    ],
)  # fmt: skip
def test_the_words_arrive_as_they_are(run, programs, tmp_path, typed, words):
    programs("python3", NOTE)
    assert run(typed) == (0, "", "")
    got, before = arrived(tmp_path)
    assert got == words
    assert before[:5] == ["-E", "-s", "-S", "-X", "utf8"] and before[5].endswith("main.py")


def test_the_launcher_of_windows_is_told_the_version(run, programs, tmp_path):
    programs("py", NOTE)
    run("perch status")
    assert arrived(tmp_path)[1][0] == "-3"


@pytest.mark.parametrize("code", [0, 1])
def test_the_exit_code_and_the_text_come_back(run, programs, code):
    say = (
        f"import sys; sys.stdout.buffer.write('caf\u00e9 \U0001f389\\n'.encode()); sys.exit({code})"
    )
    programs("python3", say)
    got, out, err = run("perch status; exit $LASTEXITCODE")
    assert (got, out, err) == (code, "caf\u00e9 \U0001f389", "")


def test_an_unusable_python_is_passed_over(run, programs, tmp_path):
    programs("py", "raise SystemExit(9)")
    programs("python3", "raise SystemExit(49)")
    programs("python", NOTE)
    assert run("perch post hello")[0] == 0
    assert arrived(tmp_path)[0] == ["post", "hello"]


def test_without_python_it_says_what_is_missing(run, programs):
    if os.name == "nt":
        pytest.skip("the system's own path has one")
    code, out, err = run("perch post hello; exit $LASTEXITCODE")
    assert (code, out) == (1, "") and "Python 3.9" in err


def test_it_works_by_its_name(run, programs, tmp_path):
    programs("python3", NOTE)
    assert run("& perch post 'it''s here' ''")[0] == 0
    given = json.loads((tmp_path / "words").read_text())
    words = arrived(tmp_path)[0] if os.name == "nt" else given[-3:]
    assert words == ["post", "it's here", ""]


def test_it_is_plain_ascii():
    """Windows PowerShell reads a file without a mark in the code page of the country."""
    assert (BIN / "perch.ps1").read_bytes().isascii()
