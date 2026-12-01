#!/usr/bin/env python
r"""Thin launcher that prints the running URL and starts the Local Antigravity web UI.

Usage:
    start-antigravity.exe                  # start on the configured port
    start-antigravity.exe -port 9000       # override web port
    start-antigravity.exe -workspace C:\code\myapp
    start-antigravity.exe --start-ollama  # launch ollama serve if absent

When bundled with PyInstaller this becomes a single .exe; otherwise it is a
normal Python script that imports main.py and calls main().
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# When PyInstaller bundles --onefile it extracts to a temp dir and puts it on
# sys.path[0]. main.py lives in the same package folder as this launcher, so
# resolving relative to this file's location keeps imports working in both
# bundled and unbundle cases.
try:
    _bundle_dir = Path(sys._MEIPASS)
except AttributeError:  # pragma: no cover - unbundle
    _bundle_dir = Path(__file__).resolve().parent

_ROOT = _bundle_dir
if not (_ROOT / "main.py").is_file():
    _ROOT = _ROOT.parent
sys.path.insert(0, str(_ROOT))

# -- Ollama availability probe (mirrors launch.ps1) ---------------------------
def _test_ollama(host: str, timeout_s: int = 3) -> bool:
    try:
        import urllib.request
        req = urllib.request.Request(f"{host}/api/version", method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def _start_ollama(ollama_exe: str | None) -> bool:
    import subprocess
    from urllib.request import urlopen, Request

    if ollama_exe:
        proc = subprocess.Popen([ollama_exe, "serve"], creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        # Best-effort: ask the system to start the ollama app.
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    sub = winreg.EnumKey(key, i)
                    k = winreg.OpenKey(key, sub)
                    name = winreg.QueryValueEx(k, "DisplayName")[0]
                    if "Ollama" in name:
                        exe = winreg.QueryValueEx(k, "InstallLocation")[0] + "\\ollama.exe"
                        if Path(exe).is_file():
                            proc = subprocess.Popen([exe, "serve"], creationflags=subprocess.CREATE_NO_WINDOW)
                            break
                except OSError:
                    continue
        except Exception:
            pass

        if "OLLAMA_HOST" not in os.environ and "OLLAMA_HOST" not in os.environ:
            os.environ.setdefault("OLLAMA_HOST", "http://127.0.0.1:11434")
        ollama_exe = None

    if proc is not None:
        for _ in range(60):  # up to 30s
            time.sleep(0.5)
            if _test_ollama(os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")):
                return True
        return False

    return False


# -- Argument parsing ----------------------------------------------------------
def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Launch Local Antigravity web UI")
    p.add_argument("--port", "-p", type=int, default=None, help="web port (overrides .env)")
    p.add_argument("--host", "-H", type=str, default=None, help="web host (overrides .env)")
    p.add_argument("--workspace", "-w", type=str, default=None, help="project folder")
    p.add_argument("--start-ollama", action="store_true", help="start ollama serve if not running")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--ollama-exe", type=str, default=None, help="path to ollama.exe (for --start-ollama)")
    return p.parse_args(argv)


def _wait_ready(host: str, port: int, timeout_s: int = 20) -> bool:
    import urllib.request
    url = f"http://{host}:{port}/api/health"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    # Wire env overrides so main.py reads them.
    if args.port:
        os.environ["ANTIGRAVITY_WEB_PORT"] = str(args.port)
    if args.host:
        os.environ["ANTIGRAVITY_WEB_HOST"] = args.host
    if args.workspace:
        os.environ["ANTIGRAVITY_WORKSPACE"] = args.workspace

    # Ensure the venv's settings module has its dirs.
    from config import settings  # noqa: E402
    settings.ensure_dirs()

    # Ollama probe / start.
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    if not _test_ollama(host):
        if args.start_ollama:
            print("Ollama not running; starting ollama serve...", flush=True)
            if not _start_ollama(args.ollama_exe):
                print("Ollama did not start in time. Run 'ollama serve' manually.", flush=True)
                return 1
            print("Ollama started.", flush=True)
        else:
            print("Ollama is not running. Start it with 'ollama serve' or pass --start-ollama.", flush=True)
            return 1
    else:
        print("Ollama: OK", flush=True)

    port = settings.web_port
    host_web = settings.web_host
    url = f"http://{host_web}:{port}"
    print(f"Starting Local Antigravity web UI at {url} ...", flush=True)

    # Defer importing the heavy web.app until Ollama is confirmed (keeps startup
    # fast when ollama is absent and --start-ollama is not used).
    from main import main as _main  # noqa: E402

    sys.argv = ["main.py", "serve"]
    exit_code = _main()
    if exit_code != 0:
        return exit_code

    # The serve command runs app.run() which blocks; if we ever return here the
    # server already exited.
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
        sys.exit(130)
