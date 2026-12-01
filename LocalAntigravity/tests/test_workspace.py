import pytest

import safety
from workspace_manager import WorkspaceManager


@pytest.fixture()
def workspace(tmp_path):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "requirements.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    (root / "index.html").write_text("<html></html>", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_app.py").write_text("def test_add():\n    assert True\n", encoding="utf-8")
    return WorkspaceManager(root, tmp_path / "backups")


def test_scan_detects_languages_and_configs(workspace):
    info = workspace.scan()
    assert info.languages["Python"] == 2  # src/app.py and tests/test_app.py
    assert info.languages["HTML"] == 1
    assert "requirements.txt" in info.config_files
    assert any("test_app.py" in t for t in info.tests)


def test_summary_mentions_workspace_and_deps(workspace):
    summary = workspace.summary()
    assert "Workspace:" in summary
    assert "Python" in summary
    assert "flask" in summary.lower()


def test_read_file_roundtrip(workspace):
    assert "def add" in workspace.read_file("src/app.py")


def test_write_creates_file_and_backup_on_overwrite(workspace):
    created = workspace.write_file("src/new.py", "x = 1\n")
    assert created["created"] is True
    assert created["backup"] is None

    updated = workspace.write_file("src/new.py", "x = 2\n")
    assert updated["created"] is False
    assert updated["backup"] and __import__("pathlib").Path(updated["backup"]).is_file()


def test_edit_file_requires_unique_match(workspace):
    result = workspace.edit_file("src/app.py", "return a + b", "return a + b  # sum")
    assert "return a + b  # sum" in workspace.read_file("src/app.py")
    assert result["diff"].startswith("---")
    with pytest.raises(ValueError):
        workspace.edit_file("src/app.py", "nope-not-here", "x")


def test_delete_file_keeps_a_backup(workspace):
    result = workspace.delete_file("index.html")
    assert result["deleted"]
    assert not (workspace.root / "index.html").exists()
    assert __import__("pathlib").Path(result["backup"]).is_file()


def test_escaping_the_workspace_is_denied(workspace):
    with pytest.raises(safety.PathAccessError):
        workspace.read_file("../../secret.txt")
    with pytest.raises(safety.PathAccessError):
        workspace.write_file("../escape.py", "boom")


def test_search_finds_text(workspace):
    hits = workspace.search("return a + b")
    assert hits and hits[0]["file"] == "src/app.py"


def test_make_dir(workspace):
    workspace.make_dir("src/sub")
    assert (workspace.root / "src" / "sub").is_dir()
