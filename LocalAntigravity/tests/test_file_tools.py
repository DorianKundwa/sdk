"""Tests for the custom file tools (delete with confirmation, mkdir)."""

import asyncio
import threading
from pathlib import Path

import pytest

import safety
from agent import ApprovalBroker, build_file_tools
from verification import VerificationTracker


class FakeWorker:
    """Minimal stand-in for AgentWorker (no SDK, no model)."""

    def __init__(self, settings, approvals):
        self.settings = settings
        self.approvals = approvals
        self.events = []
        self.verification = VerificationTracker()

    def log(self, kind, tool="", detail=""):
        self.events.append((kind, tool, detail))


@pytest.fixture()
def env(tmp_path):
    settings = type("S", (), {"backups_dir": tmp_path / "backups"})()
    (tmp_path / "backups").mkdir()
    workspace = tmp_path / "proj"
    workspace.mkdir()
    (workspace / "old.py").write_text("print('old')\n", encoding="utf-8")
    broker = ApprovalBroker()
    worker = FakeWorker(settings, broker)
    tools = build_file_tools(worker, workspace)
    return workspace, worker, broker, {fn.__name__: fn for fn in tools}


def approver(broker, approve_after_poll=True):
    """Background thread that answers the next approval request."""

    def run():
        for _ in range(100):
            pending = broker.pending()
            if pending:
                broker.resolve(pending[0]["id"], approve_after_poll)
                return
            threading.Event().wait(0.05)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_delete_requires_approval_then_removes(env):
    workspace, worker, broker, tools = env
    thread = approver(broker, True)
    result = asyncio.run(tools["delete_file"]("old.py"))
    thread.join(timeout=5)

    assert "Deleted old.py" in result
    # The deletion must reach the verification gate, otherwise a task that only
    # removes a file could never be judged.
    assert [c.path for c in worker.verification.changes] == ["old.py"]
    assert worker.verification.changes[0].kind.value == "deleted"
    assert not (workspace / "old.py").exists()
    # A backup must exist
    backups = list((workspace.parent / "backups").rglob("*old.py*"))
    assert backups, "no backup was created before deletion"


def test_delete_declined_keeps_the_file(env):
    workspace, worker, broker, tools = env
    thread = approver(broker, False)
    result = asyncio.run(tools["delete_file"]("old.py"))
    thread.join(timeout=5)

    assert "declined" in result.lower()
    assert (workspace / "old.py").exists()


def test_delete_outside_workspace_is_refused(env):
    workspace, worker, broker, tools = env
    result = asyncio.run(tools["delete_file"]("../../etc/passwd"))
    assert result.startswith("Refused")
    assert not broker.pending()


def test_delete_missing_file_is_refused(env):
    workspace, worker, broker, tools = env
    result = asyncio.run(tools["delete_file"]("nope.py"))
    assert "Refused" in result


def test_delete_directory_is_refused(env):
    workspace, worker, broker, tools = env
    (workspace / "pkg").mkdir()
    result = asyncio.run(tools["delete_file"]("pkg"))
    assert "Refused" in result


def test_create_folder(env):
    workspace, worker, broker, tools = env
    result = asyncio.run(tools["create_folder"]("src/utils"))
    assert (workspace / "src" / "utils").is_dir()
    assert "ready" in result.lower()


def test_create_folder_escaping_workspace_is_refused(env):
    workspace, worker, broker, tools = env
    result = asyncio.run(tools["create_folder"]("../outside"))
    assert result.startswith("Refused")


def test_broker_times_out_to_denied(monkeypatch):
    broker = ApprovalBroker()
    assert broker.request("run_command", "x", timeout=0.2) is False


def test_broker_auto_approve():
    broker = ApprovalBroker()
    broker.auto_approve = True
    assert broker.request("run_command", "x", timeout=1) is True


def test_broker_decline_all_releases_waiters():
    broker = ApprovalBroker()
    result = {}

    def waiter():
        result["approved"] = broker.request("run_command", "sleep", timeout=5)

    thread = threading.Thread(target=waiter)
    thread.start()
    for _ in range(50):
        if broker.pending():
            break
        threading.Event().wait(0.05)
    broker.decline_all()
    thread.join(timeout=3)
    assert result["approved"] is False
