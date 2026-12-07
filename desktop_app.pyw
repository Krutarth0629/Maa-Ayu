"""Standalone Windows Desktop App entry point (compatible with Windows 7/8/10/11 & portable Python 3.8+)."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app import create_server  # noqa: E402
from db import DATA_DIR  # noqa: E402


def _msgbox(title: str, text: str, flags: int = 0x40) -> int:
    """Display a native Windows dialog box without requiring Tkinter."""
    try:
        return ctypes.windll.user32.MessageBoxW(0, str(text), str(title), flags)
    except Exception:
        print(f"{title}: {text}")
        return 1


def _find_chromium_app_browser() -> str | None:
    """Locate Edge, Chrome, Brave, or Supermium (Win7 Chromium) for standalone --app mode."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    candidates = [
        Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(prog_files) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(prog_x86) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(local_app) / "Supermium" / "Application" / "chrome.exe",
        Path(prog_files) / "Supermium" / "Application" / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    for exe in ("msedge.exe", "chrome.exe", "brave.exe", "msedge", "google-chrome", "chromium"):
        found = shutil.which(exe)
        if found:
            return found
    return None


def _find_firefox() -> str | None:
    """Locate Firefox (e.g. Firefox 115 ESR on Windows 7) as modern browser fallback."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    for path in (
        Path(prog_files) / "Mozilla Firefox" / "firefox.exe",
        Path(prog_x86) / "Mozilla Firefox" / "firefox.exe",
        Path(local_app) / "Mozilla Firefox" / "firefox.exe",
    ):
        if path.is_file():
            return str(path)
    return shutil.which("firefox.exe") or shutil.which("firefox")


def _is_hospital_running(port: int) -> bool:
    """Check if our Hospital Management System is already listening on the target port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/bootstrap", timeout=0.6) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and "settings" in data
    except Exception:
        return False


def _start_embedded_server() -> tuple[object | None, int]:
    """Reuse existing HMS server on 8080 if active, otherwise start an embedded server."""
    if _is_hospital_running(8080):
        return None, 8080

    os.environ["HOSPITAL_QUIET_LOGS"] = "1"
    try:
        server = create_server("127.0.0.1", 8080)
    except OSError:
        server = create_server("127.0.0.1", 0)

    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def main() -> None:
    server, port = _start_embedded_server()
    url = f"http://127.0.0.1:{port}/"
    chromium = _find_chromium_app_browser()

    try:
        if chromium:
            profile_dir = DATA_DIR / "desktop_app_profile"
            profile_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                chromium,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                "--disable-features=msEdgeSidebarV2",
                "--window-size=1360,840",
            ]
            proc = subprocess.Popen(cmd)
            proc.wait()
        else:
            firefox = _find_firefox()
            if firefox:
                subprocess.Popen([firefox, url])
                _msgbox(
                    "Ayurvedic Hospital Management System",
                    f"Hospital App is running at {url} in Firefox.\n\nKeep this message open while using the clinic software.\nClick OK when you finish to save and stop the server.",
                    0x40,
                )
            else:
                choice = _msgbox(
                    "Modern Browser Needed (Windows 7 Tip)",
                    "Chrome, Edge, or Firefox was not detected on this PC (old Internet Explorer cannot render modern apps).\n\n"
                    "Recommended for Windows 7: Install Firefox 115 ESR or Supermium browser.\n\n"
                    f"Server is running right now at {url}.\nClick OK to open in default browser anyway, or Cancel to stop.",
                    0x31,
                )
                if choice == 1:
                    webbrowser.open(url)
                    _msgbox(
                        "Ayurvedic Hospital Server Running",
                        f"Running at {url}.\nClick OK when finished to stop the server.",
                        0x40,
                    )
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        _msgbox("Ayurvedic Hospital App Error", str(exc), 0x10)
        raise
