"""Drives this Mac's own WebKit, the engine of Safari, the way chrome.py drives Chrome:

    PERCH_BROWSER=webkit python3 -m pytest tests/page_check.py

It needs swiftc, from Xcode's command line tools. Safari itself is never opened."""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import chrome
import pytest

SOURCE = Path(__file__).with_name("webkit.swift")
KEYS = {
    "Enter": (36, "\r"),
    "Tab": (48, "\t"),
    "Escape": (53, "\x1b"),
    "ArrowDown": (125, "\uf701"),
    "ArrowUp": (126, "\uf700"),
    " ": (49, " "),
}
# Chrome says what a page asked for and what went wrong in it. Here the page has to write it down.
# "Script error." is about an order from js(), which has no address.
NOTES = """(() => {
  const errors = window.testErrors = [], sent = window.testSent = [];
  if (location.protocol === 'http:') sent.push({ url: location.href.split('#')[0] });
  addEventListener('error', ({ message, filename }) =>
    message !== 'Script error.' && errors.push(`${message} ${filename}`));
  addEventListener('unhandledrejection', ({ reason }) => errors.push(String(reason)));
  for (const kind of ['error', 'warn']) console[kind] = (...words) => errors.push(words.join(' '));
  const real = window.fetch;
  window.fetch = (what, how = {}) => {
    const { href } = new URL(what.url ?? what, location.href);
    sent.push({ url: href, headers: [...new Headers(how.headers)], body: String(how.body) });
    return real(what, how);
  };
})()"""


def find() -> str | None:
    """Without Xcode's tools a Mac's swiftc is a stand-in that opens a window to install them."""
    if sys.platform != "darwin":
        return None
    asked = subprocess.run(["xcode-select", "-p"], capture_output=True)
    return shutil.which("swiftc") if asked.returncode == 0 else None


def program() -> Path:
    """Built once for each version of the source."""
    made = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]
    ready = Path(tempfile.gettempdir()) / f"perch-webkit-{made}"
    if not ready.exists():
        new = ready.with_name(f"{ready.name}-{os.getpid()}")
        subprocess.run(["swiftc", "-O", "-o", new, SOURCE], check=True)
        new.replace(ready)
    return ready


class WebKit:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.forgetful = bool(settings)  # the only setting the tests have
        pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
        self._process = subprocess.Popen([program()], text=True, bufsize=1, **pipes)
        self.numbers = itertools.count(1)
        self._answers: dict[int, queue.Queue[dict[str, Any]]] = {}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for said in map(json.loads, self._process.stdout):
            self._answers.pop(said["id"]).put(said)

    def order(self, do: str, page: int, **more: Any) -> Any:
        number = next(self.numbers)
        answer = self._answers[number] = queue.Queue()
        order = {"id": number, "do": do, "page": page, **more}
        self._process.stdin.write(json.dumps(order) + "\n")
        said = answer.get(timeout=20)
        if said["error"]:
            raise AssertionError(f"{do}: {said['error']}")
        return said["value"]

    def person(self) -> str:
        """Someone with a fresh browser: nothing stored, nothing allowed."""
        return str(next(self.numbers))

    def close(self) -> None:
        self._process.stdin.close()
        self._process.wait(10)


class Page(chrome.Page):
    def __init__(self, browser: WebKit, person: str) -> None:
        self.browser, self.person = browser, person
        self.number = next(browser.numbers)
        self.before, self.where = [NOTES], {"width": 1360, "height": 900}
        self.opened = self.night = False
        self.notes: dict[str, list[Any]] = {"testErrors": [], "testSent": []}

    def order(self, do: str, **more: Any) -> Any:
        return self.browser.order(do, self.number, **more)

    def tell(self, method: str, **params: Any) -> dict[str, Any]:
        if method == "Page.addScriptToEvaluateOnNewDocument":
            self.before.append(params["source"])
        elif method == "Input.dispatchMouseEvent":
            if params["type"] == "mouseReleased":  # that makes it a click
                self.order("mouse", x=params["x"], y=params["y"])
                self._handled()
        else:
            pytest.skip(f"not in WebKit: {method}")
        return {}

    def _handled(self) -> None:
        """Clicks and keys go to the page by another way than js(), and can be behind it."""
        self.js("new Promise((go) => setTimeout(go, 50))")

    def go(self, url: str) -> None:
        if not self.opened:
            how = {"person": self.person, "forgetful": self.browser.forgetful, "dark": self.night}
            self.order("open", before=self.before, **how, **self.where)
            self.opened = True
        self.collect()  # they go away with the page
        self.order("go", url=url)
        self.until("document.readyState === 'complete' && location.href !== 'about:blank'")

    def collect(self) -> dict[str, list[Any]]:
        for name, found in self.notes.items():
            found += self.js(f"window.{name}?.splice(0)") or []
        return self.notes

    @property
    def errors(self) -> list[str]:
        return self.collect()["testErrors"]

    @property
    def sent(self) -> list[dict[str, Any]]:
        return self.collect()["testSent"]

    @property
    def asked(self) -> list[str]:
        return [one["url"] for one in self.sent]

    @asked.setter
    def asked(self, urls: list[str]) -> None:
        self.notes["testSent"] = [{"url": url} for url in urls]

    def close(self) -> None:
        self.order("close")

    def js(self, code: str) -> Any:
        """The value of some JavaScript. What can't be written as JSON is None."""
        as_json = "try { return JSON.parse(JSON.stringify(it) ?? 'null') } catch { return null }"
        try:
            return self.order("js", code=f"(async (it) => {{ {as_json} }})(await ({code}))")
        except AssertionError as e:
            if "SyntaxError" not in str(e):
                raise
        return self.order("js", code=f"(async () => {{ {code} }})()")  # more than one statement

    def type(self, text: str) -> None:
        self.js(f"document.execCommand('insertText', false, {json.dumps(text)})")

    def press(self, key: str, shift: bool = False) -> None:
        code, text = KEYS[key]
        self.order("key", code=code, text=text, shift=shift)
        self._handled()

    def size(self, width: int, height: int) -> None:
        self.where = {"width": width, "height": height}
        if self.opened:
            self.order("size", **self.where)

    def dark(self, on: bool) -> None:
        self.night = on
        if self.opened:
            self.order("look", dark=on)

    def shot(self, path: str | Path) -> None:
        time.sleep(0.2)  # what just changed may not be drawn yet
        Path(path).write_bytes(base64.b64decode(self.order("shot")))
