"""Permission levels, path guards and command classification.

This module is the single place that decides what the agent is allowed to do.
It is deliberately allowlist-first: anything not explicitly recognised is
treated as risky.
"""

from __future__ import annotations

import enum
import os
import re
from dataclasses import dataclass
from pathlib import Path


class PermissionLevel(str, enum.Enum):
    """Ordered capability levels for the agent."""

    READ_ONLY = "read_only"
    # Files + terminal. Safe commands (tests, git status, python file.py) run
    # directly; anything else asks the user first.
    STANDARD = "standard"
    # Same, but risky commands are auto-approved. Destructive commands are still
    # refused at every level.
    TRUSTED = "trusted"

    @classmethod
    def parse(cls, value: str) -> "PermissionLevel":
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return cls.STANDARD

    @property
    def allows_writes(self) -> bool:
        return self is not PermissionLevel.READ_ONLY

    @property
    def allows_commands(self) -> bool:
        """True when the level may run terminal commands at all."""
        return self in (PermissionLevel.STANDARD, PermissionLevel.TRUSTED)

    @property
    def auto_approves_commands(self) -> bool:
        """True when risky commands skip the approval prompt."""
        return self is PermissionLevel.TRUSTED


# ---------------------------------------------------------------------------
# Protected locations: never readable or writable by the agent, even if a user
# accidentally points the workspace at them.
# ---------------------------------------------------------------------------
_DRIVE = Path(os.environ.get("SystemDrive", "C:") + os.sep)

_SENSITIVE_DIR_NAMES = {
    ".ssh",
    ".aws",
    ".azure",
    ".gnupg",
    ".kube",
    ".docker",
    ".password-store",
    "cookies",
    "login data",
}

_PROTECTED_PATH_SUFFIXES = (
    r"\.ssh",
    r"\.aws",
    r"\.gnupg",
    r"\.kube",
    r"appdata\\roaming\\microsoft\\credentials",
    r"appdata\\local\\microsoft\\credentials",
    r"appdata\\roaming\\microsoft\\protect",
    r"appdata\\local\\google\\chrome\\user data",
    r"appdata\\local\\microsoft\\edge\\user data",
    r"appdata\\roaming\\mozilla\\firefox\\profiles",
    r"appdata\\roaming\\antigravity",
    r"appdata\\local\\programs\\antigravity ide",
    r"\.antigravity",
    r"\.antigravity-ide",
)


def _norm(path: str | os.PathLike[str]) -> Path:
    """Resolve a path without requiring it to exist."""
    p = Path(path).expanduser()
    try:
        return p.resolve(strict=False)
    except OSError:
        return p.absolute()


def _system_protected_roots() -> list[Path]:
    roots = [
        _DRIVE / "Windows",
        _DRIVE / "Program Files",
        _DRIVE / "Program Files (x86)",
        _DRIVE / "ProgramData",
        _DRIVE / "$Recycle.Bin",
        _DRIVE / "System Volume Information",
    ]
    # The Antigravity IDE installation is protected: the agent must never touch
    # the application it is meant to work alongside.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Programs" / "Antigravity IDE")
    return roots


PROTECTED_ROOTS: tuple[Path, ...] = tuple(_system_protected_roots())


class PathAccessError(PermissionError):
    """Raised when a path is outside the workspace or protected."""


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """True when *path* is inside *root* (after resolving both)."""
    try:
        _norm(path).relative_to(_norm(root))
        return True
    except ValueError:
        return False


def protected_reason(path: str | os.PathLike[str]) -> str | None:
    """Return a human-readable reason if *path* is protected, else None."""
    resolved = _norm(path)
    lowered = str(resolved).lower()

    for root in PROTECTED_ROOTS:
        if is_within(resolved, root):
            return f"'{root}' is a protected system or application directory"

    for part in resolved.parts:
        if part.lower() in _SENSITIVE_DIR_NAMES:
            return f"path contains sensitive directory '{part}'"

    for pattern in _PROTECTED_PATH_SUFFIXES:
        if re.search(pattern, lowered):
            return "path matches a protected credential/browser/IDE location"

    name = resolved.name.lower()
    if name in {".env", ".env.local", ".env.production"} and not lowered.endswith(".env.example"):
        return "environment secret files are protected by default"
    return None


def check_path(
    path: str | os.PathLike[str],
    workspace: str | os.PathLike[str],
    *,
    must_exist: bool = False,
) -> Path:
    """Validate that *path* is inside the workspace and not protected.

    Returns the resolved path. Raises PathAccessError otherwise.
    """
    resolved = _norm(path)
    if not is_within(resolved, workspace):
        raise PathAccessError(
            f"Access denied: '{resolved}' is outside the workspace '{_norm(workspace)}'."
        )
    reason = protected_reason(resolved)
    if reason:
        raise PathAccessError(f"Access denied: {reason}.")
    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"'{resolved}' does not exist.")
    return resolved


# ---------------------------------------------------------------------------
# Command classification
# ---------------------------------------------------------------------------
#: Commands that are always refused, even at the highest permission level.
BLOCKED_COMMAND_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\brm\s+(-[a-z]*[rf][a-z]*\s+)+/(?:\s|$)", "recursive delete of a filesystem root"),
    (r"\bformat\b", "disk formatting"),
    (r"\bdiskpart\b", "disk partitioning"),
    (r"\bbcdedit\b", "boot configuration edits"),
    (r"\breg\s+(add|delete|import)\b", "registry modification"),
    (r"\bSet-ItemProperty\b.*HKLM", "registry modification"),
    (r"\bshutdown\b|\brestart-computer\b", "power state change"),
    (r"\bnet\s+user\b", "account modification"),
    (r"\bvssadmin\b", "shadow copy manipulation"),
    (r"\bcipher\s+/w\b", "disk wipe"),
    (r"\bsudo\b|\brunas\b|runas /user:administrator", "privilege elevation"),
    (r"\b(curl|wget|invoke-webrequest|iwr)\b[^|;]*\|\s*(bash|sh|pwsh|powershell)", "piping downloads into a shell"),
    (r"\bpip\s+install\s+--user\b.*\broot\b", "suspicious package install"),
    (r"Remove-Item\s+.*-Recurse.*(\\|/)(Windows|Program Files)", "system directory deletion"),
    (r":\(\)\s*\{.*\};:", "fork bomb"),
)

#: Commands permitted without an extra prompt (read-only / build / test actions).
SAFE_COMMAND_PATTERNS: tuple[str, ...] = (
    r"^python(\d(\.\d+)?)?(\.exe)?\b.*(-m\s+)?(pytest|unittest|py_compile|compileall)\b",
    r"^python(\d(\.\d+)?)?(\.exe)?\b[^;|&<>]*\.py\b",
    r"^python(\d(\.\d+)?)?(\.exe)?\s+--version$",
    r"^pytest\b",
    r"^pip\s+(list|show|--version|freeze)\b",
    r"^git\s+(status|diff|log|show|branch|add|commit|init|checkout|switch|stash|remote|rev-parse|ls-files)\b",
    r"^node\s+--version$|^npm\s+(test|run\s+test|--version)\b",
    r"^dir\b|^ls\b|^cat\b|^type\b",
    r"^echo\b",
    r"^where\b|^which\b",
    r"^flutter\s+(test|analyze)\b",
    r"^dotnet\s+(build|test)\b",
    r"^ruff\b|^black\b|^flake8\b|^mypy\b",
    r"^sqlite3\b.*\.(sql|db)\b",
)

#: Commands that install software or change the machine: extra approval + flag.
INSTALL_COMMAND_PATTERNS: tuple[str, ...] = (
    r"^pip\s+install\b",
    r"^python\s+-m\s+pip\s+install\b",
    r"^npm\s+(install|i|ci)\b",
    r"^winget\s+install\b",
    r"^choco\s+install\b",
    r"^ollama\s+(pull|rm)\b",
    r"^git\s+(clone|push|pull)\b",
    r"^docker\b",
    r"^conda\s+(install|create|update)\b",
)


class CommandRisk(str, enum.Enum):
    SAFE = "safe"
    NEEDS_APPROVAL = "needs_approval"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class CommandVerdict:
    risk: CommandRisk
    reason: str

    @property
    def allowed(self) -> bool:
        return self.risk is not CommandRisk.BLOCKED


def _normalise_executable(text: str) -> str:
    """Rewrite a quoted absolute executable to its bare file name.

    ``"C:\\...\\Scripts\\python.exe" --version`` becomes ``python.exe --version``
    so the allowlist patterns can recognise it.
    """
    match = re.match(r'^"([^"]+)"\s*(.*)$', text)
    if match:
        name = re.split(r"[\\/]", match.group(1).strip())[-1]
        if name.lower().endswith((".exe", ".cmd", ".bat")):
            return f"{name} {match.group(2)}".strip()
    return text


def classify_command(command: str, *, allow_install: bool = False) -> CommandVerdict:
    """Classify a shell command before it is executed."""
    text = " ".join(command.strip().split())
    if not text:
        return CommandVerdict(CommandRisk.BLOCKED, "empty command")
    text_for_matching = _normalise_executable(text)

    lowered = text_for_matching.lower()

    for pattern, reason in BLOCKED_COMMAND_PATTERNS:
        if re.search(pattern, lowered, re.IGNORECASE):
            return CommandVerdict(CommandRisk.BLOCKED, f"blocked: {reason}")

    # Chained commands are only acceptable when every part is safe.
    if re.search(r"[;&|]{1,2}", text):
        parts = [p for p in re.split(r"&&|\|\||[;|]", text) if p.strip()]
        verdicts = [classify_command(p, allow_install=allow_install) for p in parts]
        worst = max(verdicts, key=lambda v: list(CommandRisk).index(v.risk))
        return CommandVerdict(worst.risk, f"chained command: {worst.reason}")

    if re.search(r"\bdel\b|\brmdir\b|\brm\b\s+-rf", lowered):
        return CommandVerdict(CommandRisk.NEEDS_APPROVAL, "deletes files")

    if not allow_install:
        for pattern in INSTALL_COMMAND_PATTERNS:
            if re.search(pattern, lowered):
                return CommandVerdict(
                    CommandRisk.NEEDS_APPROVAL,
                    "installs dependencies or changes machine state",
                )

    for pattern in SAFE_COMMAND_PATTERNS:
        if re.search(pattern, text_for_matching, re.IGNORECASE):
            return CommandVerdict(CommandRisk.SAFE, "recognised safe command")

    return CommandVerdict(CommandRisk.NEEDS_APPROVAL, "unrecognised command")


def redact_secrets(text: str) -> str:
    """Remove obvious credentials from text before logging or display."""
    patterns = (
        (r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*\S+", r"\1=[REDACTED]"),
        (r"sk-[A-Za-z0-9]{16,}", "sk-[REDACTED]"),
        (r"AIza[0-9A-Za-z_\-]{30,}", "AIza[REDACTED]"),
    )
    out = text
    for pattern, repl in patterns:
        out = re.sub(pattern, repl, out)
    return out
