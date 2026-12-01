"""Tests that the agent actually feeds real tool activity into the gate.

These drive the real pre/post tool hooks with SDK types, which is the part that
can silently break: ``ToolResult`` carries no arguments, so the two hooks are
paired through the tool-call id and a filesystem snapshot.
"""

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.antigravity import types

from agent import AgentWorker
from verification import TaskStatus, VerificationTracker

PYTEST_PASS = ".\r\n1 passed in 0.02s\r\n"
PYTEST_FAIL = "F  [100%]\r\n1 failed in 4.27s\r\n"


def stub_worker(workspace: Path) -> AgentWorker:
    """An AgentWorker with no SDK, no model and no log file."""
    worker = AgentWorker.__new__(AgentWorker)
    worker.current_workspace = str(workspace)
    worker.verification = VerificationTracker(workspace)
    worker.verification.start_task(workspace)
    worker._call_counts = {}
    worker._call_lock = threading.Lock()
    worker._pending_calls = {}
    worker.activity = []
    worker.logs = []
    worker.log = lambda kind, tool="", detail="": worker.logs.append((kind, tool, detail))
    return worker


def run_pair(worker, name, args, result="", error=None):
    """Run the pre-tool hook, then the post-tool hook, for one call."""
    pre, post = worker._make_hooks()
    call = types.ToolCall(name=name, args=args, id="call-1", step_id="step-1")
    asyncio.run(pre.run(None, call))
    outcome = types.ToolResult(
        name=name, id="call-1", step_id="step-1", result=result, error=error
    )
    asyncio.run(post.run(None, outcome))


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / "billing").mkdir()
    (tmp_path / "billing" / "tax.py").write_text("def total(a):\n    return a * 1.2\n")
    return tmp_path


def test_editing_a_file_is_recorded_as_a_change(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    call = types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")
    asyncio.run(pre.run(None, call))

    target.write_text("def total(a):\n    return a * 1.15\n")  # the edit lands
    asyncio.run(
        post.run(
            None,
            types.ToolResult(name="edit_file", id="c1", step_id="s", result="Tool execution"),
        )
    )

    assert [c.path for c in worker.verification.changes] == ["billing/tax.py"]
    assert worker.verification.changes[0].kind.value == "edited"


def test_an_edit_that_changed_nothing_is_not_recorded(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"
    # No write happens between the hooks.
    run_pair(worker, "edit_file", {"TargetFile": str(target)}, result="Tool execution")

    assert worker.verification.changes == []


def test_creating_a_file_is_recorded_as_created(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "vat.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="create_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    target.write_text("RATE = 0.15\n")
    asyncio.run(post.run(None, types.ToolResult(name="create_file", id="c1", step_id="s", result="Tool execution")))

    assert worker.verification.changes[0].kind.value == "created"


def test_a_failed_edit_records_nothing(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    asyncio.run(
        post.run(
            None,
            types.ToolResult(
                name="edit_file", id="c1", step_id="s", result="", error="text not found"
            ),
        )
    )
    assert worker.verification.changes == []


def test_passing_test_run_verifies_the_edit(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    target.write_text("def total(a):\n    return a * 1.15\n")
    asyncio.run(post.run(None, types.ToolResult(name="edit_file", id="c1", step_id="s", result="ok")))

    asyncio.run(
        pre.run(
            None,
            types.ToolCall(
                name="run_command",
                args={"CommandLine": "python -m pytest -q", "Cwd": str(workspace)},
                id="c2",
                step_id="s2",
            ),
        )
    )
    asyncio.run(
        post.run(
            None,
            types.ToolResult(name="run_command", id="c2", step_id="s2", result=PYTEST_PASS),
        )
    )

    assert worker.verification.evaluate().status is TaskStatus.VERIFIED
    assert worker._finish_event("done")["text"] == "done"


def test_failing_test_run_is_reported_in_the_closing_event(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    target.write_text("def total(a):\n    return a * 1.2\n")
    asyncio.run(post.run(None, types.ToolResult(name="edit_file", id="c1", step_id="s", result="ok")))

    asyncio.run(
        pre.run(
            None,
            types.ToolCall(name="run_command", args={"CommandLine": "pytest -q"}, id="c2", step_id="s2"),
        )
    )
    asyncio.run(
        post.run(None, types.ToolResult(name="run_command", id="c2", step_id="s2", result=PYTEST_FAIL))
    )

    event = worker._finish_event("all fixed")
    assert event["verification"]["status"] == "failed"
    assert "FAILED" in event["text"]
    assert "all fixed" in event["text"]


def test_unverified_edit_gets_a_note_on_the_message(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    target.write_text("def total(a):\n    return a * 1.15\n")
    asyncio.run(post.run(None, types.ToolResult(name="edit_file", id="c1", step_id="s", result="ok")))

    event = worker._finish_event("I fixed the VAT rate.")
    assert event["verification"]["status"] == "unverified"
    assert "Verification gate: UNVERIFIED" in event["text"]
    assert "billing/tax.py" in event["text"]


def test_read_only_tools_never_touch_the_gate(workspace):
    worker = stub_worker(workspace)
    run_pair(worker, "view_file", {"AbsolutePath": str(workspace / "billing" / "tax.py")}, result="contents")
    run_pair(worker, "list_directory", {"DirectoryPath": str(workspace)}, result="billing/")

    assert worker.verification.changes == []
    assert worker.verification.checks == []
    assert worker.verification.evaluate().status is TaskStatus.NO_CHANGES


def test_command_that_did_not_run_leaves_task_unverified(workspace):
    worker = stub_worker(workspace)
    target = workspace / "billing" / "tax.py"

    pre, post = worker._make_hooks()
    asyncio.run(pre.run(None, types.ToolCall(name="edit_file", args={"TargetFile": str(target)}, id="c1", step_id="s")))
    target.write_text("x = 1\n")
    asyncio.run(post.run(None, types.ToolResult(name="edit_file", id="c1", step_id="s", result="ok")))

    asyncio.run(
        pre.run(None, types.ToolCall(name="run_command", args={"CommandLine": "pytest"}, id="c2", step_id="s2"))
    )
    asyncio.run(
        post.run(
            None,
            types.ToolResult(name="run_command", id="c2", step_id="s2", result="", error="denied by user"),
        )
    )

    evaluation = worker.verification.evaluate()
    # A command that never ran is not a failing test, so the task is unverified.
    assert evaluation.status is TaskStatus.UNVERIFIED


def test_pending_calls_do_not_grow_without_bound(workspace):
    worker = stub_worker(workspace)
    pre, _post = worker._make_hooks()
    for index in range(120):
        asyncio.run(
            pre.run(
                None,
                types.ToolCall(
                    name="run_command",
                    args={"CommandLine": f"echo {index}"},
                    id=f"c{index}",
                    step_id="s",
                ),
            )
        )
    assert len(worker._pending_calls) <= 64
