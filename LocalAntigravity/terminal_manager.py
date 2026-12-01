"""Controlled terminal execution.

Rules:
  * commands run inside the workspace only,
  * every command is classified by :mod:`safety` before running,
  * approval can be required per command,
  * output is captured, truncated and scrubbed of obvious secrets.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import safety

MAX_OUTPUT_CHARS = 12_000

ApprovalCallback = Callable[[str, str], bool]


@dataclass
class CommandResult:
    command: str
    cwd: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    blocked_reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.blocked_reason is None

    def as_dict(self) -> dict:
        return {
            "command": self.command,
            "cwd": self.cwd,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_s": round(self.duration_s, 2),
            "timed_out": self.timed_out,
            "blocked_reason": self.blocked_reason,
            "ok": self.ok,
        }


class TerminalManager:
    def __init__(
        self,
        workspace: str | Path,
        *,
        timeout: int = 300,
        allow_install: bool = False,
        approve: ApprovalCallback | None = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self.timeout = timeout
        self.allow_install = allow_install
        self.approve = approve

    def run(self, command: str, *, timeout: int | None = None) -> CommandResult:
        command = command.strip()
        verdict = safety.classify_command(command, allow_install=self.allow_install)

        if verdict.risk is safety.CommandRisk.BLOCKED:
            return CommandResult(
                command=command,
                cwd=str(self.workspace),
                exit_code=None,
                stdout="",
                stderr=f"Command refused by safety policy: {verdict.reason}",
                duration_s=0.0,
                blocked_reason=verdict.reason,
            )

        if verdict.risk is safety.CommandRisk.NEEDS_APPROVAL:
            if self.approve is None:
                return CommandResult(
                    command=command,
                    cwd=str(self.workspace),
                    exit_code=None,
                    stdout="",
                    stderr=(
                        "Command needs approval but no approval handler is configured. "
                        f"Reason: {verdict.reason}"
                    ),
                    duration_s=0.0,
                    blocked_reason="approval required",
                )
            if not self.approve(command, verdict.reason):
                return CommandResult(
                    command=command,
                    cwd=str(self.workspace),
                    exit_code=None,
                    stdout="",
                    stderr="Command was declined by the user.",
                    duration_s=0.0,
                    blocked_reason="declined by user",
                )

        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["PYTHONUNBUFFERED"] = "1"

        started = time.time()
        try:
            completed = subprocess.run(
                command,
                shell=True,
                cwd=str(self.workspace),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.timeout,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            return CommandResult(
                command=command,
                cwd=str(self.workspace),
                exit_code=None,
                stdout=self._clip(safety.redact_secrets(exc.stdout or "")),
                stderr=f"Command timed out after {timeout or self.timeout}s",
                duration_s=time.time() - started,
                timed_out=True,
            )
        except OSError as exc:
            return CommandResult(
                command=command,
                cwd=str(self.workspace),
                exit_code=None,
                stdout="",
                stderr=f"Failed to start command: {exc}",
                duration_s=time.time() - started,
            )

        return CommandResult(
            command=command,
            cwd=str(self.workspace),
            exit_code=completed.returncode,
            stdout=self._clip(safety.redact_secrets(completed.stdout or "")),
            stderr=self._clip(safety.redact_secrets(completed.stderr or "")),
            duration_s=time.time() - started,
        )

    @staticmethod
    def _clip(text: str) -> str:
        if len(text) <= MAX_OUTPUT_CHARS:
            return text
        return text[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
