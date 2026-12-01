"""Central configuration for the Local Antigravity coding agent.

All values can be overridden in a local ``.env`` file next to this module.
Defaults are tuned for the target machine: HP ProBook x360 435 G7,
Ryzen 7 PRO 4750U (8C/16T), 16 GB RAM, no CUDA.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is optional; the project only needs it for .env support
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


def _project_dir() -> Path:
    """Return the project folder that holds ``.env`` and ``main.py``.

    When bundled with PyInstaller (onefile) ``__file__`` points into a
    temporary extraction directory, so the project folder is resolved from the
    executable's location instead.  The search order is:

    1. the executable's parent's parent (the ``LocalAntigravity/`` folder when
       the ``.exe`` lives in ``dist/``),
    2. the executable's own folder,
    3. the current working directory.

    The first candidate that contains ``.env`` wins; otherwise the current
    working directory is used so the exe can still be run from a folder that
    holds ``.env``.
    """
    try:
        exe = Path(sys.executable).resolve()
    except Exception:
        exe = Path(__file__).resolve().parent
    candidates = [exe.parent.parent, exe.parent, Path.cwd()]
    for candidate in candidates:
        if (candidate / ".env").is_file():
            return candidate
    return Path.cwd()


BASE_DIR = _project_dir()

if load_dotenv:
    load_dotenv(BASE_DIR / ".env")


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    """Runtime settings for the agent, model manager and web UI."""

    # --- Ollama / local runtime -------------------------------------------------
    ollama_host: str = field(default_factory=lambda: _env_str("OLLAMA_HOST", "http://127.0.0.1:11434"))
    ollama_base_url: str = field(
        default_factory=lambda: _env_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    )
    default_model: str = field(default_factory=lambda: _env_str("ANTIGRAVITY_MODEL", "qwen2.5-coder:3b"))
    # Loopback adapter that turns Ollama's text tool calls into real OpenAI
    # tool_calls. The SDK connects here instead of to Ollama directly.
    bridge_port: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_BRIDGE_PORT", 11435))

    # --- Inference tuning (measured on Ryzen 7 PRO 4750U) ----------------------
    # 16 threads beat 8 and "auto" in benchmarks on this CPU (8.35 vs 7.9 vs 6.9 tok/s).
    num_thread: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_NUM_THREAD", 16))
    # 16k context keeps the KV cache small enough to leave RAM for Windows/IDE.
    num_ctx: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_NUM_CTX", 16384))
    max_tokens: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_MAX_TOKENS", 2048))
    temperature: float = field(
        default_factory=lambda: float(_env_str("ANTIGRAVITY_TEMPERATURE", "0.15"))
    )
    # Unload the model from RAM after this long idle (Ollama keep_alive format).
    keep_alive: str = field(default_factory=lambda: _env_str("ANTIGRAVITY_KEEP_ALIVE", "10m"))

    # --- Workspace / permissions ----------------------------------------------
    workspace_root: Path = field(
        default_factory=lambda: Path(_env_str("ANTIGRAVITY_WORKSPACE", str(BASE_DIR / "workspace")))
    )
    # read_only | standard (file edits) | trusted (file edits + terminal commands)
    permission_level: str = field(
        default_factory=lambda: _env_str("ANTIGRAVITY_PERMISSION", "standard").lower()
    )
    # When true, terminal commands need an explicit yes/no from the UI/console.
    approve_commands: bool = field(
        default_factory=lambda: _env_bool("ANTIGRAVITY_APPROVE_COMMANDS", True)
    )
    command_timeout: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_CMD_TIMEOUT", 300))
    allow_network_install: bool = field(
        default_factory=lambda: _env_bool("ANTIGRAVITY_ALLOW_INSTALL", False)
    )

    # --- Web UI -----------------------------------------------------------------
    web_host: str = field(default_factory=lambda: _env_str("ANTIGRAVITY_WEB_HOST", "127.0.0.1"))
    web_port: int = field(default_factory=lambda: _env_int("ANTIGRAVITY_WEB_PORT", 8765))

    # --- Paths ------------------------------------------------------------------
    base_dir: Path = BASE_DIR
    logs_dir: Path = BASE_DIR / "logs"
    backups_dir: Path = BASE_DIR / "logs" / "backups"
    conversations_dir: Path = BASE_DIR / "logs" / "conversations"
    active_model_file: Path = BASE_DIR / "logs" / "active_model.txt"

    @property
    def sdk_base_url(self) -> str:
        """OpenAI-compatible base URL the Antigravity SDK should use."""
        return f"http://127.0.0.1:{self.bridge_port}/v1"

    def ensure_dirs(self) -> None:
        for path in (
            self.workspace_root,
            self.logs_dir,
            self.backups_dir,
            self.conversations_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def active_model(self) -> str:
        """Return the model selected by the model manager, else the default."""
        try:
            name = self.active_model_file.read_text(encoding="utf-8").strip()
        except OSError:
            return self.default_model
        return name or self.default_model

    def set_active_model(self, name: str) -> None:
        self.active_model_file.parent.mkdir(parents=True, exist_ok=True)
        self.active_model_file.write_text(name.strip() + "\n", encoding="utf-8")


settings = Settings()
settings.ensure_dirs()
