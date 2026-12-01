"""Workspace inspection and safe file operations.

Every file write goes through a backup + path check so the user can always
recover the previous version from ``logs/backups``.
"""

from __future__ import annotations

import difflib
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import safety

IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    "target",
    ".idea",
    ".vscode",
    "logs",
    ".backups",
}

LANGUAGE_BY_EXT = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript (React)",
    ".ts": "TypeScript",
    ".tsx": "TypeScript (React)",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sql": "SQL",
    ".pls": "PL/SQL",
    ".pks": "PL/SQL",
    ".pkb": "PL/SQL",
    ".java": "Java",
    ".cs": "C#",
    ".go": "Go",
    ".rb": "Ruby",
    ".php": "PHP",
    ".rs": "Rust",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".md": "Markdown",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".ps1": "PowerShell",
    ".sh": "Shell",
}

CONFIG_FILES = {
    "requirements.txt",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "package.json",
    "tsconfig.json",
    "Dockerfile",
    "docker-compose.yml",
    "Makefile",
    ".gitignore",
    "app.py",
    "wsgi.py",
    "manage.py",
    "vite.config.js",
    ".env.example",
    "pytest.ini",
    "tox.ini",
}

BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf",
    ".zip", ".gz", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib",
    ".mp3", ".mp4", ".mov", ".wav", ".gguf", ".bin", ".pyc", ".onnx",
}

MAX_FILE_BYTES = 400_000


@dataclass
class WorkspaceInfo:
    root: str
    languages: dict[str, int] = field(default_factory=dict)
    config_files: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    file_count: int = 0
    total_bytes: int = 0

    def as_dict(self) -> dict:
        return {
            "root": self.root,
            "languages": self.languages,
            "config_files": self.config_files,
            "tests": self.tests,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
        }


class WorkspaceManager:
    """Reads, analyses and modifies files inside a single workspace root."""

    def __init__(self, root: str | Path, backups_dir: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.backups_dir = Path(backups_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    # -- paths ---------------------------------------------------------------
    def resolve(self, relative: str, *, must_exist: bool = False) -> Path:
        """Resolve a workspace-relative path through the safety checks."""
        candidate = Path(relative)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        return safety.check_path(candidate, self.root, must_exist=must_exist)

    def relative(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root)).replace("\\", "/")
        except ValueError:
            # Not inside the workspace (often already relative): normalise the
            # separators anyway, or backup lookups silently miss on Windows.
            return str(path).replace("\\", "/")

    # -- inspection ----------------------------------------------------------
    def iter_files(self, limit: int = 4000):
        count = 0
        for path in self.root.rglob("*"):
            if count >= limit:
                return
            if any(part in IGNORED_DIRS for part in path.parts):
                continue
            if path.is_file():
                count += 1
                yield path

    def scan(self) -> WorkspaceInfo:
        info = WorkspaceInfo(root=str(self.root))
        for path in self.iter_files():
            ext = path.suffix.lower()
            if ext in BINARY_EXTS:
                continue
            info.file_count += 1
            try:
                info.total_bytes += path.stat().st_size
            except OSError:
                pass
            language = LANGUAGE_BY_EXT.get(ext)
            if language:
                info.languages[language] = info.languages.get(language, 0) + 1
            name = path.name
            rel = self.relative(path)
            if name in CONFIG_FILES:
                info.config_files.append(rel)
            if name.startswith("test_") or name.endswith("_test.py") or "tests" in path.parts:
                info.tests.append(rel)
        info.languages = dict(sorted(info.languages.items(), key=lambda kv: -kv[1]))
        info.config_files = sorted(info.config_files)[:25]
        info.tests = sorted(info.tests)[:25]
        return info

    def tree(self, max_entries: int = 400) -> list[dict]:
        entries = []
        for path in self.iter_files(limit=max_entries):
            rel = self.relative(path)
            entries.append({"path": rel, "name": path.name, "is_dir": False})
        return entries

    def nested_tree(self, max_entries: int = 800) -> list[dict]:
        """The workspace as a directory tree: dirs first, then files."""
        root: dict = {"children": {}}
        for path in self.iter_files(limit=max_entries):
            rel = self.relative(path)
            parts = rel.split("/")
            node = root
            prefix = ""
            for part in parts[:-1]:
                prefix = f"{prefix}/{part}" if prefix else part
                node = node["children"].setdefault(
                    part, {"name": part, "path": prefix, "type": "dir", "children": {}}
                )
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            node["children"][parts[-1]] = {
                "name": parts[-1],
                "path": rel,
                "type": "file",
                "size": size,
                "language": LANGUAGE_BY_EXT.get(path.suffix.lower(), ""),
            }
        return self._sorted_nodes(root["children"])

    def _sorted_nodes(self, children: dict) -> list[dict]:
        nodes = []
        for node in sorted(children.values(), key=lambda n: (n["type"] != "dir", n["name"].lower())):
            if node["type"] == "dir":
                nodes.append(
                    {
                        "name": node["name"],
                        "path": node["path"],
                        "type": "dir",
                        "children": self._sorted_nodes(node["children"]),
                    }
                )
            else:
                nodes.append(node)
        return nodes

    def latest_backup(self, relative: str) -> Path | None:
        """The newest backup of a workspace file, if one exists."""
        name = self.relative(Path(relative)).replace("/", "__")
        matches = [p for p in self.backups_dir.glob(f"**/{name}") if p.is_file()]
        if not matches:
            return None
        return max(matches, key=lambda p: p.stat().st_mtime)

    def diff_against_backup(self, relative: str) -> str:
        """Unified diff between the newest backup and the current file."""
        path = self.resolve(relative, must_exist=True)
        backup = self.latest_backup(relative)
        if backup is None:
            return ""
        before = backup.read_text(encoding="utf-8", errors="replace")
        after = path.read_text(encoding="utf-8", errors="replace")
        if before == after:
            return ""
        return self.diff(before, after, self.relative(path))

    def dependencies(self) -> dict:
        """Best-effort dependency discovery for the languages we support."""
        result: dict[str, list[str]] = {}
        req = self.root / "requirements.txt"
        if req.is_file():
            result["python"] = [
                line.strip()
                for line in req.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip() and not line.strip().startswith("#")
            ][:60]
        pkg = self.root / "package.json"
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
                deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
                result["node"] = [f"{k}@{v}" for k, v in list(deps.items())[:60]]
            except (json.JSONDecodeError, OSError):
                pass
        pyproj = self.root / "pyproject.toml"
        if pyproj.is_file():
            result.setdefault("python_config", []).append("pyproject.toml")
        return result

    def summary(self) -> str:
        """A compact project brief to put in the model's context."""
        info = self.scan()
        lines = [f"Workspace: {info.root}", f"Files scanned: {info.file_count}"]
        if info.languages:
            langs = ", ".join(f"{k} ({v})" for k, v in list(info.languages.items())[:8])
            lines.append(f"Languages: {langs}")
        if info.config_files:
            lines.append("Config/entry files: " + ", ".join(info.config_files[:12]))
        if info.tests:
            lines.append("Tests: " + ", ".join(info.tests[:10]))
        deps = self.dependencies()
        if deps.get("python"):
            lines.append("Python deps: " + ", ".join(deps["python"][:15]))
        if deps.get("node"):
            lines.append("Node deps: " + ", ".join(deps["node"][:15]))

        top = self._top_level()
        if top:
            lines.append("Top level: " + ", ".join(top))
        return "\n".join(lines)

    def _top_level(self) -> list[str]:
        names: list[str] = []
        for child in sorted(self.root.iterdir()):
            if child.name in IGNORED_DIRS:
                continue
            names.append(child.name + ("/" if child.is_dir() else ""))
            if len(names) >= 20:
                break
        return names

    # -- reading -------------------------------------------------------------
    def read_file(self, relative: str, max_chars: int = 40_000) -> str:
        path = self.resolve(relative, must_exist=True)
        if path.suffix.lower() in BINARY_EXTS:
            raise ValueError(f"'{relative}' is a binary file and cannot be read as text")
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"'{relative}' is too large to read ({size} bytes)")
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n... [truncated, file has {len(text)} characters]"
        return text

    def search(self, needle: str, max_results: int = 60) -> list[dict]:
        hits: list[dict] = []
        for path in self.iter_files():
            if path.suffix.lower() in BINARY_EXTS:
                continue
            try:
                for number, line in enumerate(
                    path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
                ):
                    if needle in line:
                        hits.append(
                            {
                                "file": self.relative(path),
                                "line": number,
                                "text": line.strip()[:200],
                            }
                        )
                        if len(hits) >= max_results:
                            return hits
            except (OSError, UnicodeError):
                continue
        return hits

    # -- writing -------------------------------------------------------------
    def _backup(self, path: Path) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = self.backups_dir / stamp / self.relative(path).replace("/", "__")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        return str(target)

    def write_file(self, relative: str, content: str, *, overwrite: bool = True) -> dict:
        path = self.resolve(relative)
        existed = path.exists()
        if existed and not overwrite:
            raise FileExistsError(f"'{relative}' already exists")
        backup = self._backup(path) if existed else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        return {
            "path": self.relative(path),
            "created": not existed,
            "backup": backup,
            "bytes": len(content.encode("utf-8")),
        }

    def edit_file(self, relative: str, old: str, new: str) -> dict:
        path = self.resolve(relative, must_exist=True)
        original = path.read_text(encoding="utf-8", errors="replace")
        occurrences = original.count(old)
        if occurrences == 0:
            raise ValueError("The text to replace was not found in the file")
        if occurrences > 1:
            raise ValueError(f"The text to replace appears {occurrences} times; be more specific")
        backup = self._backup(path)
        updated = original.replace(old, new, 1)
        path.write_text(updated, encoding="utf-8", newline="\n")
        return {
            "path": self.relative(path),
            "backup": backup,
            "diff": self.diff(original, updated, self.relative(path)),
        }

    def delete_file(self, relative: str) -> dict:
        path = self.resolve(relative, must_exist=True)
        if path.is_dir():
            raise IsADirectoryError(f"'{relative}' is a directory; refusing to delete")
        backup = self._backup(path)
        path.unlink()
        return {"path": self.relative(path), "backup": backup, "deleted": True}

    def make_dir(self, relative: str) -> dict:
        path = self.resolve(relative)
        path.mkdir(parents=True, exist_ok=True)
        return {"path": self.relative(path), "created": True}

    @staticmethod
    def diff(before: str, after: str, name: str) -> str:
        return "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"a/{name}",
                tofile=f"b/{name}",
            )
        )
