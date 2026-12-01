"""Headless entry point for the LocalAntigravity backend exe.

Bundled with PyInstaller as ``LocalAntigravity.exe`` (``--noconsole``).  When
run with no arguments (the normal case for a double-clicked exe) it starts the
Flask web UI on the port configured in ``.env`` / ``ANTIGRAVITY_WEB_PORT``.

Optional overrides (also available as environment variables, which ``config.py``
reads at import time):

    LocalAntigravity.exe --port 9000 --host 127.0.0.1 --workspace C:\code\myapp

The port is the only thing most users need to change; the rest come from
``.env``.  Ollama must already be running (``ollama serve``) — use
``start-antigravity.exe`` (the launcher) if you want it started automatically.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# When bundled by PyInstaller ``__file__`` lives in a temp directory; resolve
# the real project root so ``main.py`` is importable.
try:
    _bundle = Path(sys._MEIPASS)
except AttributeError:  # pragma: no cover
    _bundle = Path(__file__).resolve().parent
_PROJECT_ROOT = _bundle if (_bundle / "main.py").is_file() else _bundle.parent
sys.path.insert(0, str(_PROJECT_ROOT))


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Local Antigravity web UI (headless, no console)",
    )
    p.add_argument("--port", "-p", type=int, default=None, help="web port (env: ANTIGRAVITY_WEB_PORT)")
    p.add_argument("--host", "-H", type=str, default=None, help="web host (env: ANTIGRAVITY_WEB_HOST)")
    p.add_argument("--workspace", "-w", type=str, default=None, help="project folder (env: ANTIGRAVITY_WORKSPACE)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)

    # Wire optional overrides into the process environment so that ``config.py``
    # (imported next) picks them up when it builds the Settings singleton.
    if args.port is not None:
        os.environ["ANTIGRAVITY_WEB_PORT"] = str(args.port)
    if args.host is not None:
        os.environ["ANTIGRAVITY_WEB_HOST"] = args.host
    if args.workspace is not None:
        os.environ["ANTIGRAVITY_WORKSPACE"] = args.workspace

    # Make ``main()`` think it was invoked as ``web_server.py serve`` so the
    # bundled exe starts the web UI by default (no subcommand needed).
    from main import main as _main  # noqa: E402

    sys.argv = ["web_server.py", "serve"]
    return _main()


if __name__ == "__main__":
    sys.exit(main())
