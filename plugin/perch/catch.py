"""The safety catch. Once post text is in a window, a call that can't be taken back needs a yes in
that window, even if it was allowed before. It looks at the call and at a few small files, never at
the server, and it asks when it can't tell. The README names what gets past it.
"""

from __future__ import annotations

import os
import re
from typing import Any

from .home import run_file
from .shell import Command, Place, Unreadable, commands

# What the call does. The window reads: "..., and this deletes files."
DELETES = "deletes files"
THROWS_AWAY = "can throw away work in git"
PUSHES = "pushes to a git server"
PUBLISHES = "publishes or deploys something"
CHANGES = "changes something online"
SENDS = "sends something out"
DATABASE = "changes a database"
HANDED = "runs commands that come from another program"
CONNECTOR = "sends or changes something through a connector"
UNREADABLE = "is a command that Perch can't read"


# when it is on


def post_entered(pid: int) -> None:
    for kind in ("posts", "catch"):
        run_file(pid, kind).touch()


def turn_starts(pid: int, typed: bool) -> None:
    """A turn that someone starts by typing runs without it: they are there and steering. What is
    typed during a turn only joins that turn, and a post may have started it."""
    running = run_file(pid, "turn")
    if not typed:
        _again(pid)
    elif not running.exists():
        run_file(pid, "catch").unlink(missing_ok=True)
    running.touch()


def turn_ends(pid: int) -> None:
    run_file(pid, "turn").unlink(missing_ok=True)
    _again(pid)


def reset(pid: int, on: bool) -> None:
    """A new chat has no posts in it. A resumed one may."""
    for kind in ("posts", "catch", "turn"):
        run_file(pid, kind).unlink(missing_ok=True)
    if on:
        post_entered(pid)


def _again(pid: int) -> None:
    if run_file(pid, "posts").exists():
        run_file(pid, "catch").touch()


# what it says


def answer(event: dict[str, Any]) -> dict[str, Any] | None:
    """What Claude Code gets to hear before this call."""
    try:
        where = event.get("cwd") or "", event.get("scratchpad_dir") or ""
        what = reason(event["tool_name"], event["tool_input"], *where)
    except Exception:
        what = UNREADABLE
    if what is None:
        return None
    # Claude Code promises that a hook's "no" holds in these, and says nothing about "ask"
    silent = event.get("permission_mode") in ("bypassPermissions", "dontAsk")
    need = "and this window never asks, so it has to be typed here" if silent else "only a yes here"
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny" if silent else "ask",
            "permissionDecisionReason": (
                f"Posts from the Perch page are in this chat, and this {what}. "
                f"A post can't approve that, {need}."
            ),
        }
    }


# what needs a yes

_LOOKS = set("get list search read find fetch view show describe check count query tabs".split())
_ACTS = set(
    """send delete merge remove create update post publish share invite upload execute apply deploy
    push add edit reply comment submit forward trash archive transition approve cancel pay buy order
    book transfer""".split()
)


def reason(tool: str, given: dict[str, Any], cwd: str = "", scratch: str = "") -> str | None:
    """Why this call needs a yes, or None."""
    if tool in ("Bash", "PowerShell", "Monitor"):
        text = given.get("command") or ""
        shell = "PowerShell" if tool == "PowerShell" else "Bash"
        return _Check(text, scratch).script(text, shell, cwd or None)
    if tool.startswith("mcp__"):
        said = re.findall("[A-Z]?[a-z]+|[A-Z]+", tool.split("__", 2)[-1])
        said = [word.lower() for word in said]
        return CONNECTOR if said and said[0] not in _LOOKS and _ACTS & set(said) else None
    if tool in ("Artifact", "CodeHost", "RemoteTrigger", "ShareOnboardingGuide"):
        return None if given.get("action") in ("list", "get") else PUBLISHES
    return None


TEMPORARY = ("/tmp", "/private/tmp", "/var/tmp", "/var/folders", "/private/var/folders")
_GENERATED = set(
    """node_modules dist build coverage htmlcov __pycache__ .next .nuxt .turbo .cache .parcel-cache
    .pytest_cache .mypy_cache .ruff_cache .tox""".split()
)
_DELETE = set(
    """rm rmdir unlink shred srm trash del erase rd ri remove-item clear-content clc
    clear-recyclebin""".split()
)
# These run the program that comes after them, or a script with a name that can say what it does.
_RUN_ANOTHER = set(
    """sudo doas env command builtin exec nohup time nice ionice timeout gtimeout caffeinate xargs
    gxargs parallel stdbuf setsid watch arch noglob nocorrect unbuffer npx bunx uvx pipx npm pnpm
    yarn bun uv poetry pdm hatch flit rye cargo bundle python node deno ruby perl""".split()
)
_BETWEEN = re.compile(r"run|exec|dlx|x|run-script|tool|\w+=.*|[\d.]+[smhd]?")
_FOR_EACH = set("-exec -execdir -ok -okdir -x -X --exec --exec-batch".split())  # find and fd
_MOVE = {"cd", "pushd", "popd", "set-location", "sl"}
_SHELLS = set("sh bash zsh dash ksh ash fish pwsh powershell cmd".split())
_MAKE = set("make gmake just task rake gradle gradlew mvn mvnw nx turbo".split())
_SEND = set("scp sftp ftp mail mailx sendmail mutt msmtp send-mailmessage".split())
_DATABASES = set("psql mysql mariadb sqlite duckdb mongo mongosh redis-cli sqlcmd".split())
_WEB = set("invoke-restmethod irm invoke-webrequest iwr".split())

# Programs whose own words are orders. Only the first few words count, and no options.
_ORDERS = (
    (
        """netlify firebase fly flyctl wrangler supabase sls serverless sst heroku railway aws az
        gcloud cdk eb amplify eas""",
        PUBLISHES,
        "deploy redeploy publish release",
    ),
    ("docker podman gem twine", PUBLISHES, "push upload"),
    ("docker podman", DELETES, "rm rmi prune"),
    ("brew apt apt-get dnf yum pacman pip conda", DELETES, "uninstall remove purge autoremove"),
    ("supabase", CHANGES, "push up reset delete set unset"),
    ("terraform tofu pulumi cdk", CHANGES, "apply destroy import taint up rm mv delete"),
    ("kubectl oc", CHANGES, "apply delete create replace patch scale restart undo drain edit set"),
    ("helm", CHANGES, "install upgrade uninstall delete push rollback"),
    ("netlify firebase fly flyctl wrangler", CHANGES, "delete destroy set unset put execute scale"),
    ("heroku railway eb amplify", CHANGES, "push up down destroy delete remove rollback set reset"),
    (
        "aws gcloud az gsutil",
        CHANGES,
        """cp mv rm rb mb sync rsync put delete create update terminate send publish invoke start
        stop reboot modify attach detach remove add set import restore reset""",
    ),
)

_PUBLISHING = re.compile(r"(^|[-:.])(deploy|(un)?publish|release)")
_METHOD = re.compile(r"(::|\.)Delete\w*\s*\(", re.I)  # in PowerShell, of a file or a folder
_SQL = re.compile(r"\b(drop|delete|truncate|update|alter|flushall|flushdb)\b", re.I)
_LOCAL = re.compile(
    r"((https?://)?(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(:\d+)?|:\d+)([/?#]|$)", re.I
)
_REMOTE = re.compile(r"rsync://|[^/\\]{2,}:")
_CURL_WITH_A_WORD = "AbcCDeEhHKmoPQrtuUwxyYz"
_CURL_WITH_A_WORD_LONG = set(
    """header output max-time connect-timeout user user-agent cookie cookie-jar retry retry-delay
    write-out cacert cert key proxy referer range resolve config""".split()
)
# Any of these in a command that can't be read, and it asks.
_RISKY = re.compile(
    r"\b({})\b".format(
        "|".join(
            {*_DELETE, *_SEND, *_ACTS, *" ".join(verbs for _, _, verbs in _ORDERS).split()}
            | set("clean reset restore checkout drop truncate curl wget ssh vercel".split())
        )
    ),
    re.I,
)


class _Check:
    """One call. It follows folders and names as far as they are certain."""

    def __init__(self, text: str, scratch: str) -> None:
        self.text, self.scratch, self.shell = text, scratch, ""
        self.names: dict[str, str] = {}  # what they surely stand for right now
        self.values: dict[str, list[str]] = {}  # and everything they are ever set to
        self.functions: set[str] = set()
        self.temporary = {
            name: os.environ[name]
            for name in ("TMPDIR", "TEMP", "TMP")
            if os.environ.get(name) and not self.given(name)
        }

    def given(self, name: str) -> int:
        """How often it stands there without a $, as in NAME=, `read NAME` or `for NAME in`."""
        return len(re.findall(rf"(?<![$\w{{:]){name}\b|\$env:{name}\s*=", self.text))

    def script(self, text: str, shell: str, cwd: str | None) -> str | None:
        """The first reason in a script. One inside another begins without names: the outer shell
        may have filled them in, or the inner one doesn't know them."""
        outer = self.names, self.shell
        self.names, self.shell = {}, shell
        try:
            what = self.each(commands(text, shell), cwd, text is self.text)
            method = shell == "PowerShell" and _METHOD.search(text)
            return what or (DELETES if method else None)
        except Unreadable:
            return UNREADABLE if _RISKY.search(text) else None
        finally:
            self.names, self.shell = outer

    def each(self, found: list[Command], cwd: str | None, outermost: bool) -> str | None:
        for command in found:
            for name, value in command.names.items():
                self.values.setdefault(name, []).append(value)
            if command.then in ("(", "{") and command.words:
                self.functions.add(command.words[-1])
        moves = [command for command in found if self.moves(command)]
        lost = (
            any(command.piped or not command.certain for command in moves)
            or any(_MOVE & set(command.words[1:]) for command in found)
            or bool(moves and any(command.then == "&" for command in found))  # maybe not here
        )
        folders: dict[Place, str | None] = {(): None if lost else cwd}
        hoped: set[Place] = set()  # where it isn't certain that a cd happened
        for command in found:
            place = outer = command.place
            while outer not in folders:
                outer = outer[:-1]
            folders[place] = folders[outer]
            if command.names:
                happens = command.certain and command.before in ("", ";", "\n") and not place
                if outermost and happens and command.then in ("", ";", "\n", "&&"):
                    only = {n: v for n, v in command.names.items() if self.given(n) == 1}
                    self.names.update(only)
            else:
                what = self.judge(command.words, command, folders[place])
                if what:
                    return what
            if command.words and _program(command.words[0]) in ("eval", "iex", "source", "."):
                folders[place], self.names = None, {}  # it may change both
            elif self.moves(command):
                folders[place] = None if lost else self.folder(command, folders[place])
                if command.before == "&&" or not os.path.isdir(folders[place] or "/"):
                    hoped.add(place)
            if place in hoped and command.then != "&&":  # what follows runs in any case
                hoped.discard(place)
                folders[place] = None
        return None

    def moves(self, command: Command) -> bool:
        apart = command.then in ("|", "|&")  # in a shell of its own
        return not apart and bool(command.words) and _program(command.words[0]) in _MOVE

    def folder(self, command: Command, cwd: str | None) -> str | None:
        """Where a cd leads, or None when that can't be told."""
        target = self.filled((*command.words, "~")[1])
        if re.search(r"[$*?\[{]|^[-+]", target) or command.before == "||":
            return None
        path = os.path.normpath(os.path.join(cwd or "", os.path.expanduser(target)))
        return path if os.path.isabs(path) else None

    def filled(self, word: str) -> str:
        """With the name at its beginning filled in, if it is known."""
        name = re.match(r"\$(?:env:)?(?:(\w+)|\{(\w+)\})", word)
        known = {**self.temporary, **self.names}.get(name[1] or name[2]) if name else None
        return word if name is None or known is None else known + word[name.end() :]

    def judge(self, words: list[str], command: Command, cwd: str | None) -> str | None:
        variable = re.fullmatch(r"\$\{?(\w+)\}?", words[0])
        for value in self.values.get(variable[1], []) if variable else []:
            program = [*value.split(), *words[1:]]
            what = self.judge(program, command, cwd) if program else None
            if what:
                return what
        name, args = _program(words[0]), words[1:]
        if name in _DELETE:
            return None if args[:1] == ["--help"] else self.deletes(args, cwd)
        if name in _RUN_ANOTHER:
            return self.another(name, args, command, cwd)
        if name in _SHELLS:
            return self.a_shell(name, args, command, cwd)
        if name in ("eval", "iex", "invoke-expression"):
            text = " ".join(args)
            return self.script(text, self.shell, cwd) if args or name == "eval" else HANDED
        if name == "ssh":
            tries = [" ".join(args[i:]) for i in range(len(args))]
            found = (self.script(text, "Bash", None) for text in [*tries, command.stdin or ""])
            return next(filter(None, found), None)
        if name in ("find", "fd", "fdfind"):
            return self.find(args, command, cwd)
        if name == "rsync":
            return self.rsync(args, cwd)
        if name == "git":
            return self.git(args, cwd)
        if name == "gh":
            return _gh(args)
        if name == "vercel":
            harmless = set("ls list inspect logs whoami dev build pull link login help".split())
            looks = _plain(args)[:1] and _plain(args)[0] in harmless
            return None if looks or {"--help", "--version"} & set(args) else PUBLISHES
        if name in ("curl", "wget") and self.shell == "PowerShell" and _web("iwr", args):
            return SENDS  # there these can be other names for Invoke-WebRequest
        if name == "curl":
            return _curl(args)
        if name in ("wget", "http", "https", "xh", *_WEB):
            return _web(name, args)
        if name in _SEND:
            return SENDS
        if name in _DATABASES:
            return DATABASE if _SQL.search(" ".join([*args, command.stdin or ""])) else None
        if name == "osascript":
            text = " ".join([*args, command.stdin or ""])
            sends = re.search(r"\b(send|keystroke|click)\b", text, re.I)
            deletes = re.search(r"\b(delete|empty|remove|shell script)\b", text, re.I)
            return SENDS if sends else DELETES if deletes else None
        if name in _MAKE and any(_PUBLISHING.search(word) for word in args):
            return PUBLISHES
        if name in self.functions and args:  # as in run() { "$@"; }
            return self.judge(args, command, cwd)
        orders = None if "--help" in args else _orders(name, args)
        return orders or (PUBLISHES if _PUBLISHING.search(name) else None)

    def another(self, name: str, args: list[str], command: Command, cwd: str | None) -> str | None:
        """`sudo -u me rm x` runs rm. Which words belong to sudo itself can't be told from here, so
        every word that may be the program is tried."""
        if name == "command" and args[:1] in (["-v"], ["-V"]):
            return None
        after_option = False
        for i, word in enumerate(args):
            if word.startswith("-"):
                after_option = True
                continue
            what = self.judge(args[i:], command, cwd)
            if what or not (after_option or _BETWEEN.fullmatch(word)):
                return what
            after_option = False
        return None

    def a_shell(self, name: str, args: list[str], command: Command, cwd: str | None) -> str | None:
        windows = name in ("pwsh", "powershell", "cmd")
        inner = "PowerShell" if windows else "Bash"
        value = False
        for i, word in enumerate(args):
            option, following = word.lower(), args[i + 1 :]
            if value:
                value = False
            elif windows and re.fullmatch("-(e|ec|enc|encodedcommand)", option):
                return HANDED
            elif windows and option in ("/c", "//c", "/k", "//k", "-c", "-command"):
                return self.script(" ".join(following), inner, cwd)
            elif not windows and re.fullmatch("-[a-z]*c", option):
                return self.script("".join(following[:1]), inner, cwd)
            elif option == "-s":  # what follows is for the script, which comes from outside
                break
            elif re.fullmatch("[-+][a-z]*o", option):  # as in -o pipefail
                value = True
            elif option[:1] not in "-+":  # a script; its name can say what it does
                return PUBLISHES if _PUBLISHING.search(_program(word)) else None
        if command.stdin is not None:
            return self.script(command.stdin, inner, cwd)
        return HANDED if command.piped else None

    # files

    def deletes(self, args: list[str], cwd: str | None) -> str | None:
        targets = _plain(args)
        return None if targets and all(self.throwaway(t, cwd) for t in targets) else DELETES

    def throwaway(self, path: str, cwd: str | None) -> bool:
        """Something temporary or generated, once names, links and `..` are followed."""
        path = os.path.expanduser(self.filled(path))
        if re.search(r"[$`{]", path):  # wherever it is, this is what it's called
            return re.split(r"[/\\]", path.rstrip("/\\"))[-1] in _GENERATED
        cut = re.search(r"[^/\\]*[*?\[].*", path)  # from the part with the first wildcard on
        fixed, wild = (path[: cut.start()], re.split(r"[/\\]", cut[0])) if cut else (path, [])
        if ".." in wild:
            return False
        if cwd is None and not os.path.isabs(fixed):
            parts = os.path.normpath(fixed).split(os.sep)
        else:
            full, scratch = os.path.realpath(os.path.join(cwd or "", fixed)), _real(self.scratch)
            roots = {scratch, *map(_real, (*TEMPORARY, os.environ.get("TMPDIR") or ""))} - {""}
            if full in roots:  # not all of it, but the window's own folder may go
                return full == scratch or bool(wild and wild[0].strip("*?"))
            if any(full.startswith(root + os.sep) for root in roots):
                return True
            parts = os.path.relpath(full, _real(cwd or "/unknown")).split(os.sep)
        if ".." in parts:  # outside the project only the thing itself counts
            parts = parts[-1:]
        return bool(_GENERATED & {*parts, *wild})

    def find(self, args: list[str], command: Command, cwd: str | None) -> str | None:
        first = next((i for i, word in enumerate(args) if word[:1] in ("-", "(", "!")), len(args))
        roots = args[:first] or ["."]
        if "-delete" in args:
            return self.deletes(roots, cwd)
        for i, word in enumerate(args):
            if word in _FOR_EACH:
                for root in roots:
                    inner = [part.replace("{}", f"{root}/x") for part in args[i + 1 :]]
                    ends = [j for j, part in enumerate(inner) if part in (";", "+")]
                    what = self.judge(inner[: ends[0]] if ends else inner, command, cwd)
                    if what:
                        return what
        return None

    def rsync(self, args: list[str], cwd: str | None) -> str | None:
        plain = _plain(args)
        if any(_REMOTE.match(word) for word in plain):
            return SENDS
        if any(word.startswith("--remove-source") for word in args):
            return DELETES
        deletes = any(word.startswith("--del") for word in args)
        return self.deletes(plain[-1:], cwd) if deletes else None

    # git

    def git(self, args: list[str], cwd: str | None) -> str | None:
        takes_a_word = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env")
        while args and args[0].startswith("-"):
            args = args[2 if args[0] in takes_a_word else 1 :]
        if not args or args[1:2] == ["--help"]:
            return None
        verb, options, plain = args[0], set(args[1:]), _plain(args[1:])
        letters = {ch for word in options if re.fullmatch("-[a-zA-Z]+", word) for ch in word}
        force = "f" in letters or "--force" in options
        dry = "n" in letters or "--dry-run" in options
        order = plain[:1]
        if verb == "push" or (verb in ("lfs", "subtree") and order == ["push"]):
            return None if dry else PUSHES
        if verb == "send-email":
            return SENDS
        if verb == "checkout":
            new = letters & {"b", "B", "t"} or options & {"--orphan", "--track"}
            path = os.path.join(cwd or "", plain[0]) if plain else ""
            files = args[-1] != "--" and "--" in options or "." in plain or len(plain) > 1
            lost = force or (not new and (files or os.path.exists(path)))
        elif verb == "restore":
            staged = "S" in letters or "--staged" in options
            lost = not staged or "W" in letters or "--worktree" in options
        elif verb == "branch":
            deletes = "d" in letters or "--delete" in options
            lost = "D" in letters or (deletes and force)
        else:
            hard = any(
                len(o) > 2 and ("--hard".startswith(o) or "--merge".startswith(o)) for o in options
            )
            lost = {
                "clean": not dry,
                "rm": not dry and "--cached" not in options,
                "reset": hard,
                "switch": force or "--discard-changes" in options,
                "stash": order in (["drop"], ["clear"]),
                "tag": "d" in letters or "--delete" in options,
                "worktree": order == ["remove"] and force,
                "filter-branch": True,
                "filter-repo": True,
            }.get(verb, False)
        return THROWS_AWAY if lost else None


def _program(word: str) -> str:
    """rm for /bin/rm, python for python3.12, vercel for vercel@latest, git for git.exe or $GIT.
    Lower case, because /bin/RM is rm on a Mac."""
    name = re.split(r"[/\\]", word)[-1].strip("${}=").lower()
    name = re.sub(r"(?<=.)@.*|\.(exe|cmd|bat)$", "", name)
    return re.sub(r"(?<=[a-z])[\d.]+$", "", name)


def _plain(args: list[str]) -> list[str]:
    return [word for word in args if not word.startswith("-")]


def _real(path: str) -> str:
    return os.path.realpath(path) if path else ""


def _orders(name: str, args: list[str]) -> str | None:
    said = {part for word in _plain(args)[:4] for part in re.split("[:-]", word)}
    if name in ("docker", "podman") and "down" in said and {"-v", "--volumes"} & set(args):
        return DELETES
    for programs, what, verbs in _ORDERS:
        if name in programs.split() and said & set(verbs.split()):
            return what
    return None


def _gh(args: list[str]) -> str | None:
    while args[:1] in (["-R"], ["--repo"]):
        args = args[2:]
    plain, text = _plain(args), " ".join(args)
    if not plain or "--help" in args:
        return None
    if plain[0] != "api":
        looks = """view list status diff checks checkout clone watch download browse search get help
        version"""
        return None if set(looks.split()) & set(plain[:2]) else CHANGES
    method = re.search(r"(?:^| )(?:-X|--method)[ =]?(\w+)", text)
    if method:
        return None if method[1].upper() == "GET" else CHANGES
    if "graphql" in plain:
        return CHANGES if re.search(r"\bmutation\b", text) else None
    return CHANGES if re.search(r"(?:^| )(-[fF]|--(raw-)?field|--input)", text) else None


def _curl(args: list[str]) -> str | None:
    method, data, reads, places, words = "", False, False, list[str](), list(args)

    def value(given: str) -> str:
        return given or (words.pop(0) if words else "")

    while words:
        word = words.pop(0)
        name, _, given = word[2:].partition("=")
        if not word.startswith("-"):
            places.append(word)
        elif not word.startswith("--"):
            for i, letter in enumerate(word[1:], 2):
                reads = reads or letter in "GI"
                if letter in "XdFT" + _CURL_WITH_A_WORD:
                    got = value(word[i:])
                    method = got if letter == "X" else method
                    data = data or letter in "dFT"
                    break
        elif name == "request":
            method = value(given)
        elif re.match("data|json|form|upload-file", name):
            value(given)
            data = True
        elif name == "url":
            places.append(value(given))
        elif name in ("get", "head"):
            reads = True
        elif name in _CURL_WITH_A_WORD_LONG:
            value(given)
    return _sends(method, data and not reads, places)


def _web(name: str, args: list[str]) -> str | None:
    """wget, HTTPie and PowerShell's own."""
    plain, text = _plain(args), " ".join(args)
    if name in _WEB:
        given = re.search(r"(?:^| )-Method[ :]+(\w+)", text, re.I)
        data = bool(re.search(r"(?:^| )-(Body|InFile|Form)\b", text, re.I))
        places = [word for word in plain if "/" in word or "$" in word] or plain
        return _sends(given[1] if given else "", data, places[:1])
    if name == "wget":
        given = re.search(r"--method[ =](\w+)", text)
        return _sends(given[1] if given else "", "--post-" in text or "--body-" in text, plain)
    methods = ("get", "head", "options", "post", "put", "patch", "delete")
    method = plain.pop(0) if plain and plain[0].lower() in methods else ""
    data = any(re.match(r"[^=:@/]+(:?=(?!=)|@)", word) for word in plain[1:])
    return _sends(method, data, plain[:1])


def _sends(method: str, data: bool, places: list[str]) -> str | None:
    if not data and method.upper() in ("", "GET", "HEAD", "OPTIONS"):
        return None
    return None if places and all(map(_LOCAL.match, places)) else SENDS
