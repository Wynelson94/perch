"""Everything that differs between Mac, Linux and Windows."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import IO, Any

from .home import home, open_log

CONNECTIONS = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))  # Linux only

_started: list[subprocess.Popen[bytes]] = []


def alive(pid: int) -> bool:
    """Whether a process is running. On Windows os.kill(pid, 0) would END it, so nothing else in
    Perch may call os.kill."""
    if not 0 < pid < 2**31:
        return False
    if sys.platform == "win32":
        import ctypes

        synchronize, still_running = 0x00100000, 0x102
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(synchronize, False, pid)
        if not handle:
            return bool(ctypes.get_last_error() == 5)  # access denied: it exists
        try:
            return bool(kernel.WaitForSingleObject(handle, 0) == still_running)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def started_at() -> float:
    """When this computer started."""
    if sys.platform == "win32":
        return time.time() - time.monotonic()
    if sys.platform == "linux":
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.time() - time.clock_gettime(time.CLOCK_MONOTONIC)  # goes on while a Mac sleeps


def same_account(client: int, server: int) -> bool:
    """Whether the program that connected from port `client` to port `server` runs under this
    account, or as root. Yes when nobody can tell, and on Windows, where other accounts don't see
    this one's commands."""
    try:
        if sys.platform == "darwin":  # lsof lists the connections of this account only
            look = ["/usr/sbin/lsof", "-nPw", "-Fn", f"-iTCP@127.0.0.1:{client}"]
            found = subprocess.run(look, capture_output=True, text=True, timeout=5).stdout
            return f"n127.0.0.1:{client}->127.0.0.1:{server}" in found.split("\n")
        if sys.platform == "linux":
            lines = [line for file in CONNECTIONS if file.exists() for line in file.open()]
            for part in map(str.split, lines):
                ends = [end[-13:] for end in part[1:3]]  # the IPv6 way has more in front
                if ends == [f"0100007F:{client:04X}", f"0100007F:{server:04X}"]:
                    return int(part[7]) in (0, os.getuid())
            return "microsoft" in platform.release().lower()  # or the browser is on Windows
    except (OSError, subprocess.TimeoutExpired):
        pass
    return True


def lock(path: Path) -> IO[bytes] | None:
    """Hold this file for as long as the process lives, or None when another process has it."""
    handle = open(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "r+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def start_server() -> subprocess.Popen[bytes]:
    """Start it on its own, so it outlives the window that happened to need it first. -E, -s and
    -S keep out code that isn't Python's or Perch's, such as a project's own json.py."""
    forget_ended()
    main = Path(__file__).resolve().parent.parent / "main.py"
    cache = ["-X", f"pycache_prefix={sys.pycache_prefix}"] if sys.pycache_prefix else []
    command = [sys.executable, "-E", "-s", "-S", "-X", "utf8", *cache, str(main), "serve"]
    options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": str(home())}
    with open_log("server.log") as out:
        options.update(stdout=out, stderr=out)
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                away = flags | subprocess.CREATE_BREAKAWAY_FROM_JOB
                child = subprocess.Popen(command, creationflags=away, **options)
            except OSError:  # the window's job doesn't allow leaving it
                child = subprocess.Popen(command, creationflags=flags, **options)
        else:
            child = subprocess.Popen(command, start_new_session=True, **options)
    _started.append(child)
    return child


def forget_ended() -> None:
    """Let go of servers that have ended. The system keeps a trace of each until then."""
    _started[:] = [child for child in _started if child.poll() is None]


def app_window_command(url: str) -> list[str] | None:
    """Chrome or Edge can show a page in its own window, without tabs."""
    app = f"--app={url}"
    if sys.platform == "darwin":
        for name in ("Google Chrome", "Microsoft Edge"):
            if any((base / f"{name}.app").exists() for base in _mac_apps()):
                return ["open", "-na", name, "--args", app]
    elif sys.platform == "win32":
        for base in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
            for name in (
                r"Google\Chrome\Application\chrome.exe",
                r"Microsoft\Edge\Application\msedge.exe",
            ):
                program = Path(os.environ.get(base, "")) / name
                if os.environ.get(base) and program.exists():
                    return [str(program), app]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                return [found, app]
    return None


def _mac_apps() -> list[Path]:
    return [Path("/Applications"), Path.home() / "Applications"]


def open_page(url: str) -> None:
    screens = ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER")
    if sys.platform not in ("darwin", "win32") and not any(map(os.environ.get, screens)):
        return  # Python could pick a browser for text, which takes the terminal
    command = app_window_command(url)
    if command:
        quiet = subprocess.DEVNULL
        subprocess.Popen(command, stdin=quiet, stdout=quiet, stderr=quiet)
    else:
        webbrowser.open(url)
