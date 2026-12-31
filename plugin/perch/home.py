"""Where Perch keeps its data, and its two keys.

The window key is a random value in a file only this account can read. The page key is worked out
from it, so the page never holds the window key.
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
    os.replace(new, path)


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
    raise RuntimeError(f"{path} is damaged. Delete it and Perch makes a new one.")


def _signed(purpose: str) -> str:
    return hmac.new(key().encode(), purpose.encode(), hashlib.sha256).hexdigest()


def page_key() -> str:
    return _signed("page")


def proof(nonce: str) -> str:
    """What the server answers to show it knows the key without sending it."""
    return _signed(f"hello:{nonce}")
