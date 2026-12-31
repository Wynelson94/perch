"""Where Perch keeps its data and its logs, and the key of the windows.

That key is a random value in a file only this account can read. The page has another one, which the
server makes up each time it starts and keeps in memory only.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from typing import IO, Callable

# On Windows a folder is as private as the one it is in, which is the person's own. There Python
# 3.12.4 and newer read 0o700 as "only who makes it": what is made in an administrator's window
# would then be closed to the same person's other windows.
ONLY_ME = 0o777 if os.name == "nt" else 0o700


def place() -> Path:
    return Path(os.environ.get("PERCH_HOME") or Path.home() / ".perch")


def home() -> Path:
    path = place()
    path.mkdir(mode=ONLY_ME, parents=True, exist_ok=True)
    return path


def unusable(error: Exception) -> str:
    """What the person reads when this folder doesn't work."""
    return f"{place()} can't be used: {getattr(error, 'strerror', None) or error}."


def run_file(pid: int, kind: str) -> Path:
    """A small file about one window. `posts`: post text has entered it, so the safety catch is on.
    `typed`: except in this turn, which someone started by typing. `turn`: a turn is running.
    `tell`, or `tell.` and the name of a subagent: the feed has to hear of its next step. `blocked`:
    the number of the call that auto mode has blocked in this turn. `crons`: fingerprints of its
    scheduled prompts. `alone`: the owner lets it work alone. After an update a window can have
    parts of the old and the new version for a while, so these names keep their meaning."""
    folder = home() / "run"
    folder.mkdir(mode=ONLY_ME, exist_ok=True)
    return folder / f"{pid}.{kind}"


def write_private(path: Path, text: str) -> None:
    """Replace the file in one step, so nobody reads half of it."""
    new = path.with_name(f"{path.name}.{os.getpid()}.new")
    with open(
        os.open(new, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8"
    ) as f:
        f.write(text)
    _patiently(lambda: os.replace(new, path))


def remove(path: Path) -> None:
    _patiently(lambda: path.unlink(missing_ok=True))


def _patiently(change: Callable[[], None]) -> None:
    """On Windows no file can be replaced or removed while another program looks into it, such as a
    virus scanner."""
    for tries in range(50):
        try:
            return change()
        except PermissionError:
            if tries == 49:
                raise
            time.sleep(0.02)


def key() -> str:
    path = home() / "key"
    try:
        with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    for _ in range(50):  # another process may have made the file and not filled it yet
        text = path.read_text(encoding="utf-8").strip()
        if len(text) == 64:
            return text
        time.sleep(0.02)
    write_private(path, secrets.token_hex(32))  # nobody is going to fill it any more
    return path.read_text(encoding="utf-8").strip()


def sign(key: str, text: bytes) -> str:
    """Only someone who knows the key can work this out, and it doesn't give the key away."""
    return hmac.new(key.encode(), text, hashlib.sha256).hexdigest()


def proof(key: str, nonce: str, client: int, server: int) -> str:
    """What the server answers to show it knows the key without sending it. The two ends of the
    connection are part of it, so a stranger in the middle can't pass on a proof made for them."""
    return sign(key, f"hello:{nonce}:{client}:{server}".encode())


def open_log(name: str) -> IO[bytes]:
    """To write at the end. It starts anew when it has grown past a megabyte."""
    path = home() / name
    small = not path.exists() or path.stat().st_size < 1_000_000
    mode = os.O_CREAT | os.O_WRONLY | (os.O_APPEND if small else os.O_TRUNC)
    return open(os.open(path, mode, 0o600), "ab")


def last_line(name: str) -> str:
    """Of a log."""
    lines = (home() / name).read_text(encoding="utf-8", errors="replace").splitlines()
    return next((line for line in reversed(lines) if line.strip()), "")


def fault(error: BaseException) -> str:
    """The kind of an error and its place, never what it was about."""
    place = error.__traceback__
    while place and place.tb_next:
        place = place.tb_next
    where = f"{Path(place.tb_frame.f_code.co_filename).name}:{place.tb_lineno}" if place else ""
    return f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(error).__name__} {where}"


def log(error: BaseException) -> None:
    try:
        with open_log("hooks.log") as file:
            file.write(f"{fault(error)}\n".encode())
    except OSError:
        pass  # a full disk; there is nobody to tell
