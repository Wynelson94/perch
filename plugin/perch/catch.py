"""The safety catch. Once post text is in a window, a call that can't be taken back needs a yes in
that window, even if it was allowed before. It looks at the call and at a few small files, never at
the server, and it asks when it can't tell. SECURITY.md names what gets past it.
"""

from __future__ import annotations

import os
import re
import shlex
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import suppress
from fnmatch import fnmatchcase
from glob import glob
from itertools import dropwhile
from typing import Any

from .home import home, remove, run_file
from .shell import Command, Place, Unreadable, commands

# What the call does. The window reads: "..., and this deletes something."
DELETES = "deletes something"
THROWS_AWAY = "can throw away work in git"
PUSHES = "pushes to a git server"
PUBLISHES = "publishes or deploys something"
CHANGES = "changes something online"
SENDS = "sends something out"
DATABASE = "changes a database"
HANDED = "runs commands that come from another program"
CONNECTOR = "sends or changes something through a connector"
TURNS_OFF = "turns a computer off or restarts it"
UNASKED = "starts an agent that asks nobody"
UNREADABLE = "is a command that Perch can't read"
ITSELF = "changes what Perch keeps about your windows"
WHERE_TO = "changes where a project is pushed, or how"


# When it is on: a post is in the window, and the running turn isn't marked as typed. Only the mark
# that turns it off has to be written, so it stays on when the disk is full.


def post_entered(pid: int) -> None:
    run_file(pid, "posts").touch()
    remove(run_file(pid, "typed"))


def turn_starts(pid: int, typed: bool) -> None:
    """A turn that someone starts by typing runs without it: they are there and steering. What is
    typed during a turn only joins that turn, and a post may have started it."""
    running, mark = run_file(pid, "turn"), run_file(pid, "typed")
    if not typed:
        remove(mark)
    elif not running.exists():
        mark.touch()
    running.touch()


def turn_ends(pid: int) -> None:
    for kind in ("typed", "turn"):
        remove(run_file(pid, kind))


def reset(pid: int, on: bool, same_window: bool = False) -> None:
    """A new chat has no posts in it. A resumed one may. `same_window`: it begins with /clear, so
    this can't be another window that got the number of one that is gone."""
    for kind in ("typed", "turn", "posts") if same_window else ("typed", "turn", "posts", "alone"):
        remove(run_file(pid, kind))
    if on:
        post_entered(pid)


# When the owner has switched "Works alone" on for a window, on the page: it may push, merge and
# delete what belongs to a project, also after a post. Everything else asks as before.


def set_alone(pid: int, on: bool) -> None:
    mark = run_file(pid, "alone")
    if on:
        mark.touch()
    else:
        remove(mark)


def works_alone(pid: int) -> bool:
    return run_file(pid, "alone").exists()


# what it says


def answer(event: dict[str, Any]) -> dict[str, Any] | None:
    """What Claude Code gets to hear before this call."""
    try:
        where = event.get("cwd") or "", event.get("scratchpad_dir") or ""
        alone = works_alone(int(os.environ.get("CLAUDE_PID") or 0))
        # the folder it was started in; the one it is in now moves with every cd
        start = os.environ.get("CLAUDE_PROJECT_DIR") or ""
        what = reason(event["tool_name"], event["tool_input"], *where, alone, start)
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

# Words that only look, for connectors and for programs that work somewhere else.
_LOOKS = set(
    """get list ls search find read fetch view show status info describe inspect check count query
    diff cat head stat du tail top log tabs explain wait version help whoami login logout
    completion validate lint""".split()
)
_ACTS = set(
    """send delete merge remove create update post publish share invite upload execute apply deploy
    push add edit reply comment submit forward trash archive transition approve cancel pay buy order
    book transfer save schedule respond pause restore reset write insert run modify
    fork permissions promote rollback finalize trigger terminate destroy disable revoke grant
    purge""".split()
)
_ACTS_OF_CONNECTORS = _ACTS | set(
    """assign call charge cleanup close del drain drop erase exec flush flushall flushdb hdel
    migrate migration mutate mutation patch put reboot redeploy refund reopen rerun restart rollout
    scale srem truncate uninstall upgrade wipe xdel zrem""".split()
)
_ON_THE_SCREEN = set("browser drag page tab tabs window".split())  # browser_drop, close_tab
# what `gh pr merge` and `git push` do, through a connector
_PULLS_BY_CONNECTOR = ("create pull request", "merge pull request", "push files")
# What a command says that touches the marks. With them a window could switch the catch off, or
# "Works alone" on, and only the page may do that.
_MARKS = [
    re.compile(r"(?<!\w)\.perch\b|\bPERCH_HOME\b"),
    re.compile(r"[\\/\"']run\b|\brun[\\/]|\bmv\s.*\.perch\b"),
    re.compile(r"\.(alone|typed|posts)\b|\bmv\s.*\.perch\b"),
]


def reason(
    tool: str,
    given: dict[str, Any],
    cwd: str = "",
    scratch: str = "",
    alone: bool = False,
    start: str = "",
) -> str | None:
    """Why this call needs a yes, or None. `alone`: in a window that works alone, and that was
    opened in the folder `start`."""
    if tool in ("Bash", "PowerShell", "Monitor"):
        text = given.get("command") or ""
        shell = "PowerShell" if tool == "PowerShell" else "Bash"
        if all(part.search(text) for part in _MARKS) and not _all_look(text, shell):
            return ITSELF
        own = [start or cwd, cwd] if alone else None
        return _Check(text, scratch, own).script(text, shell, cwd or None)
    if tool.startswith("mcp__"):
        said = re.findall("[A-Z]?[a-z]+|[A-Z]+", tool.split("__", 2)[-1])
        said = [word.lower() for word in said]
        asks = "sql" in said or said[:2] in (["run", "query"], ["execute", "query"])
        sql = given.get("sql") or (asks and given.get("query"))
        if sql:
            return DATABASE if _SQL.search(str(sql)) else None
        acts = {*said} & ({"batch"} if said == ["batch"] else _ACTS_OF_CONNECTORS)
        acts -= {"close", "drop"} if _ON_THE_SCREEN & {*said} else set()
        if said[:2] == ["execute", "read"] or (acts == {"run"} and _TRIES & {*said}):
            return None
        if alone and " ".join(said) in _PULLS_BY_CONNECTOR:
            repository = "/".join(str(given[key]) for key in ("owner", "repo") if given.get(key))
            branch = str(given.get("branch") or "")
            its_own = _Check("", scratch, [start or cwd, cwd]).its_repository(repository)
            return None if its_own and not _GOES_LIVE.fullmatch(branch) else CONNECTOR
        return CONNECTOR if acts and said[0] not in _LOOKS else None
    if tool in ("Write", "Edit"):  # Claude Code asks about those in Perch's own folder only
        return ITSELF if _inside(_real(given["file_path"]), _real(str(home()))) else None
    if tool in ("Artifact", "CodeHost", "RemoteTrigger", "ShareOnboardingGuide"):
        return None if given.get("action") in ("list", "get") else PUBLISHES
    if tool == "ExitWorktree" and given.get("discard_changes"):
        return None if alone else THROWS_AWAY
    return None


_TRIES = {"test", "tests", "build", "sim"}  # as in run_tests
TEMPORARY = ("/tmp", "/private/tmp", "/var/tmp", "/var/folders", "/private/var/folders")
_GENERATED = set(
    """node_modules dist build out target coverage htmlcov __pycache__ .venv venv .next .nuxt
    .output .svelte-kit .turbo .cache .parcel-cache .pytest_cache .mypy_cache .ruff_cache .tox
    .coverage .nyc_output .gradle .terraform DerivedData .DS_Store playwright-report
    test-results .vite .expo .astro .angular .docusaurus storybook-static Pods package-lock.json
    yarn.lock pnpm-lock.yaml bun.lock bun.lockb""".split()
)
_DELETE = set(
    """rm grm rmdir unlink shred srm trash del erase rd ri remove-item clear-content clc
    clear-recyclebin rimraf del-cli""".split()
)
# These take one file after the other, and a folder with all that is in it only when told to.
_ONE_BY_ONE = set("rm grm rmdir unlink shred srm del erase remove-item".split())
_WHOLE_FOLDERS = re.compile("-[a-zA-Z]*[rR][a-zA-Z]*|--recursive|/[sS]")
_EVERYTHING = r"[.!^]*[*?][*?.!^\[\]]*"  # all that is in the folder before it
_ENOUGH = 5000  # files to look at before a folder may go, which takes a few milliseconds
_MAIN_FOLDERS = [
    [name]
    for name in "Desktop Documents Downloads Movies Music Pictures Public Templates Videos".split()
]
# These run the program that comes after them, or a script with a name that can say what it does.
_RUN_ANOTHER = set(
    """sudo doas env command builtin exec nohup time nice ionice timeout gtimeout caffeinate xargs
    gxargs parallel stdbuf setsid watch arch noglob nocorrect unbuffer xcrun wsl tmux npx bunx uv
    uvx pipx npm pnpm yarn bun cross-env dotenv concurrently nodemon python node ruby perl php
    tsx ts-node zx deno shx busybox sshpass su screen script nix nix-shell adb
    start-process saps start""".split()
)
_BETWEEN = re.compile(
    r"run|exec|dlx|x|run-script|tool|shell|develop|\w+=.*|[\d.]+[smhd]?|send-keys"
    r"|new-(session|window)",
    re.S,
)
_CODE = ("python", "node", "ruby", "perl", "php", "tsx", "ts-node", "bun", "deno")
_FOR_EACH = set("-exec -execdir -ok -okdir -x -X --exec --exec-batch".split())  # find and fd
_MOVE = {"cd", "pushd", "popd", "set-location", "sl"}
_TAKES_IN = {"eval", "iex", "invoke-expression", "source", "."}
_SHELLS = set("sh bash zsh dash ksh ash fish pwsh powershell cmd".split())
_SEND = set(
    """scp sftp ftp ssh-copy-id mail mailx sendmail mutt msmtp send-mailmessage
    telegram-send""".split()
)
_DATABASES = set(
    """psql mysql mariadb sqlite duckdb mongo mongosh sqlcmd invoke-sqlcmd clickhouse-client snowsql
    cqlsh""".split()
)
_WEB = set("invoke-restmethod irm invoke-webrequest iwr".split())
_CONTAINERS = ("docker", "podman", "docker-compose", "podman-compose")
_PACKAGES = set("brew apt apt-get dnf yum pacman pip conda choco scoop winget".split())
_AGENTS = set("claude claude-code codex gemini copilot".split())
_ALWAYS = {
    program: what
    for what, programs in (
        (DATABASE, "dropdb dropuser pg_restore mongorestore"),
        (DELETES, "wipefs clear-disk format-volume"),
        (CHANGES, "ansible"),
        (TURNS_OFF, "shutdown reboot halt poweroff restart-computer stop-computer"),
        (
            PUBLISHES,
            """gh-pages surge ngrok cloudflared localtunnel lt altool ansible-playbook np dist-tag
            deprecate""",
        ),
    )
    for program in programs.split()
}

# Programs that work somewhere else, and more words with which they only look or stay here. The
# first word that is known decides; without one it asks. `account:set` stands for the first two.
_ELSEWHERE = {
    program: (what, set(looks.split()))
    for programs, what, looks in (
        ("vercel", PUBLISHES, "dev build pull link logs"),
        ("fastlane", PUBLISHES, "lanes env init action scan test tests build gym snapshot"),
        (
            "redis-cli",
            DATABASE,
            """mget keys scan ping ttl pttl type hget hgetall hkeys hlen lrange llen smembers scard
            zrange zcard dbsize exists monitor""",
        ),
        ("mysqladmin", DATABASE, "ping processlist extended-status variables"),
        ("aws", CHANGES, "configure scan presign eks:update-kubeconfig logs:start-query"),
        ("az", CHANGES, "account:set config:set bicep download exists configure"),
        ("gcloud", CHANGES, "auth config components topic init"),
        (
            "bq gsutil eksctl sentry-cli sentry doppler cdk sst",
            CHANGES,
            "hash utils setup synth doctor",
        ),
        ("oci scw hcloud linode-cli", CHANGES, ""),
        ("nomad kamal", CHANGES, "plan logs details config audit"),
        (
            "kubectl oc",
            CHANGES,
            """logs config api-resources api-versions cluster-info port-forward proxy kustomize
            events project projects history can-i""",
        ),
        ("helm", CHANGES, "template env dependency package repo pull create verify history"),
        (
            "terraform tofu terragrunt pulumi",
            CHANGES,
            "plan preview init fmt output graph providers console pull select config about logs",
        ),
        ("heroku", CHANGES, "apps ps config logs releases addons domains certs pipelines local"),
        (
            "fly flyctl railway doctl eb amplify",
            CHANGES,
            "auth logs releases proxy link pull health",
        ),
        ("netlify wrangler shopify", CHANGES, "dev build logs link types watch init pull"),
        ("eas", CHANGES, "init pull"),
        ("sls serverless", CHANGES, "print package offline logs"),
        ("firebase", CHANGES, "serve use target init emulators:start emulators:exec"),
        ("supabase", CHANGES, "start stop init link gen services new serve dump pull test"),
        (
            "gh glab",
            CHANGES,
            """auth checks checkout clone watch download browse config alias logs trace item-list
            field-list""",
        ),
        ("stripe vault", CHANGES, "listen samples trigger retrieve logs print lookup"),
        ("rclone", CHANGES, "lsd lsl lsf lsjson size listremotes about tree config"),
    )
    for program in programs.split()
}
# How many of the first words can decide. For the others it's two.
_DEPTH = {"gcloud": 5, "az": 4, "oci": 4, "doctl": 3, "wrangler": 3, "scw": 3}
# These begin with a service, and say describe-instances. For others that's a name.
_SERVICES = ("aws", "az", "gcloud")
_VERBS = set(
    """get list describe show check print search filter assume lookup simulate estimate decode
    validate test head""".split()
)
# The other words that change something. After one of these an argument can't look like looking.
_ACTS_THERE = (_ACTS - {"run"}) | set(
    """rm mv put set unset restart reboot stop start patch replace undo import taint install upgrade
    uninstall down up rename enable invoke ssh scp""".split()
)
# Any other program sends something out when it is told to with one of these.
_OUT = set(
    """deploy redeploy publish unpublish release promote push upload submit gh-deploy yank
    funnel""".split()
)
_OUT_TOO = {"--push", "--deploy", "--upload"}  # as in docker build --push
_DELETING_WORD = re.compile(
    r"(delete|destroy|erase)(?![drs/\\])"
)  # also eraseDisk, but not deleted
_DELETING_OPTION = re.compile("--delete(-(secret-)?keys?)?")
_SWITCHES_ANYWAY = {"--discard-changes", "--force-create"}  # git switch
_ITS_FILES = set("checkout clean reset restore rm submodule switch".split())
# These take git's own way back, or another window's folder.
_PURGES = set("filter-branch filter-repo reflog gc prune update-ref worktree".split())
# A push adds to a branch with these options. With others it can overwrite or delete something on
# the server, go past the project's own check, or send a tag, and with that often a release.
_JUST_A_PUSH = re.compile(
    r"-[uqv]+|-o|--|--(set-upstream|force-with-lease(=.*)?|force-if-includes|quiet|verbose"
    r"|(no-)?progress|porcelain|atomic|push-option(=.*)?)"
)
# A tag, or a name that can't be read, or several, which may be tags. One that is called a branch is
# taken for one.
_MORE_THAN_A_BRANCH = re.compile(
    r"[+:].*|tag|(.*:)?(refs/)?tags/.*|v?\d+\.\d+.*|.*(?!\$?\{?\w*(?i:branch))[$`{*?\[].*"
)
# A branch that says that it goes live.
_GOES_LIVE = re.compile(r"(.*:)?(refs/)?(heads/)?(deploy|gh-pages|live|prod|production|release)")
_ITS_TEXT = re.compile("-[a-zA-Z]*[mFu]|--(message|file|local-user)")  # of git tag
_THIS_BRANCH = re.compile(
    r"\$\(git (branch --show-current|rev-parse --abbrev-ref HEAD|symbolic-ref (-q )?--short HEAD)\)"
)
_NOT_A_PLAIN_SERVER = re.compile(
    r".*[:/\\$].*"
    r"|(.*[-_.])?(heroku|dokku|prod(uction)?|deploy(ment)?|live|releases?)\d*([-_.].*)?",
    re.I,
)
# Settings with which a plain push goes somewhere else, or past the project's own check.
_WHERE_TO = re.compile(
    r"(remote|url)\.|push\.(?!autosetupremote)|branch\..*remote|core\.(hookspath|sshcommand)", re.I
)
_PULLS = [[kind, does] for kind in ("pr", "mr") for does in ("create", "merge")]
_A_PULL = re.compile(r"\w+://[^/]+/(.+?)(/-)?/(pull|merge_requests)/\d+.*")
_A_DISK = re.compile("of=/dev/(?!null|std)")
_ASKS_NOBODY = re.compile("--dangerously-.*|--yolo|--allow-all-tools|(.*=)?bypassPermissions")
_MAKE = set("make gmake just task rake gradle gradlew mvn mvnw nx turbo".split())
# But not these: such a word is a file, a text or a test for them. The first ones only look.
_READERS = set(
    """cat bat less more head tail grep egrep fgrep rg ls ll tree stat file wc sort uniq cut tr diff
    cmp comm echo printf test [ [[ true false : which type man cd pwd jq awk sleep date df du free
    uptime ps top uname whoami hostname id who netstat ss lsof journalctl dmesg printenv basename
    dirname realpath seq for in case""".split()
)
_TOOLS = _READERS | set(
    """ag eza mkdir touch cp mv ln chmod chown open code vim vi nvim nano emacs yq sed zip unzip tar
    gzip set unset function return select trap read kill pytest jest vitest mocha playwright cypress
    rspec phpunit eslint prettier biome ruff black mypy tsc shellcheck pdb perch
    notify-send""".split()
)
_LOCAL_TASK = re.compile(  # but test-and-deploy is more than a test
    r"(?!.*[-:_]and[-:_])(test|lint|check|verify)([-:_]|$)|build([-:_]release)?$"
)

# In the name of a script or a task. But release-notes doesn't release anything.
_ABOUT_IT = "notes|check|test|spec|dry|json|md"
_PUBLISHING = re.compile(
    r"(^|[-:._])(deploy|(un)?publish|release|ship|promote|push|upload|submit)"
    rf"(?![a-z]|ToMavenLocal|[-:_.]({_ABOUT_IT}))"
)
_DELETING = re.compile(
    r"(^|[-:._])(destroy|delete|drop|wipe|purge|nuke|tear-?down)"
    rf"(?![a-z]|[-:_.]({_ABOUT_IT}|cache|build|logs))"
)
_SENDING = re.compile(  # also money; and send-test-email does send one
    r"(^|[-:._])(send|invite|charge|refund)"
    r"(?![a-z]|[-:_.](dry|(test|spec|check)(\.\w+)?$))"
)
_FRAMEWORK = re.compile(
    r"\b(db|database|schema|ecto|migrat\w*)[ .:_-](drop|reset|push|wipe|clean|fresh|refresh|undo"
    r"|rollback|revert|down|downgrade|deploy|execute|flush)\b|\b(drop|reset|wipe)[:_-](db|database)\b"
    r"|\bmanage\.py (flush|migrate .* zero)|\balembic downgrade|\bflyway clean"
    r"|^(dbmate|goose) .*\b(drop|down|reset|rollback)\b"
)
_TRY_OUT = re.compile(r"--?dry-?run(=(?!none|false).*)?|--local")
_FETCHES = re.compile(r"\b(curl|wget|irm|iwr|invoke-webrequest|invoke-restmethod)\b", re.I)
_METHOD = re.compile(r"(::|\.)Delete\w*\s*\(", re.I)  # in PowerShell, of a file or a folder
_SQL = re.compile(  # also dropDatabase and deleteMany, but not updated_at
    r"(?i:\b(drop|delete|truncate|update|alter|insert|grant|revoke|remove))(?![a-z_])"
    r"|(?i:\breplace\s+into\b)|\b(find(One)?And|replaceOne|bulkWrite)"
)
_SQL_QUOTED = re.compile(  # and comments, but not an option like --command=
    r"""'(?:[^']|'')*'|"[^"]*"|--(?![\w-]{,40}=).*|/\*(?!!)(?:[\s\S]*?\*/|[\s\S]*)"""
)
_SQL_IN = re.compile(  # the option before such a text: psql -Atc, mysql -Ne, mongosh --eval
    r"-(-?(command|execute|eval|[qQ]uery|cmd)|[AabBnNqrsStwxX01]*[ceQ])(=|(?=\$|.*\s)|$)"
)
_SQL_UNSEEN = re.compile(  # a statement in a name, from another program or a file; $$ is a quote
    r"(\A|;)\s*\$(?!\w*\$)|(?m:^|;)[ \t]*(\\(ir?|include\w*|\.)\s|\.read\s|source\s+\S*[./])"
)
_LOCAL = re.compile(
    r"((https?://)?(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(:(\d+|\$\w+|\$\{\w+\}))?|:\d+)"
    r"([/?#]|$)",
    re.I,
)
_REMOTE = re.compile(r"\w+://|[^/\\]{2,}:")
_NAME = re.compile(r"\$(?:env:)?(?:(\w+)|\{(\w+)(?::-([^${}]*))?\})")  # also ${NAME:-this instead}
_AS_IT_IS = re.compile(r"[\w./:@+~-]+")  # the shell leaves such a word alone
_AS_IT_IS_OR_WILD = re.compile(r"[\w./:@+~*?!^\[\]-]+")
_CURL_WITH_A_WORD = "AbcCDeEhHKmoPQrtuUwxyYz"
_CURL_WITH_A_WORD_LONG = set(
    """header output max-time connect-timeout user user-agent cookie cookie-jar retry retry-delay
    write-out cacert cert key proxy referer range resolve config oauth2-bearer""".split()
)


class _Check:
    """One call. It follows folders and names as far as they are certain. `own`: the folders of the
    window, when that works alone: the one it was opened in, and the one it is in now."""

    def __init__(self, text: str, scratch: str, own: list[str] | None = None) -> None:
        self.text, self.scratch, self.shell = text, _real(scratch), ""
        self.alone, folders = own is not None, [_real(folder) for folder in own or [] if folder]
        # a window in the home folder has none of its own: there any project of the person counts
        above = not folders or _holds_everything(folders[0])
        self.own = [_project(p) or p for p in folders if not (above or _holds_everything(p))]
        places = (*TEMPORARY, os.environ.get("TMPDIR") or "")
        self.roots = {self.scratch, *map(_real, places)} - {""}
        self.tags: list[str] = []  # that this command makes
        self.branches: list[str] = []  # that it goes to
        self.names: dict[str, str] = {}  # what they surely stand for right now
        self.values: dict[str, list[str]] = {}  # and everything they are ever set to
        self.functions: set[str] = set()
        self.read = 0
        self.temporary = {
            name: os.environ.get(name) or None
            for name in ("TMPDIR", "TEMP", "TMP")
            if not re.search(rf"\b{name}\s*=", text)
        }

    def script(self, text: str, shell: str, cwd: str | None) -> str | None:
        """The first reason in a script. One inside another begins without names: the outer shell
        may have filled them in, or the inner one doesn't know them."""
        outer = self.names, self.shell
        self.names, self.shell = {}, shell
        readable = _THIS_BRANCH.sub("HEAD", text) if self.alone else text
        try:
            what = self.each(commands(readable, shell), cwd, text is self.text)
            method = shell == "PowerShell" and _METHOD.search(text)
            return what or (DELETES if method else None)
        except Unreadable:
            return UNREADABLE if _risky(text) else None
        finally:
            self.names, self.shell = outer

    def each(self, found: list[Command], cwd: str | None, outermost: bool) -> str | None:
        for command in found:
            for name, value in command.names.items():
                self.values.setdefault(name, []).append(value)
            if command.words[2:3] == ["in"]:  # for NAME in ...
                self.values.setdefault(command.words[1], []).extend(command.words[3:])
            if command.words[:1] == ["function"] or (command.then == "(" and self.shell == "Bash"):
                self.functions.update(command.words[-1:])
        starts = [_program(command.words[0]) if command.words else "" for command in found]
        moves = [i for i, c in enumerate(found) if starts[i] in _MOVE or _MOVE & {*c.words[1:]}]
        takes_in = bool(_TAKES_IN & {*starts})  # that can change the folder and the names, too
        there = len(found)  # up to here the folder is known
        walk = None
        if self.alone:  # then more depends on it
            sure = all(found[i].certain for i in moves) and all(c.then != "&" for c in found)
            lost = bool(moves and (self.functions or "CDPATH" in self.text))
            walk = _Walk(cwd, sure or not moves, takes_in or lost)
        if moves or takes_in:
            apart = any(command.then == "&" for command in found)  # then maybe not in this shell
            first = moves[:1] == [0] and not (takes_in or apart)
            cwd = self.folder(found[0], cwd) if first else None
        if moves[1:]:  # a loop or a function can come back to what stands before the second one
            once = all(command.certain for command in found[: moves[1] + 1])
            there = moves[1] if once and not self.functions else 0
        given = Counter(name for command in found for name in _given(command))
        loop, values = "", [""]  # the name in the loop around it, and what that stands for
        for i, command in enumerate(found):
            words = command.words
            if words[:1] in (["for"], ["done"]):
                self.names.pop(loop, None)
                certain = outermost and not takes_in
                loop, values = _loop(command, given, self.alone) if certain else ("", [""])
            here = cwd if i < there else None
            if walk:
                here = walk.step(command, i in moves, self.target(command))
            for value in values:
                if loop:
                    self.names[loop] = value
                what = self.judge(words, command, here) if words else None
                if what:
                    return what
            happens = command.certain and command.before in ("", ";", "\n") and not command.place
            if outermost and happens and command.then in ("", ";", "\n", "&&") and not takes_in:
                made = i > 0 and starts[i - 1] == "mktemp" and bool(found[i - 1].place)
                for name, value in command.names.items():
                    value = "/tmp/made" if made and value == "$" else self.filled(value)
                    # bash cuts it at a space, and names in names could grow without end
                    if given[name] == 1 and re.fullmatch(r"\S{,999}", value):
                        self.names[name] = value
        return None

    def folder(self, command: Command, cwd: str | None) -> str | None:
        """Where a cd leads, if it surely does."""
        target = self.filled(command.words[1]) if len(command.words) == 2 else "$"
        path = os.path.normpath(os.path.join(cwd or "", os.path.expanduser(target)))
        surely = command.certain and not command.place and command.then not in ("|", "|&")
        return path if surely and os.path.isabs(path) and os.path.isdir(path) else None

    def target(self, command: Command) -> str | None:
        """The folder in this cd, if it is one that can be read."""
        words = [*command.words, "~"] if len(command.words) == 1 else command.words
        plain = len(words) == 2 and _program(words[0]) in _MOVE - {"popd"} and words[1] != "-"
        path = os.path.expanduser(self.filled(words[1])) if plain else "$"
        return None if re.search(r"[$`*?\[{]", path) else path

    def filled(self, word: str) -> str:
        """With the names in it filled in, as far as they are known."""
        known = {**self.temporary, **self.names}

        def value(name: re.Match[str]) -> str:
            stands_for = known.get(name[1] or name[2], name[0])
            return stands_for or name[3] or (name[0] if stands_for is None else "")

        return _NAME.sub(value, word)

    def judge(self, words: list[str], command: Command, cwd: str | None) -> str | None:
        self.read += len(words)
        if self.read > 200_000:  # a long line can be read in too many ways
            raise Unreadable
        variable = re.fullmatch(r"\$\{?(\w+)\}?", words[0])
        values = self.values.pop(variable[1], []) if variable else []  # or C="$C -v" never ends
        for value in values:
            program = [*value.split(), *words[1:]]
            what = self.judge(program, command, cwd) if program else None
            if what:
                return what
        if variable and values:
            self.values[variable[1]] = values
        # a word with spaces can be code for another shell, which doesn't know these names
        args = [word if re.search(r"\s", word) else self.filled(word) for word in words[1:]]
        name = _program(words[0])
        if name in _SHELLS:
            return self.a_shell(name, args, command, cwd)
        if name in _TAKES_IN:
            return self.takes_in(args, cwd)
        if name == "ssh":
            return self.ssh(args, command)
        if name == "trap":  # that is mostly tidying up, so only what leaves this computer counts
            what = self.hands_on(_plain(args)[:1])
            return what if what in (PUSHES, PUBLISHES, SENDS, CHANGES) else None
        helps = args[-1:] in (["--help"], ["--version"]) or args == ["-h"]
        if helps and not name.endswith(".sh"):  # many scripts go ahead anyway
            return None
        if name in _DELETE:
            single = name in _ONE_BY_ONE and not any(map(_WHOLE_FOLDERS.fullmatch, args))
            return self.deletes(args, cwd, whole=not single)
        if name in _RUN_ANOTHER:
            return self.another(name, args, command, cwd)
        if name in ("find", "fd", "fdfind"):
            return self.find(args, command, cwd)
        if name == "rsync":
            return self.rsync(args, cwd)
        if name == "robocopy" and {"/mir", "/purge", "/mov", "/move"} & {*map(str.lower, args)}:
            return DELETES
        if name == "git":
            return self.git(args, cwd)
        if name in _ELSEWHERE:
            return self.elsewhere(name, args, command, cwd)
        if name in ("curl", "wget") and _web("iwr", args):
            return SENDS  # in PowerShell these can be other names for Invoke-WebRequest
        if name == "curl":
            return _curl(args)
        if name in ("wget", "http", "https", "xh", *_WEB):
            return _web(name, args)
        if name in _SEND:
            return None if name == "scp" and _comes_here(args) else SENDS
        if name in _DATABASES:
            return self.sql(name, args, command)
        if name == "osascript":
            text = " ".join([*args, command.stdin or ""])
            sends = re.search(r"\b(send|keystroke|click)\b", text, re.I)
            deletes = re.search(r"\b(delete|empty|remove|shell script)\b", text, re.I)
            return SENDS if sends else DELETES if deletes else None
        maybe_empty = variable and variable[1] not in self.names  # as in $DRY_RUN rm x
        if args and (maybe_empty or name in self.functions):  # as in run() { "$@"; }
            what = self.judge(args, command, cwd)
            if what or not maybe_empty:
                return what
        return self.any_other([words[0], *args], command, cwd)

    def any_other(self, words: list[str], command: Command, cwd: str | None) -> str | None:
        """A program without rules of its own. Its name and its words can still say it."""
        name, args = _program(words[0]), words[1:]
        called = _program(re.sub("(?<=[a-z0-9])(?=[A-Z])", "-", words[0]))  # sendAll is send-all
        if name in _TOOLS or _LOCAL_TASK.match(called):
            return None
        if name in _ALWAYS:
            return _ALWAYS[name]
        if self.shell == "PowerShell":
            if re.match("remove-(?!variable|module|job|ps|alias|event)", name):
                return DELETES
            if re.match("(?!get|select|(dis)?connect|test|find|set-azcontext)[a-z]+-(az|mg)", name):
                return CHANGES
        path, options = _path(args), {*args}
        first = (*_plain(args)[:1], *path[:2])
        said = {re.split("[:.]", word.lstrip("/"))[-1] for word in first}
        volumes = "down" in said and options & {"-v", "--volumes"}
        if name in _CONTAINERS and (volumes or said & {"rm", "rmi", "prune"}):
            return DELETES
        if name in _PACKAGES and said & {"uninstall", "remove", "purge", "autoremove"}:
            return DELETES
        a_disk = name.startswith(("mkfs", "newfs")) or any(map(_A_DISK.match, args))
        all_jobs = name == "crontab" and "-r" in options
        if a_disk or all_jobs or any(map(_DELETING_OPTION.fullmatch, args)):
            return DELETES
        if name in _AGENTS and any(map(_ASKS_NOBODY.fullmatch, args)):
            return UNASKED
        if _OUT_TOO & options:
            return PUBLISHES
        if name == "dotnet" and "publish" in said:  # into a folder, or where a profile says
            return PUBLISHES if re.search("PublishProfile|Registry", " ".join(args)) else None
        if _FRAMEWORK.search(" ".join([called, *path[:3]])):
            return DATABASE
        tries_out = any(map(_TRY_OUT.fullmatch, args))
        if _PUBLISHING.search(called):  # npm keeps that option for itself when it runs a script
            honest = name in ("publish", "semantic-release")
            return None if tries_out and honest else PUBLISHES
        tasks = [word for word in args if word[:1] != "-" or word[:8] == "--target"]
        tasks = [word.split("=")[-1] for word in tasks] if name in _MAKE else []
        if any(map(_PUBLISHING.search, tasks)):
            return PUBLISHES
        if any(map(_DELETING.search, [called, *tasks])):
            return DELETES
        if any(map(_SENDING.search, [called, *tasks])):
            return SENDS
        if path and _LOCAL_TASK.match(path[0]):  # as in cargo test deploy
            return None
        what = self.inside(args, command, None if self.alone else cwd)  # it may run elsewhere
        if what or tries_out:
            return what
        if _OUT & said:
            return PUBLISHES
        if any(re.match("send(?![a-z])", word) for word in said):
            return SENDS
        return DELETES if any(map(_DELETING_WORD.match, said)) else None

    def inside(self, args: list[str], command: Command, cwd: str | None) -> str | None:
        """`docker exec web rm x`, `op run -- npm run deploy`: which of the words is the program
        can't be told, so each one that may be is tried."""
        starts = [i for i, word in enumerate(args) if word in ("--", "run", "exec")]
        if not starts:
            return None
        rest = args[(args.index("--") if "--" in args else starts[0]) + 1 :]
        for before, i in zip(["", *rest], range(len(rest))):
            option = rest[i][:1] == "-" or (before[:1] == "-" and "=" not in before)
            what = None if option else self.judge(rest[i:], command, cwd)
            if what:
                return what
        return None

    def another(self, name: str, args: list[str], command: Command, cwd: str | None) -> str | None:
        """`sudo -u me rm x` runs rm. Which words belong to sudo itself can't be told from here, so
        every word that may be the program is tried."""
        if name == "command" and args[:1] in (["-v"], ["-V"]):
            return None
        if args[:1] == ["--unregister"]:  # for wsl that's a whole Linux
            return DELETES
        if name in _CODE:
            if "$" in args[:2] and _FETCHES.search(self.text):
                return HANDED  # as in python3 -c "$(curl ...)"
            if _code(name, args):
                return None
            if command.before in ("|", "|&") and _plain(args) in ([], ["$"]):
                return HANDED
        if args[:1] == ["rm"] and name in ("npm", "pnpm", "yarn", "bun"):
            return None  # a package, which can be installed again
        if self.alone and name in ("adb", "tmux", "screen", "wsl"):  # in another place, too
            cwd = None
        if name in ("xargs", "gxargs", "parallel") and "{}" not in "".join(args):
            args = [*args, "$"]  # what comes through the pipe is added at the end
        after_option = False
        for i, word in enumerate(args):
            if word.startswith("-"):
                after_option = True
            elif re.search(r"\s", word):  # a whole command
                what = self.script(word, "Bash", cwd)
                if what:
                    return what
            elif not _BETWEEN.fullmatch(word):
                what = self.judge(args[i:], command, cwd)
                text = _program(word) == "echo"  # is all that follows
                if what or text or not after_option or args[i - 1] == "-m":  # as in python -m
                    return what
                after_option = False
        return None

    def hands_on(self, words: list[str]) -> str | None:
        """A command for another program to run: in one word, or as it is."""
        return self.script(words[0] if len(words) == 1 else shlex.join(words), "Bash", None)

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
            elif re.fullmatch("-[a-z]*c", option):
                name = "".join(following[:1])
                made = re.fullmatch(r"\$\{?(\w*)\}?", name)  # by a $(command), or who knows where
                unknown = made and made[1] not in self.values
                return HANDED if unknown else self.script(name, inner, cwd)
            elif windows and re.match("-(ex|ep|w|v|o|if|inp|conf|set|cus)", option):
                value = True
            elif re.fullmatch("//?[a-z](:.*)?", option):  # one of cmd's own
                continue
            elif option == "-n":  # it only checks how the script is written
                return None
            elif word == "$":  # as in bash <(curl ...)
                return HANDED
            elif option == "-s":  # what follows is for the script, which comes from outside
                break
            elif re.fullmatch("[-+][a-z]*o|--(rc|init-)file", option):  # as in -o pipefail
                value = True
            elif option[:1] not in "-+":  # a script; its name can say what it does
                return self.judge(args[i:], command, cwd)
        if command.stdin is not None:
            return self.script(command.stdin, inner, cwd)
        script = [file for sign, file in command.files if sign == "<"]
        return self.judge(script, command, cwd) if script else HANDED if command.fed else None

    def takes_in(self, args: list[str], cwd: str | None) -> str | None:
        """eval, source and PowerShell's own, which run something in this same shell."""
        text = " ".join(args)
        if re.search(r"(^|\s)\$(\s|$)", text) and _FETCHES.search(self.text):
            return HANDED  # as in source <(curl ...)
        if not args:
            return HANDED  # as in irm ... | iex
        return self.script(text, self.shell, cwd)

    # somewhere else

    def elsewhere(
        self, name: str, args: list[str], command: Command, cwd: str | None
    ) -> str | None:
        what, own = _ELSEWHERE[name]
        if not args:  # vercel deploys then, and redis-cli does what it reads
            return what if name == "vercel" or command.fed or command.stdin else None
        if _path(args)[:2] == ["db", "reset"]:  # also with --local, where the data is as gone
            return DATABASE
        if "--no-backup" in args:  # supabase stop
            return DELETES
        its_own = args[: args.index("--")] if "--" in args[:-1] else args
        if any(map(_TRY_OUT.fullmatch, its_own)):
            return None
        if len(its_own) < len(args):  # kubectl exec, doppler run
            words = args[len(its_own) + 1 :]
            there = CHANGES if name in ("kubectl", "oc") and not _only_looks(words) else None
            return self.judge(words, command, cwd) or there
        if {"cp", "copy", "sync", "rsync"} & {*_plain(args)} and _comes_here(args):
            same = {"--delete", "-d"} & {*args} or (name == "rclone" and "sync" in args)
            return self.deletes(_path(args)[-1:], cwd) if same else None
        path = _path(args) or [word[2:] for word in args if word[:2] == "--"]
        if self.alone and path[:2] in _PULLS and not any(w.startswith("--admin") for w in args):
            return None if self.its_own_pull(args, cwd) else what
        if path[:1] == ["api"]:
            return self.api(args, command.stdin)
        if ":".join(path[:2]) in own:
            return None
        for i, word in enumerate(path[: _DEPTH.get(name, 2)]):
            last = word.split(":")[-1].lower()  # as in config:set, or GET for redis
            verb = last.replace("batch-", "").split("-")[0]
            service = name in _SERVICES
            if {word, last} & (_LOOKS | own) or (service and verb in _VERBS):
                return self.sql(name, args, command) if word == "query" else None
            if verb in _ACTS_THERE and not (service and i == 0):  # as in aws transfer
                break
        return PUBLISHES if (_OUT - {"push", "release"}) & {*path[:2]} else what

    def its_own_pull(self, args: list[str], cwd: str | None) -> bool:
        """Whether this pull request belongs to the window's project."""
        named = re.findall(r"\bGH_REPO=[\"']?([^\s\"';|&]+)", self.text)
        for word, following in zip(args, [*args[1:], ""]):
            pull = _A_PULL.fullmatch(word)
            option = re.match("-R=?|--repo(=|$)", word)
            named.append(pull[1] if pull else (word[option.end() :] or following) if option else "")
        named = [repository for repository in named if repository]
        if not named:
            return self.may_push(cwd)
        return all(map(self.its_repository, named))

    def its_repository(self, name: str) -> bool:
        """One that the window's project knows. In the home folder a window has to name it, so there
        every name is fine."""
        return not self.own or any(_knows(own, name) for own in self.own)

    def ssh(self, args: list[str], command: Command) -> str | None:
        """On another computer only what just looks goes without a yes."""
        host = shares = False
        while args and (args[0][:1] == "-" or not host):
            host = host or args[0][:1] != "-"
            shares = shares or bool(re.match("-[a-zA-Z]*R", args[0]))
            args = args[2 if re.fullmatch("-[bcDEeFIiJLlmOopQRSWw]", args[0]) else 1 :]
        if shares:  # a server of this computer
            return PUBLISHES
        if command.fed:
            return SENDS
        text = " ".join(args) or command.stdin or ""
        what = self.script(text, "Bash", None)
        looks = all(_only_looks(one.words, one.files) for one in commands(text, "Bash"))
        return what or (None if looks else CHANGES)

    # files

    def deletes(self, args: list[str], cwd: str | None, whole: bool = True) -> str | None:
        """`whole`: a folder goes with all that is in it."""
        if self.shell == "PowerShell":  # its options have values, and those of cmd begin with /
            valued = re.compile("-(erroraction|ea|warningaction|exclude|include|filter)", re.I)
            pairs = zip(["", *args], args)
            args = [w for before, w in pairs if not valued.fullmatch(before)]
            args = [w for w in args if not re.fullmatch("/[a-z](:.*)?", w, re.I)]
        targets = [target for word in _plain(args) for target in _each_of(word)]
        fine = all(self.throwaway(t, cwd) or self.of_a_project(t, cwd, whole) for t in targets)
        return None if targets and fine else DELETES

    def of_a_project(self, path: str, cwd: str | None, whole: bool) -> bool:
        """In a window that works alone: whether this is surely a part of its git project, or a
        single file in its folder."""
        if not self.alone:
            return False
        if not re.search(r"(?<![${\w])HOME\b", self.text):
            path = re.sub(r"^\$(HOME\b|\{HOME\})", lambda _: os.path.expanduser("~"), path)
        path = os.path.expanduser(self.filled(path))
        if self.shell == "PowerShell":
            path = path.replace("\\", "/")
        if cwd is None and not os.path.isabs(path):
            return False
        parts, called = path.replace(os.sep, "/").split("/"), ""
        for i, part in enumerate(parts):
            unknown = re.search(r"[$`{]", part)
            if not (unknown or re.search(r"[*?\[]", part)):
                continue
            if ".." in parts[i:] or (unknown and (whole or i == 0)):  # that can lead anywhere
                return False
            everything = re.fullmatch(_EVERYTHING, re.sub(r"\[[^\]]+\]", "?", part))
            whole = whole or bool(everything)
            called = "" if unknown or everything else part.replace("[^", "[!")
            parts = [*parts[:i], "x" if unknown else "" if everything else part]
            break
        folder, name = os.path.split(os.path.join(cwd or "", "/".join(parts) or "."))
        if re.search(r"\bln\b", self.text) and not os.path.isdir(folder):
            return False  # that may be a link which this command makes
        full = os.path.normpath(os.path.join(_real(folder), name))  # of a link only the link goes
        if ".git" in full.split(os.sep):
            return full.endswith(".lock")
        if called and fnmatchcase(".git", called) and _has_git(os.path.dirname(full)):
            return False
        if whole and _hold_git(glob(full) if called else [full]):
            return False
        its_folder = any(_inside(full, own) and not _main_folder(own) for own in self.own)
        return self.mine(os.path.dirname(full)) or (its_folder and not whole)

    def mine(self, folder: str | None) -> bool:
        """Whether this folder is in the window's git project, in a worktree of it, or in a project
        inside of the window's own folder. For a window in the home folder that's any project of the
        person. A copy among its temporary files is its own, too."""
        project = _project(_real(folder or ""))
        if any(_inside(project, root) for root in self.roots):
            return True
        whole = _belongs_to(project)
        if not self.own:
            return _by_the_person(whole)
        return any(own in (project, whole) or _inside(project, own) for own in self.own)

    def may_push(self, cwd: str | None) -> bool:
        """Also where it can't tell, and where no project is: git says so itself, and nobody has to
        wait for that."""
        return self.mine(cwd) or not _in_git(_real(cwd or ""))

    def throwaway(self, path: str, cwd: str | None) -> bool:
        """Something temporary or generated, once names, links and `..` are followed."""
        path = os.path.expanduser(self.filled(path))
        if self.shell == "PowerShell":
            path = path.replace("\\", "/")
            if path.lower().startswith("env:"):  # a name, not a file
                return True
        if path[:1] in ("$", "`", "{"):  # wherever it is, this is what it's called
            return _generated(re.split(r"[/\\]", path.rstrip("/\\"))[-1])
        unknown = re.search(r"[*?\[{$`]", path)
        cut = re.split(r"[/\\]", path[: unknown.start()])[-1] if unknown else ""
        start = unknown.start() - len(cut) if unknown else len(path)
        fixed, wild = path[:start], re.split(r"[/\\]", path[start:])
        if ".." in wild:
            return False
        if cwd is None and not os.path.isabs(fixed):
            parts = os.path.normpath(fixed).split(os.sep)
        else:
            full = os.path.realpath(os.path.join(cwd or "", fixed))
            if full in self.roots:  # not all of it, but the window's own folder may go
                called = re.sub(r"\$(\w+|\{\w*\})?|[*?]", "", wild[0])
                return full == self.scratch or bool(called)
            if any(full.startswith(root + os.sep) for root in self.roots):
                return True
            parts = os.path.relpath(full, _real(cwd or "/unknown")).split(os.sep)
        if ".." in parts and "DerivedData" not in parts:  # that one is Xcode's wherever it is
            parts = parts[-1:]  # outside the project only the thing itself counts
        return any(map(_generated, (*parts, *wild)))

    def find(self, args: list[str], command: Command, cwd: str | None) -> str | None:
        first = next((i for i, word in enumerate(args) if word[:1] in ("-", "(", "!")), len(args))
        roots = args[:first] or ["."]
        acts = [i for i, word in enumerate(args) if word == "-delete" or word in _FOR_EACH]
        pairs = zip(args[: min(acts, default=0)], args[1:])  # a -name after that comes too late
        names = [name for word, name in pairs if word in ("-name", "-iname")]
        if len(names) == 1 and not {"-o", "-or", ",", "!", "-not"} & {*args}:
            roots = [f"{root}/{names[0]}" for root in roots]
        what = self.deletes(roots, cwd) if "-delete" in args else None
        if what:
            return what
        for i, word in enumerate(args):
            if word in _FOR_EACH:
                for root in roots:
                    inner = [part.replace("{}", root) for part in args[i + 1 :]]
                    ends = [j for j, part in enumerate(inner) if part in (";", "+")]
                    inner = inner[: ends[0]] if ends else inner
                    what = self.judge(inner, command, cwd) if inner else None
                    if what:
                        return what
        return None

    def rsync(self, args: list[str], cwd: str | None) -> str | None:
        if any(re.fullmatch("--dry-run|-[a-zA-Z]*n[a-zA-Z]*", word) for word in args):
            return None
        valued = "-[a-zA-Z]*[efBMT]|--(rsh|(ex|in)clude.*|filter|port|ch.*|.*-(from|dir|file|dest))"
        pairs = zip(["", *args], args)
        places = [w for before, w in pairs if w[:1] != "-" and not re.fullmatch(valued, before)]
        target = places[-1:]
        if any(map(_REMOTE.match, target)):
            return SENDS
        if any(word.startswith("--remove-source") for word in args):
            return DELETES
        deletes = any(word.startswith("--del") for word in args)
        return self.deletes(target, cwd) if deletes else None

    def sql(self, name: str, args: list[str], command: Command) -> str | None:
        """Text for a database that changes something there, or that can't be seen from here."""
        if command.fed or any(w.startswith(("-f", "--file", "-InputFile")) for w in args):
            return DATABASE
        texts = [command.stdin or ""]
        if name in ("sqlite", "duckdb", "bq") and len(_plain(args)) > 1:  # after its file
            texts += args[-1:]
        for word, after in zip(args, [*args[1:], ""]):
            option = _SQL_IN.match(word)
            if option or (word == "-q" and name in ("clickhouse-client", "snowsql", "sqlcmd")):
                texts.append((option and word[option.end() :]) or after)
        for text in texts:
            if any(_SQL_UNSEEN.search(one) or _changes(one) for one in self.stands_for(text)):
                return DATABASE
        return DATABASE if any(map(_changes, args)) else None

    def api(self, args: list[str], stdin: str | None) -> str | None:
        """`gh api` and `glab api`, which can do anything there."""
        text = " ".join(args)
        method = re.search(r"(?:^| )(?:-X|--method)[ =]?(\S+)", text)
        if method:
            return None if method[1].upper() == "GET" else CHANGES
        if "graphql" in args:
            query = [
                one for word in args if word[:6] == "query=" for one in self.stands_for(word[6:])
            ]
            unseen = any(one[:1] == "$" for one in query) and "<<" not in self.text
            unseen = unseen or (stdin is None and bool(re.search("=@|--input", text)))
            return CHANGES if unseen or re.search(r"\bmutation\b", self.text) else None
        return CHANGES if re.search(r"(?:^| )(-[fF]|--(raw-)?field|--input)", text) else None

    def stands_for(self, text: str) -> list[str]:
        """A text that is nothing but a name can be all that this name is ever set to."""
        name = re.fullmatch(r"\s*\$\{?(\w+)\}?\s*", text)
        values = (name and self.values.get(name[1])) or [text]
        self.read += len(values)
        return values

    # git

    def git(self, args: list[str], cwd: str | None) -> str | None:
        takes_a_word = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env")
        settings: list[str] = []
        while args and args[0].startswith("-"):
            if args[0] in ("-c", "--config-env"):
                settings += args[1:2]
            if args[0] == "-C":
                path = os.path.join(cwd or "", os.path.expanduser("".join(args[1:2])))
                cwd = path if os.path.isabs(path) and "$" not in path else None
            elif args[0].startswith(("--git-dir", "--work-tree")):
                cwd = None
            args = args[2 if args[0] in takes_a_word else 1 :]
        if not args:
            return None
        verb, options, plain = args[0], set(args[1:]), _plain(args[1:])
        letters = {ch for word in options if re.fullmatch("-[a-zA-Z]+", word) for ch in word}
        force = "f" in letters or "--force" in options
        dry = "n" in letters or "--dry-run" in options
        order = plain[:1]
        if verb == "tag":
            pairs = zip(args, args[1:])
            self.tags += _plain([w for before, w in pairs if not _ITS_TEXT.fullmatch(before)])[:1]
        if verb in ("checkout", "switch"):
            self.branches += order
        if verb == "push" or (verb in ("lfs", "subtree") and order == ["push"]):
            fine = self.alone and verb == "push" and self.may_push(cwd)
            fine = fine and not any(map(_WHERE_TO.match, settings))
            return None if dry or (fine and self.adds_to_a_branch(args[1:], cwd)) else PUSHES
        if self.alone and _leads_elsewhere(verb, plain):
            return WHERE_TO
        if verb == "send-email":
            return SENDS
        if verb == "submodule" and order == ["foreach"]:
            rest = args[args.index("foreach") + 1 :]
            return self.hands_on(list(dropwhile(lambda word: word.startswith("-"), rest)))
        if verb == "bisect" and order == ["run"]:
            return self.hands_on(args[args.index("run") + 1 :])
        if verb == "rebase":
            words = [w for a in args for w in (a.split("=", 1) if a[:7] == "--exec=" else [a])]
            steps = [word for before, word in zip(words, words[1:]) if before in ("-x", "--exec")]
            return next(filter(None, (self.hands_on([step]) for step in steps)), None)
        if verb == "checkout":
            new = letters & {"b", "t"} or options & {"--orphan", "--track"}
            path = os.path.join(cwd, *order) if cwd else ""
            a_file = os.path.exists(path) if path else "." in os.path.basename("".join(order))
            files = args[-1] != "--" and "--" in options or "." in plain or len(plain) > 1
            lost = force or "B" in letters or (not new and bool(files or (order and a_file)))
        elif verb == "restore":
            staged = "S" in letters or "--staged" in options
            lost = not staged or "W" in letters or "--worktree" in options
        else:
            hard = any(
                len(o) > 2 and ("--hard".startswith(o) or "--merge".startswith(o)) for o in options
            )
            lost = {
                "branch": "D" in letters or force,
                "clean": not dry,
                "rm": force and not dry,  # without it git keeps a file that was changed
                "reset": hard,
                "switch": force or "C" in letters or bool(options & _SWITCHES_ANYWAY),
                "stash": order in (["drop"], ["clear"]),
                "submodule": order == ["deinit"] and force,
                "tag": "d" in letters or "--delete" in options,
                "worktree": order == ["remove"] and force,
                "reflog": order in (["expire"], ["delete"]),
                "gc": any(word.startswith("--prune=") for word in options),
                "prune": not dry,
                "update-ref": "d" in letters,
                "filter-branch": True,
                "filter-repo": True,
            }.get(verb, False)
        if verb == "worktree":  # its folder goes, wherever git was called
            lost = lost and not (plain[1:] and all(self.throwaway(p, cwd) for p in plain[1:]))
        elif lost and cwd and self.throwaway(cwd, cwd):
            lost = verb not in _ITS_FILES and _linked(cwd)
        purges = verb in _PURGES or order == ["clear"] or (verb == "clean" and letters & {"x", "X"})
        if self.alone and not purges and self.mine(cwd):
            return None
        return THROWS_AWAY if lost else None

    def adds_to_a_branch(self, args: list[str], cwd: str | None) -> bool:
        """A plain push, to a server that the project knows by name."""
        pairs = zip(["", *args], args)
        args = [word for before, word in pairs if before not in ("-o", "--push-option")]
        server, *names = _plain(args) or [""]
        project = _project(_real(cwd or ""))
        this_one = not names or {"HEAD", "@"} & {*names}
        on = [*self.branches, _on_branch(project)] if this_one else []
        return (
            all(_JUST_A_PUSH.fullmatch(word) for word in args if word[:1] == "-")
            and not _NOT_A_PLAIN_SERVER.fullmatch(server)
            and not any(map(_MORE_THAN_A_BRANCH.fullmatch, names))
            and not any(map(_GOES_LIVE.fullmatch, [*names, *on]))
            and not any(self.is_a_tag(name.split(":")[0], project) for name in names)
        )

    def is_a_tag(self, name: str, project: str) -> bool:
        """It has one with this name, or gets it in the same command."""
        return name in self.tags or _has_tag(project, name)


class _Walk:
    """Follows the folder from command to command. `sure`: each cd is one that happens, and in this
    shell. `lost`: something else may change the folder at any time."""

    def __init__(self, cwd: str | None, sure: bool, lost: bool) -> None:
        self.sure, self.lost = sure, lost
        self.now: dict[Place, str | None] = {(): cwd if sure else None}
        self.after: dict[Place, str | None] = {}  # what follows a cd with && comes after it

    def step(self, command: Command, moves: bool, target: str | None) -> str | None:
        """Where this command runs, if that's certain."""
        place = command.place
        if self.lost:
            return None
        if place not in self.now:  # a subshell begins where the shell around it is
            self.now[place] = self.now.get(place[:-1])
        if command.before not in ("&&", "|", "|&"):
            self.after.pop(place, None)
        here = self.after.get(place, self.now[place])
        if moves and command.then not in ("|", "|&"):  # there it only moves itself
            piped = command.before in ("|", "|&")  # and at the end of a pipe only zsh's stays moved
            path = os.path.normpath(os.path.join(here or "", target)) if target else ""
            leads = path if os.path.isabs(path) and not piped else None
            happens = command.before in ("", ";", "\n")
            certain = self.sure and happens and leads and os.path.isdir(leads)
            self.after[place], self.now[place] = leads, leads if certain else None
        return here


def _program(word: str) -> str:
    """rm for /bin/rm, python for python3.12, vercel for vercel@latest, git for git.exe or $GIT, eas
    for eas-cli, railway for @railway/cli. Lower case, because /bin/RM is rm on a Mac."""
    word = re.sub(r"^@([\w-]+)/cli(?=@|$)", r"\1", word)
    name = re.split(r"[/\\]", word)[-1].strip("${}=").lower()
    name = re.sub(r"(?<=.)@.*|\.(exe|cmd|bat)$", "", name)
    name = re.sub(r"(?<=[a-z])[\d.]+$", "", name)
    short = re.sub("-(cli|tools)$", "", name)
    return short if short in _ELSEWHERE else name


def _code(name: str, args: list[str]) -> bool:
    """Whether the command holds code in another language, or only has a script checked."""
    if (name, *args[:1]) in (("php", "-r"), ("deno", "eval")):
        return True
    for before, word in zip(["", *args], args):
        if re.fullmatch("-[a-z]{0,4}[ecp]|--(eval|print|check)", word):
            return True
        script = word[:1] != "-" and (before[:1] != "-" or re.search(r"\.\w+$", word))
        if script or word == "-m":  # what follows is for that one
            return False
    return False


def _plain(args: list[str]) -> list[str]:
    return [word for word in args if not word.startswith("-")]


def _path(args: list[str]) -> list[str]:
    """Without the options, and without what may be the value of one."""
    pairs = zip(["", *args], args)
    return [w for before, w in pairs if w[:1] != "-" and (before[:1] != "-" or "=" in before)]


def _each_of(word: str) -> list[str]:
    """`{a,b}/dist` stands for two."""
    one = re.fullmatch(r"([^{}]*)\{([^{}]*,[^{}]*)\}([^{}]*)", word)
    return [f"{one[1]}{part}{one[3]}" for part in one[2].split(",")] if one else [word]


def _real(path: str) -> str:
    return os.path.realpath(path) if path else ""


def _inside(path: str, folder: str) -> bool:
    return path.startswith(folder.rstrip(os.sep) + os.sep) and path != folder


def _has_git(folder: str) -> bool:
    return os.path.lexists(os.path.join(folder, ".git"))


def _hold_git(folders: list[str]) -> bool:
    """Whether one of them is a git project or has one in it, where another window may work. After
    so many files it stops looking, and then there may be one."""
    left = _ENOUGH
    while folders and left > 0:
        left -= 1
        with suppress(OSError), os.scandir(folders.pop()) as found:
            for one in found:
                left -= 1
                if one.name == ".git" or left <= 0:
                    return True
                if one.is_dir(follow_symlinks=False) and not _generated(one.name):
                    folders.append(one.path)
    return bool(folders)


def _git_folder(project: str, shared: bool = True) -> str:
    """Where git keeps what it knows about this project. A worktree shares that of another one, but
    has a branch of its own."""
    place = os.path.join(project, ".git")
    with suppress(OSError, ValueError):
        if os.path.isfile(place):
            place = os.path.join(project, _read(place).partition("gitdir:")[2].strip())
            if shared:
                place = os.path.join(place, _read(os.path.join(place, "commondir")).strip())
    return _real(place)


def _git_says(project: str, file: str) -> str:
    """What stands in one of git's own files, or nothing."""
    with suppress(OSError, ValueError):
        return _read(os.path.join(_git_folder(project), file))
    return ""


def _on_branch(project: str) -> str:
    with suppress(OSError, ValueError):
        head = _read(os.path.join(_git_folder(project, shared=False), "HEAD"))
        return head.partition("refs/heads/")[2].strip()
    return ""


def _belongs_to(project: str) -> str:
    """Of a worktree: the project that it was made from."""
    folder, name = os.path.split(_git_folder(project)) if project else ("", "")
    return folder if name == ".git" else project


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as file:
        return file.read()


def _has_tag(project: str, name: str) -> bool:
    packed = f" refs/tags/{name}\n" in _git_says(project, "packed-refs")
    return packed or bool(_git_says(project, f"refs/tags/{name}"))


def _knows(project: str, repository: str) -> bool:
    """Whether one of the servers in the project's settings is this repository."""
    name = "/".join(re.split("[/:]", re.sub(r"\.git$", "", repository))[-2:])
    known = rf"^\s*url\s*=.*[/:]{re.escape(name)}(\.git)?/?\s*$"
    return bool(re.search(known, _git_says(project, "config"), re.I | re.M))


def _leads_elsewhere(verb: str, plain: list[str]) -> bool:
    """With that the next push could go anywhere, and nobody would be asked. A server that is a
    folder on this computer is fine."""
    if verb == "config":
        return any(map(_WHERE_TO.match, plain[:-1]))
    known = not any(_REMOTE.match(word) or re.search(r"[$`]", word) for word in plain[1:])
    adds = plain[:1] in (["add"], ["set-url"]) and not known
    return verb == "remote" and (adds or plain[:1] == ["rename"])


def _by_the_person(project: str) -> bool:
    """A project in the home folder, but not a program that was installed with git, like ~/.nvm."""
    person = _real(os.path.expanduser("~"))
    if not _inside(project, person):
        return False
    place = person
    for part in os.path.relpath(project, person).split(os.sep):
        place = os.path.join(place, part)
        if part[:1] == "." or part in ("Library", "AppData"):
            return False
        if _has_git(place):  # what is in it is its own business, like .claude/worktrees
            break
    return True


def _main_folder(folder: str) -> bool:
    """One like ~/Documents, or one in which a program keeps its things."""
    person = _real(os.path.expanduser("~"))
    way = os.path.relpath(folder, person).split(os.sep) if _inside(folder, person) else [""]
    return way in _MAIN_FOLDERS or way[0] in ("Library", "AppData") or way[0][:1] == "."


def _holds_everything(folder: str) -> bool:
    """The home folder, or one above it."""
    person = _real(os.path.expanduser("~"))
    return folder == person or _inside(person, folder)


def _in_git(folder: str) -> str:
    """The folder with the .git that belongs to this one."""
    while folder and not _has_git(folder):
        folder, before = os.path.dirname(folder), folder
        if folder == before:
            return ""
    return folder


def _project(folder: str) -> str:
    """The git project that this folder is in. A home folder kept in git is none."""
    folder = _in_git(folder)
    return "" if _holds_everything(folder) else folder


def _generated(name: str) -> bool:
    return name in _GENERATED or name.endswith((".pyc", ".egg-info", ".tsbuildinfo"))


def _given(command: Command) -> Iterator[str]:
    """The names it sets or may set, as `read NAME` does."""
    yield from command.names
    for word in command.words:
        name = re.fullmatch(r"(\w+)(\[.*|\+?=.*)?", word, re.S)
        if name:
            yield name[1]


def _loop(command: Command, given: Counter[str], wild: bool) -> tuple[str, list[str]]:
    """The name in `for NAME in a b; do`, and everything it stands for there, if that's certain.
    `wild`: a wildcard may stay as it is."""
    words = command.words
    named = words[2:3] == ["in"] and given[words[1]] == 1 and command.then in (";", "\n")
    certain = _AS_IT_IS_OR_WILD if wild else _AS_IT_IS
    if named and 3 < len(words) < 100 and all(map(certain.fullmatch, words[3:])):
        return words[1], words[3:]
    return "", [""]


def _risky(text: str) -> bool:
    """For a command that can't be read: whether any word in it could be a reason."""
    words = {*re.findall(r"[\w-]+", text.lower())}
    others = "clean reset restore checkout drop truncate curl wget ssh vercel".split()
    return bool(words & (_DELETE | _SEND | _ACTS_THERE | _OUT | {*others}))


def _comes_here(args: list[str]) -> bool:
    """Whether it copies something from elsewhere to this computer."""
    last = [*_path(args)[-1:], *_plain(args)[-1:]]  # the option before it may have a value or not
    return any(map(_REMOTE.match, _plain(args))) and not any(map(_REMOTE.match, last))


def _linked(folder: str) -> bool:
    """A git worktree whose branches, tags and stashes are those of a repository elsewhere."""
    folder = _in_git(folder)
    return bool(folder) and os.path.isfile(os.path.join(folder, ".git"))


def _changes(text: str) -> bool:
    """SQL that changes something. What stands in quotes or in a comment doesn't."""

    def kept(part: re.Match[str]) -> str:
        unfinished = part[0].startswith("/*") and not part[0].endswith("*/")
        return part[0] if unfinished or part[0][0] == '"' else " "

    if not re.search(r"\\'|\bexecute\b", text, re.I):  # there a quote goes on, or is a command
        text = _SQL_QUOTED.sub(kept, text)
    return bool(_SQL.search(text))


def _all_look(text: str, shell: str) -> bool:
    try:
        return all(_only_looks(one.words, one.files) for one in commands(text, shell))
    except Unreadable:
        return False


def _only_looks(words: list[str], files: Iterable[tuple[str, str]] = ()) -> bool:
    if any(">" in sign and not re.fullmatch(r"/dev/null|\d|-", file) for sign, file in files):
        return False
    words = words[1:] if words[:1] == ["sudo"] else words
    if not words:
        return True
    name = _program(words[0])
    if name in _SHELLS and "-c" in words[:-1]:
        inner = commands(words[words.index("-c") + 1], "Bash")
        return all(_only_looks(one.words, one.files) for one in inner)
    if name == "find":  # what it does with what it finds could be anything
        return not _FOR_EACH & {*words}
    looks = (_LOOKS | {"logs", "ps", "images"}) & {*words[1:3]}
    return name in _READERS or (name not in _TOOLS and bool(looks))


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
        places = [word for word in plain if "/" in word] or plain
        return _sends(given[1] if given else "", data, places[:1])
    if name == "wget":
        given = re.search(r"--method[ =](\w+)", text)
        return _sends(given[1] if given else "", "--post-" in text, plain)
    methods = ("get", "head", "options", "post", "put", "patch", "delete")
    method = plain.pop(0) if plain and plain[0].lower() in methods else ""
    data = any(re.match(r"[^=:@/]+(:?=(?!=)|@)", word) for word in plain[1:])
    return _sends(method, data, plain[:1])


def _sends(method: str, data: bool, places: list[str]) -> str | None:
    if not data and method.upper() in ("", "GET", "HEAD", "OPTIONS"):
        return None
    return None if places and all(map(_LOCAL.match, places)) else SENDS
