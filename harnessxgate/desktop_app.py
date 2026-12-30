#!/usr/bin/env python3
"""Standalone Windows Desktop App entrypoint for HarnessXGate (`HarnessXGate.exe`).

Designed to run under `--windowed` (no console window):
  1. Single-instance aware: if HarnessXGate is already serving on port 7878, pops open the
     standalone app window immediately without crashing.
  2. Port-conflict safe: if another app owns 7878, picks the next free loopback port.
  3. Zero orphan processes: launches Edge/Chrome in frameless `--app=` mode with an isolated
     profile so closing the window cleanly shuts down the loopback server.
  4. Visible error reporting: logs to `~/.harnessxgate/desktop_app.log` and shows a native
     Windows dialog on fatal startup errors.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from harnessxgate import dashboard, router


def _log(msg: str) -> None:
    try:
        router.ensure_home()
        log_path = router.HOME_DIR / "desktop_app.log"
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _show_error_dialog(title: str, message: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(None, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    try:
        sys.stderr.write(f"{title}: {message}\n")
    except Exception:
        pass


def _is_harnessxgate_alive(port: int) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/manifest.json", timeout=0.6) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                return "HarnessXGate" in str(data.get("name") or "")
    except Exception:
        return False
    return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _choose_port(preferred: int = 7878) -> tuple[int, bool]:
    """Return `(port, already_running)`."""
    if _is_harnessxgate_alive(preferred):
        return preferred, True
    if _port_free(preferred):
        return preferred, False
    for p in range(preferred + 1, preferred + 25):
        if _is_harnessxgate_alive(p):
            return p, True
        if _port_free(p):
            return p, False
    return 0, False


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ]
    for cand in candidates:
        if cand and pathlib.Path(cand).exists():
            return str(cand)
    return None


def _launch_window(url: str) -> subprocess.Popen[bytes] | None:
    browser = _find_app_browser()
    if browser:
        profile_dir = router.ensure_home() / "app-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            browser,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1320,880",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError as exc:
            _log(f"Browser app launch failed ({browser}): {exc}")
    webbrowser.open(url)
    return None


def _wait_ready(port: int, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if _is_harnessxgate_alive(port):
            return True
        time.sleep(0.1)
    return False


def _suppress_child_consoles() -> None:
    """Prevent child CLI subprocesses (git, wsl, opencode, copilot, podman) from flashing black console windows."""
    if os.name != "nt":
        return
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    orig_popen = subprocess.Popen

    class _QuietPopen(orig_popen):  # type: ignore[misc,valid-type]
        def __init__(self, *args, **kwargs):
            if not kwargs.get("creationflags"):
                kwargs["creationflags"] = no_win
            super().__init__(*args, **kwargs)

    subprocess.Popen = _QuietPopen  # type: ignore[misc]


def main(argv: list[str] | None = None) -> int:
    # Ensure windowed PyInstaller builds never fail on None stdout/stderr or flash consoles
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    _suppress_child_consoles()

    parser = argparse.ArgumentParser(prog="HarnessXGate", add_help=True)
    parser.add_argument("--port", type=int, default=7878)
    parser.add_argument("--keep-alive", action="store_true", help="Keep server running after closing app window")
    parser.add_argument("--no-window", action="store_true", help="Run headless loopback server only")
    args, _unknown = parser.parse_known_args(argv)

    try:
        port, already_running = _choose_port(args.port)
        if already_running:
            url = f"http://127.0.0.1:{port}"
            _log(f"HarnessXGate already running on {url}; opening window")
            if not args.no_window:
                _launch_window(url)
            return 0

        def _on_ready(actual_port: int) -> None:
            url = f"http://127.0.0.1:{actual_port}"
            _wait_ready(actual_port, timeout_s=5.0)
            _log(f"Server ready on {url}")
            if args.no_window:
                return
            proc = _launch_window(url)
            if proc is not None and not args.keep_alive:
                def _watch_window() -> None:
                    proc.wait()
                    _log("App window closed; shutting down loopback server")
                    srv = dashboard._ACTIVE_SERVER
                    if srv is not None:
                        srv.shutdown()

                threading.Thread(target=_watch_window, daemon=True).start()

        return dashboard.run_server(host="127.0.0.1", port=port, on_ready=_on_ready)
    except Exception as exc:
        _log(f"Fatal startup error: {exc!r}")
        _show_error_dialog("HarnessXGate Startup Error", str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
