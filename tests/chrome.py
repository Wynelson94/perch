"""Drives a real, invisible Chrome for the page's tests. Nothing to install, and no port opened:
Chrome takes its orders through a pipe. Mac and Linux only."""

from __future__ import annotations

import base64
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

FLAGS = """--headless=new --remote-debugging-pipe --no-first-run --no-default-browser-check
--disable-background-networking --disable-component-update --disable-default-apps
--disable-extensions --disable-sync --mute-audio""".split()
# Chrome reads orders from file 3 and answers on file 4. This puts the pipes there, then becomes it.
WIRE = """import fcntl, os, sys
r, w = (fcntl.fcntl(int(n), fcntl.F_DUPFD, 10) for n in sys.argv[1:3])
os.dup2(r, 3), os.dup2(w, 4)
os.execv(sys.argv[3], sys.argv[3:])"""
KEYS = {
    "Enter": (13, "\r"),
    "Tab": (9, ""),
    "Escape": (27, ""),
    "ArrowDown": (40, ""),
    "ArrowUp": (38, ""),
    " ": (32, " "),
}


def find() -> str | None:
    if os.name == "nt":
        return None
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    return str(mac) if mac.exists() else next(filter(None, map(shutil.which, names)), None)


class Chrome:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        program = find()
        assert program, "no Chrome here"
        self._folder = tempfile.mkdtemp(prefix="perch-chrome-")
        if settings:
            (Path(self._folder) / "Default").mkdir()
            (Path(self._folder) / "Default" / "Preferences").write_text(json.dumps(settings))
        theirs_in, self._out = os.pipe()
        self._in, theirs_out = os.pipe()
        command = [sys.executable, "-c", WIRE, str(theirs_in), str(theirs_out), program, *FLAGS]
        self._process = subprocess.Popen(
            [*command, f"--user-data-dir={self._folder}", "about:blank"],
            pass_fds=(theirs_in, theirs_out),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(theirs_in)
        os.close(theirs_out)
        self._numbers = itertools.count(1)
        self._answers: dict[int, queue.Queue[dict[str, Any]]] = {}
        self.pages: dict[str, Page] = {}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        rest = b""
        while data := os.read(self._in, 1 << 20):
            *messages, rest = (rest + data).split(b"\0")
            for message in map(json.loads, messages):
                if "id" in message:
                    self._answers.pop(message["id"]).put(message)
                elif message.get("sessionId") in self.pages:
                    self.pages[message["sessionId"]].heard(message["method"], message["params"])

    def tell(self, method: str, session: str | None = None, **params: Any) -> dict[str, Any]:
        number = next(self._numbers)
        answer = self._answers[number] = queue.Queue()
        order = {"id": number, "method": method, "params": params}
        if session:
            order["sessionId"] = session
        os.write(self._out, json.dumps(order).encode() + b"\0")
        said = answer.get(timeout=20)
        if "error" in said:
            raise AssertionError(f"{method}: {said['error']['message']}")
        return dict(said["result"])

    def person(self) -> str:
        """Someone with a fresh browser: nothing stored, nothing allowed."""
        return str(self.tell("Target.createBrowserContext")["browserContextId"])

    def open(self, url: str, person: str, width: int = 1360, height: int = 900) -> Page:
        page = Page(self, person)
        page.size(width, height)
        page.go(url)
        return page

    def close(self) -> None:
        self._process.terminate()
        self._process.wait(10)
        os.close(self._out)
        shutil.rmtree(self._folder, ignore_errors=True)


class Page:
    def __init__(self, chrome: Chrome, person: str) -> None:
        self.chrome = chrome
        self.asked: list[str] = []  # every address the page wanted
        self.sent: list[dict[str, Any]] = []  # each request with its headers
        self.errors: list[str] = []
        target = chrome.tell("Target.createTarget", url="about:blank", browserContextId=person)
        self.target = target["targetId"]
        joined = chrome.tell("Target.attachToTarget", targetId=self.target, flatten=True)
        self.session = joined["sessionId"]
        chrome.pages[self.session] = self
        for part in ("Page", "Runtime", "Log", "Network"):
            self.tell(f"{part}.enable")

    def tell(self, method: str, **params: Any) -> dict[str, Any]:
        return self.chrome.tell(method, self.session, **params)

    def heard(self, method: str, said: dict[str, Any]) -> None:
        if method == "Network.requestWillBeSent":
            self.asked.append(said["request"]["url"])
            self.sent.append(said["request"])
        elif method == "Runtime.exceptionThrown":
            details = said["exceptionDetails"]
            self.errors.append(details.get("exception", {}).get("description", details["text"]))
        elif method == "Log.entryAdded" and said["entry"]["level"] == "error":
            self.errors.append(f"{said['entry']['text']} {said['entry'].get('url', '')}")
        elif method == "Runtime.consoleAPICalled" and said["type"] in ("error", "warning"):
            self.errors.append(str(said["args"]))

    def go(self, url: str) -> None:
        self.tell("Page.navigate", url=url)
        self.until("document.readyState === 'complete' && location.href !== 'about:blank'")

    def close(self) -> None:
        self.chrome.pages.pop(self.session, None)
        self.chrome.tell("Target.closeTarget", targetId=self.target)

    def js(self, code: str) -> Any:
        """The value of some JavaScript. A promise is waited for."""
        said = self.tell(
            "Runtime.evaluate",
            expression=code,
            awaitPromise=True,
            returnByValue=True,
            userGesture=True,
        )
        assert "exceptionDetails" not in said, f"{code}: {said['exceptionDetails']}"
        return said["result"].get("value")

    def until(self, code: str, timeout: float = 5.0) -> Any:
        """Wait until some JavaScript gives a true value."""
        end = time.monotonic() + timeout
        while True:
            try:
                value = self.js(code)
            except AssertionError as e:  # the page can be between two documents
                value = None if time.monotonic() < end else pytest_fail(str(e))
            if value:
                return value
            if time.monotonic() > end:
                shown = self.js("document.body && document.body.innerText")
                raise AssertionError(f"never true: {code}\nthe page shows:\n{shown}")
            time.sleep(0.03)

    def text(self, selector: str = "body") -> str:
        """What a person can read there."""
        return str(self.js(f"document.querySelector({json.dumps(selector)}).innerText"))

    def texts(self, selector: str) -> list[str]:
        found = self.js(
            f"[...document.querySelectorAll({json.dumps(selector)})].map((n) => n.innerText)"
        )
        return [str(text) for text in found]

    def click(self, selector: str, containing: str = "") -> None:
        """A real click in the middle of the first match a person can see and reach."""
        spot = self.until(
            f"""(() => {{
              const node = [...document.querySelectorAll({json.dumps(selector)})]
                .find((n) => n.innerText.includes({json.dumps(containing)}));
              if (!node) return null;
              node.scrollIntoView({{ block: 'nearest', behavior: 'instant' }});
              const box = node.getBoundingClientRect();
              const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
              const top = document.elementFromPoint(x, y);
              return box.width && top && (node.contains(top) || top.contains(node)) && [x, y];
            }})()"""
        )
        where = {"x": spot[0], "y": spot[1], "button": "left", "clickCount": 1}
        self.tell("Input.dispatchMouseEvent", type="mouseMoved", x=spot[0], y=spot[1])
        self.tell("Input.dispatchMouseEvent", type="mousePressed", **where)
        self.tell("Input.dispatchMouseEvent", type="mouseReleased", **where)

    def type(self, text: str) -> None:
        self.tell("Input.insertText", text=text)

    def press(self, key: str, shift: bool = False) -> None:
        code, text = KEYS[key]
        order = {
            "key": key,
            "code": "Space" if key == " " else key,
            "windowsVirtualKeyCode": code,
            "modifiers": 8 if shift else 0,
        }
        down = "keyDown" if text else "rawKeyDown"
        self.tell("Input.dispatchKeyEvent", type=down, text=text, **order)
        self.tell("Input.dispatchKeyEvent", type="keyUp", **order)

    def size(self, width: int, height: int) -> None:
        self.tell(
            "Emulation.setDeviceMetricsOverride",
            width=width,
            height=height,
            deviceScaleFactor=1,
            mobile=False,
        )

    def dark(self, on: bool) -> None:
        """As on a computer that is set to dark, or to light."""
        look = {"name": "prefers-color-scheme", "value": "dark" if on else "light"}
        self.tell("Emulation.setEmulatedMedia", features=[look])

    def shot(self, path: str | Path) -> None:
        picture = self.tell("Page.captureScreenshot", format="png")["data"]
        Path(path).write_bytes(base64.b64decode(picture))


def pytest_fail(why: str) -> None:
    raise AssertionError(why)
