"""Everything that differs between Mac, Linux and Windows."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import IO, Any

from .home import home

_started: list[subprocess.Popen[bytes]] = []


def alive(pid: int) -> bool:
    """Whether a process is running. On Windows os.kill(pid, 0) would END it, so nothing else in
    Perch may call os.kill."""
    if pid <= 0:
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


def start_server() -> None:
    """Start it on its own, so it outlives the window that happened to need it first."""
    main = Path(__file__).resolve().parent.parent / "main.py"
    command = [sys.executable, "-X", "utf8", str(main), "serve"]
    options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": str(home())}
    log = home() / "server.log"
    mode = os.O_CREAT | os.O_WRONLY | (os.O_APPEND if _small(log) else os.O_TRUNC)
    with open(os.open(log, mode, 0o600), "ab") as out:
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


def _small(path: Path) -> bool:
    return not path.exists() or path.stat().st_size < 1_000_000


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
    command = app_window_command(url)
    if command:
        quiet = subprocess.DEVNULL
        subprocess.Popen(command, stdin=quiet, stdout=quiet, stderr=quiet)
    else:
        webbrowser.open(url)
