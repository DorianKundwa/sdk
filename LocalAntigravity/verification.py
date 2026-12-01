"""Deterministic verification gate.

An agent task is tracked as two lists: the files it changed and the checks it
ran. The task status is derived from those two lists by plain rules. The model
is never asked whether the work is done, and a tool result is never trusted
just because it arrived without an exception.

Vocabulary
----------
change   a file the agent created, edited or deleted
check    a command that can prove something: a test run, a syntax check, a
         linter or a type checker
covers   a check covers a change when the check ran *after* the change and the
         check is capable of exercising that file's language

Rules (see ``VerificationTracker.evaluate``)
--------------------------------------------
1. no changes                     -> NO_CHANGES
2. a check failed after a change  -> FAILED
3. every change covered by a pass -> VERIFIED
4. anything else                  -> UNVERIFIED (with the reason)

Deliberate limitation: a green test suite is treated as covering changed source
files of the same language. That is an assumption about the project, not proof
that the whole application works, so it is reported as coverage rather than as
certainty.
"""

from __future__ import annotations

import enum
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Languages
# ---------------------------------------------------------------------------
#: suffix -> coarse language family used for coverage matching.
_LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "node",
    ".jsx": "node",
    ".mjs": "node",
    ".cjs": "node",
    ".ts": "node",
    ".tsx": "node",
    ".dart": "dart",
    ".cs": "dotnet",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "java",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cpp": "c",
    ".hpp": "c",
    ".cc": "c",
    ".html": "web",
    ".htm": "web",
    ".css": "web",
    ".scss": "web",
}

#: Files with these suffixes never need a runtime check of their own; they are
#: covered when any check for their language passes.
_TEXTUAL_SUFFIXES = {
    ".md",
    ".txt",
    ".rst",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".env.example",
    ".gitignore",
}


_SKIP_DIRS = {
    ".git",
    ".hg",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    "target",
    "logs",
}


def _walk_files(root: Path, limit: int = 3000):
    for path in root.rglob("*"):
        if limit <= 0:
            return
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        if any(part in _SKIP_DIRS for part in parts):
            continue
        if path.is_file():
            limit -= 1
            yield path


def detect_check_command(workspace: str | Path) -> tuple[str, str]:
    """The command this project uses to verify itself, plus why.

    Only the project's own tooling is used - nothing is installed or guessed.
    """
    root = Path(workspace)
    if not root.is_dir():
        return "", "workspace does not exist"

    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
            scripts = data.get("scripts") if isinstance(data, dict) else None
            if isinstance(scripts, dict) and scripts.get("test"):
                return "npm test", "package.json defines a test script"
        except (OSError, json.JSONDecodeError):
            pass

    python_files = []
    python_tests = []
    for path in _walk_files(root):
        if path.suffix != ".py":
            continue
        python_files.append(path)
        if is_test_path(path):
            python_tests.append(path)
        if len(python_files) > 40:
            break

    if python_tests:
        return (
            f'"{sys.executable}" -m pytest -q',
            f"{len(python_tests)} Python test file(s) found",
        )
    if python_files:
        return (
            f'"{sys.executable}" -m compileall -q .',
            "no tests found, so only a syntax check is possible",
        )
    return "", "no test or check command could be detected for this project"


def language_for(path: str | Path) -> str:
    """Coarse language family for a path, or ``"other"``."""
    name = Path(str(path)).name.lower()
    if name in {".gitignore", "dockerfile", "makefile"}:
        return "text"
    suffix = Path(name).suffix
    return _LANGUAGE_BY_SUFFIX.get(suffix, "text" if suffix in _TEXTUAL_SUFFIXES else "other")


def is_test_path(path: str | Path) -> bool:
    """True when the path looks like a test file."""
    name = Path(str(path)).name.lower()
    parts = {p.lower() for p in Path(str(path)).parts}
    return (
        name.startswith("test_")
        or name.endswith(("_test.py", "_test.js", "_test.ts", ".test.js", ".test.ts", ".spec.js", ".spec.ts"))
        or bool(parts & {"tests", "test", "__tests__", "spec"})
    )


# ---------------------------------------------------------------------------
# Check classification
# ---------------------------------------------------------------------------
class CheckKind(str, enum.Enum):
    TESTS = "tests"
    SYNTAX = "syntax"
    TYPECHECK = "typecheck"
    LINT = "lint"
    NONE = "none"


@dataclass(frozen=True)
class CheckSpec:
    """What a command can prove, decided by pattern matching only."""

    kind: CheckKind
    runner: str = ""
    language: str = ""
    #: Files named explicitly by the command (syntax checks only).
    targets: tuple[str, ...] = ()
    #: True when the command compiles/checks a whole tree without naming files.
    whole_tree: bool = False


#: (pattern, runner name, language the runner exercises)
_TEST_RUNNERS: tuple[tuple[str, str, str], ...] = (
    (r"\bpytest\b", "pytest", "python"),
    (r"\bpython[^\s;&|]*\s+-m\s+unittest\b|\bunittest\b", "unittest", "python"),
    (r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b", "npm", "node"),
    (r"\b(?:npx\s+)?(?:jest|vitest|mocha)\b", "jest", "node"),
    (r"\bflutter\s+test\b", "flutter", "dart"),
    (r"\bdotnet\s+test\b", "dotnet", "dotnet"),
    (r"\bcargo\s+test\b", "cargo", "rust"),
    (r"\bgo\s+test\b", "go", "go"),
    (r"\b(?:mvn|maven)\b[^;&|]*\btest\b|\bgradle\b[^;&|]*\btest\b", "maven", "java"),
)

#: (pattern, runner, language) for type checkers.
_TYPECHECKERS: tuple[tuple[str, str, str], ...] = (
    (r"\bmypy\b", "mypy", "python"),
    (r"\bpyright\b", "pyright", "python"),
    (r"\btsc\b(?![^;&|]*--check)", "tsc", "node"),
    (r"\bdart\s+(?:analyze|analyzer)\b", "dart", "dart"),
)

#: (pattern, runner, language) for linters.
_LINTERS: tuple[tuple[str, str, str], ...] = (
    (r"\bruff\s+check\b", "ruff", "python"),
    (r"\bflake8\b", "flake8", "python"),
    (r"\bpylint\b", "pylint", "python"),
    (r"\b(?:black|ruff\s+format)\b[^;&|]*--check\b", "black", "python"),
    (r"\beslint\b", "eslint", "node"),
    (r"\bcargo\s+clippy\b", "clippy", "rust"),
)

#: Syntax-only checks: (pattern, runner, language, whole_tree).
_SYNTAX_CHECKS: tuple[tuple[str, str, str, bool], ...] = (
    (r"\bpy_compile\b", "py_compile", "", False),
    (r"\bcompileall\b", "compileall", "python", True),
    (r"\bnode\s+--check\b", "node-check", "node", False),
    (r"\bphp\s+-l\b", "php-lint", "php", False),
)

#: Arguments that look like a file path in a command line.
_PATH_ARG = re.compile(
    r"""(?P<path>(?:[A-Za-z]:[\\/]|\/|\.{1,2}[\\/])?[^\s"';|&<>]+\.[A-Za-z0-9_]{1,12})"""
)


def _explicit_targets(command: str) -> tuple[str, ...]:
    targets = []
    for match in _PATH_ARG.finditer(command):
        raw = match.group("path").strip()
        if not raw or raw.startswith("-"):
            continue
        targets.append(raw.replace("\\", "/"))
    return tuple(dict.fromkeys(targets))


def classify_check(command: str) -> CheckSpec:
    """Decide what a command can prove. Pure pattern matching, no model."""
    text = " ".join((command or "").strip().split())
    if not text:
        return CheckSpec(CheckKind.NONE)
    lowered = text.lower()

    for pattern, runner, language in _TEST_RUNNERS:
        if re.search(pattern, lowered):
            return CheckSpec(CheckKind.TESTS, runner, language)
    for pattern, runner, language, whole_tree in _SYNTAX_CHECKS:
        if re.search(pattern, lowered):
            return CheckSpec(
                CheckKind.SYNTAX,
                runner,
                language,
                () if whole_tree else _explicit_targets(text),
                whole_tree,
            )
    for pattern, runner, language in _TYPECHECKERS:
        if re.search(pattern, lowered):
            return CheckSpec(CheckKind.TYPECHECK, runner, language)
    for pattern, runner, language in _LINTERS:
        if re.search(pattern, lowered):
            return CheckSpec(CheckKind.LINT, runner, language)
    return CheckSpec(CheckKind.NONE)


# ---------------------------------------------------------------------------
# Outcome parsing
# ---------------------------------------------------------------------------
#: ``1 passed``, ``2 failed``, ``3 passed, 1 warning``
_PYTEST_COUNT = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)")
_PYTEST_NO_TESTS = re.compile(r"no tests ran|collected 0 items|0 tests collected")
_JEST_SUMMARY = re.compile(r"^\s*tests:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_JEST_COUNT = re.compile(r"(\d+)\s+(passed|failed|total|pending|skipped)", re.IGNORECASE)


@dataclass(frozen=True)
class Outcome:
    ok: bool | None
    ran_tests: int = 0
    summary: str = ""

    @property
    def known(self) -> bool:
        return self.ok is not None


def parse_outcome(spec: CheckSpec, output: str, error: str | None = None) -> Outcome:
    """Read pass/fail out of a command's output.

    ``run_command`` returns text only - no exit code - so the summary lines
    pytest and Jest always print are the reliable signal. An unrecognisable
    output yields ``ok=None``, which never counts as verification.
    """
    text = output or ""
    if error:
        return Outcome(False, 0, (error or "").strip()[:200] or "tool error")

    # py_compile, tsc, ruff and friends print nothing when they pass, so empty
    # output is evidence of success for these - unlike a test runner, which
    # always prints a summary.
    if spec.kind in (CheckKind.SYNTAX, CheckKind.TYPECHECK, CheckKind.LINT):
        if not text.strip():
            return Outcome(True, 0, "no problems reported")
        lowered = text.lower()
        failure = re.search(r"\berror\b|\bfailed\b|\binvalid\b|\bfound \d+\b.*\bissue", lowered)
        last = text.strip().splitlines()[-1][:200]
        return Outcome(not bool(failure), 0, last)

    if not text.strip():
        return Outcome(None)

    if spec.runner in ("pytest", "unittest"):
        if _PYTEST_NO_TESTS.search(text):
            return Outcome(None, 0, "no tests were collected")
        counts = {name: int(value) for value, name in _PYTEST_COUNT.findall(text)}
        passed = counts.get("passed", 0) + counts.get("xpassed", 0)
        failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
        ran = passed + failed
        if re.search(r"^\s*OK\b", text, re.MULTILINE) and not failed:
            return Outcome(True, passed or 1, "OK")
        if re.search(r"^\s*FAILED\b", text, re.MULTILINE) or failed:
            return Outcome(False, ran, f"{failed} failed, {passed} passed")
        if passed:
            return Outcome(True, passed, f"{passed} passed")
        return Outcome(None)

    if spec.runner in ("npm", "jest"):
        match = _JEST_SUMMARY.search(text)
        if match:
            counts = {name.lower(): int(value) for value, name in _JEST_COUNT.findall(match.group(1))}
            failed = counts.get("failed", 0)
            passed = counts.get("passed", 0)
            if failed or re.search(r"\btests:.*failed", text, re.IGNORECASE):
                return Outcome(False, failed + passed, f"{failed} failed, {passed} passed")
            if passed:
                return Outcome(True, passed, f"{passed} passed")
            return Outcome(None)
        if re.search(r"\b\d+ (?:tests? )?passed\b", text):
            count = int(re.search(r"(\d+) (?:tests? )?passed", text).group(1))
            return Outcome(True, count, f"{count} passed")
        return Outcome(None)

    # flutter test / dotnet test / cargo test / go test
    if re.search(r"\ball tests passed\b|\d+ (?:tests? )?passed\b", text, re.IGNORECASE):
        if re.search(r"\b\d+ (?:tests? )?failed\b|\bfailed\b", text, re.IGNORECASE):
            return Outcome(False, 1, "failures reported")
        return Outcome(True, 1, "tests passed")
    if re.search(r"\b\d+ (?:tests? )?failed\b", text, re.IGNORECASE):
        return Outcome(False, 1, "failures reported")
    return Outcome(None)


# ---------------------------------------------------------------------------
# Task model
# ---------------------------------------------------------------------------
class ChangeKind(str, enum.Enum):
    CREATED = "created"
    EDITED = "edited"
    DELETED = "deleted"


class TaskStatus(str, enum.Enum):
    NO_CHANGES = "no_changes"
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    FAILED = "failed"


@dataclass
class Change:
    path: str
    kind: ChangeKind
    at: float = field(default_factory=time.time)

    @property
    def language(self) -> str:
        return language_for(self.path)

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "kind": self.kind.value,
            "language": self.language,
            "at": self.at,
            "is_test": is_test_path(self.path),
        }


@dataclass
class Check:
    command: str
    kind: CheckKind
    ok: bool | None
    at: float = field(default_factory=time.time)
    runner: str = ""
    language: str = ""
    ran_tests: int = 0
    targets: tuple[str, ...] = ()
    whole_tree: bool = False
    summary: str = ""
    source: str = "agent"  # "agent" (the model ran it) | "gate" (we ran it)
    output_tail: str = ""

    @property
    def strength(self) -> str:
        """How much a passing check actually proves."""
        if self.kind is CheckKind.TESTS:
            return "tests"
        if self.kind is CheckKind.TYPECHECK:
            return "typecheck"
        if self.kind is CheckKind.LINT:
            return "lint"
        if self.kind is CheckKind.SYNTAX:
            return "syntax"
        return "none"

    def covers(self, change: Change) -> bool:
        """Deterministic coverage rule for one change."""
        if self.ok is not True or self.at <= change.at:
            return False
        language = change.language

        if self.kind is CheckKind.TESTS:
            # A suite covers source files of its own language, and test files.
            return self.language == language and self.ran_tests > 0

        if self.kind is CheckKind.SYNTAX:
            if self.whole_tree:
                return self.language == language
            if not self.targets:
                # A syntax check that named no file proves nothing specific.
                return False
            normalised = {_normalise_target(t) for t in self.targets}
            return any(
                _normalise_target(change.path).endswith(t) or t.endswith(_normalise_target(change.path))
                for t in normalised
            )

        if self.kind in (CheckKind.LINT, CheckKind.TYPECHECK):
            return self.language == language

        return False

    def as_dict(self) -> dict:
        return {
            "command": self.command,
            "kind": self.kind.value,
            "ok": self.ok,
            "at": self.at,
            "runner": self.runner,
            "language": self.language,
            "ran_tests": self.ran_tests,
            "strength": self.strength,
            "summary": self.summary,
            "source": self.source,
            "output_tail": self.output_tail[-1200:],
        }


def _normalise_target(path: str) -> str:
    return path.replace("\\", "/").lower().strip()


#: Ordered weakest to strongest evidence.
_STRENGTH_ORDER = ("syntax", "lint", "typecheck", "tests")


@dataclass
class Evaluation:
    status: TaskStatus
    changes: list[Change]
    checks: list[Check]
    uncovered: list[Change] = field(default_factory=list)
    failed_check: Check | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def evidence(self) -> str:
        """The weakest evidence that the passing checks relied on."""
        covering = [c for c in self.checks if c.ok is True]
        if not covering:
            return "none"
        ranks = [_STRENGTH_ORDER.index(c.strength) for c in covering if c.strength in _STRENGTH_ORDER]
        if not ranks:
            return "none"
        return _STRENGTH_ORDER[min(ranks)]

    @property
    def claim_allowed(self) -> bool:
        """True only when the gate can back up a 'done' claim."""
        return self.status in (TaskStatus.VERIFIED, TaskStatus.NO_CHANGES)

    def headline(self) -> str:
        """One short line for the UI status bar."""
        if self.status is TaskStatus.VERIFIED:
            if self.evidence == "syntax":
                return "Verified (syntax only) — code compiles, but no test or type check ran"
            if self.evidence == "lint":
                return "Verified (lint only) — the linter passed, no tests ran"
            if self.evidence == "typecheck":
                return "Verified (types only) — the type checker passed, no tests ran"
            return f"Verified — tests passed after the changes"
        if self.status is TaskStatus.FAILED:
            command = self.failed_check.command if self.failed_check else "a check"
            return f"Failed — `{command}` did not pass"
        if self.status is TaskStatus.UNVERIFIED:
            count = len(self.changes)
            files = "1 file" if count == 1 else f"{count} files"
            return f"Unverified — {files} changed, no check passed afterwards"
        return "No changes yet"

    def note(self) -> str:
        """Deterministic text appended to an assistant message when unproven."""
        if self.claim_allowed:
            return ""
        lines = [f"Verification gate: {self.status.value.upper()} — {self.headline().split('— ', 1)[-1]}."]
        if self.uncovered:
            names = ", ".join(c.path for c in self.uncovered[:6])
            lines.append(f"Changed without a passing check: {names}")
        if self.failed_check:
            lines.append(f"Last failing check: {self.failed_check.command}")
        lines.append("Work is not confirmed; run a test or check to verify it.")
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "status": self.status.value,
            "headline": self.headline(),
            "changes": [c.as_dict() for c in self.changes],
            "checks": [c.as_dict() for c in self.checks],
            "uncovered": [c.path for c in self.uncovered],
            "failed_check": self.failed_check.as_dict() if self.failed_check else None,
            "claim_allowed": self.claim_allowed,
            "evidence": self.evidence,
            "reasons": self.reasons,
        }


class VerificationTracker:
    """Records changes and checks for the current task and judges it."""

    #: Keeps a runaway agent from growing the lists without bound.
    MAX_ENTRIES = 400

    def __init__(self, workspace: str | Path | None = None):
        self.workspace = Path(workspace).resolve() if workspace else None
        self.task_id: str = ""
        self.started_at: float = time.time()
        self.changes: list[Change] = []
        self.checks: list[Check] = []

    # -- task lifecycle ------------------------------------------------------
    def start_task(self, workspace: str | Path | None = None, task_id: str = "") -> None:
        if workspace is not None:
            self.workspace = Path(workspace).resolve()
        self.task_id = task_id or time.strftime("%H%M%S")
        self.started_at = time.time()
        self.changes = []
        self.checks = []

    def relative(self, path: str | Path) -> str:
        text = str(path)
        if self.workspace:
            try:
                return Path(text).resolve().relative_to(self.workspace).as_posix()
            except (ValueError, OSError):
                pass
        return text.replace("\\", "/")

    # -- recording -----------------------------------------------------------
    def record_change(self, path: str | Path, kind: ChangeKind | str) -> Change | None:
        """Record a file change, collapsing repeats of the same file."""
        relative = self.relative(path)
        if not relative:
            return None
        if isinstance(kind, str):
            kind = ChangeKind(kind)

        for existing in self.changes:
            if existing.path == relative:
                # created -> edited stays "created"; anything -> deleted wins.
                if kind is ChangeKind.DELETED:
                    existing.kind = ChangeKind.DELETED
                    existing.at = time.time()
                elif existing.kind is not ChangeKind.CREATED:
                    existing.kind = kind
                    existing.at = time.time()
                return existing

        change = Change(path=relative, kind=kind)
        self.changes.append(change)
        del self.changes[: -self.MAX_ENTRIES]
        return change

    def record_check(
        self,
        command: str,
        *,
        ok: bool | None,
        source: str = "agent",
        output: str = "",
        error: str | None = None,
        spec: CheckSpec | None = None,
        summary: str = "",
        ran_tests: int | None = None,
    ) -> Check | None:
        """Record a command that may count as verification."""
        spec = spec or classify_check(command)
        if spec.kind is CheckKind.NONE:
            return None
        if ran_tests is None or ok is None or not summary:
            outcome = parse_outcome(spec, output, error)
            ok = outcome.ok if ok is None else ok
            ran_tests = outcome.ran_tests if ran_tests is None else ran_tests
            summary = summary or outcome.summary

        check = Check(
            command=command,
            kind=spec.kind,
            ok=ok,
            runner=spec.runner,
            language=spec.language,
            ran_tests=ran_tests or 0,
            targets=spec.targets,
            whole_tree=spec.whole_tree,
            summary=summary,
            source=source,
            output_tail=(output or error or "")[-2000:],
        )
        self.checks.append(check)
        del self.checks[: -self.MAX_ENTRIES]
        return check

    def record_command(self, command: str, output: str = "", error: str | None = None) -> Check | None:
        """Record a command the agent ran, parsing pass/fail from its output."""
        return self.record_check(command, ok=None, source="agent", output=output, error=error)

    # -- judgement -----------------------------------------------------------
    def evaluate(self) -> Evaluation:
        changes = sorted(self.changes, key=lambda c: c.at)
        checks = sorted(self.checks, key=lambda c: c.at)

        if not changes:
            return Evaluation(TaskStatus.NO_CHANGES, changes, checks, reasons=["no files changed"])

        first_change = changes[0].at
        failed = [c for c in checks if c.ok is False and c.at >= first_change]
        if failed:
            last = failed[-1]
            return Evaluation(
                TaskStatus.FAILED,
                changes,
                checks,
                failed_check=last,
                reasons=[f"`{last.command}` did not pass: {last.summary or 'failure reported'}"],
            )

        successful = [c for c in checks if c.ok is True]
        uncovered = [c for c in changes if not any(check.covers(c) for check in successful)]
        if uncovered:
            reasons = []
            for change in uncovered:
                if not successful:
                    reasons.append(f"`{change.path}` changed and no check ran afterwards")
                else:
                    others = ", ".join(sorted({c.kind.value for c in successful}))
                    reasons.append(
                        f"`{change.path}` ({change.language}) is not covered by the checks that ran ({others})"
                    )
            return Evaluation(TaskStatus.UNVERIFIED, changes, checks, uncovered=uncovered, reasons=reasons)

        return Evaluation(
            TaskStatus.VERIFIED,
            changes,
            checks,
            reasons=[f"{len(successful)} check(s) passed after the last change"],
        )

    def summary(self) -> dict:
        evaluation = self.evaluate()
        data = evaluation.as_dict()
        data["task_id"] = self.task_id
        data["started_at"] = self.started_at
        return data
