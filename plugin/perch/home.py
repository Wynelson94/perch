"""Where Perch keeps its data, and the key of the windows.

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


def home() -> Path:
    path = Path(os.environ.get("PERCH_HOME") or Path.home() / ".perch")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def run_file(pid: int, kind: str) -> Path:
    """A small marker for one window. `posts`: post text has entered it. `catch`: the safety
    catch is on. `asking`: a permission prompt is open."""
    folder = home() / "run"
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder / f"{pid}.{kind}"


def write_private(path: Path, text: str) -> None:
    """Replace the file in one step, so nobody reads half of it."""
    new = path.with_name(f"{path.name}.{os.getpid()}.new")
    with open(
        os.open(new, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8"
    ) as f:
        f.write(text)
    for tries in range(50):
        try:
            return os.replace(new, path)
        except PermissionError:  # on Windows, while someone reads the old one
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
