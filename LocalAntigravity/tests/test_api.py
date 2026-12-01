"""Tests for the web API, including the verification endpoints.

The verifier endpoint is exercised for real: it shells out to pytest inside a
temporary project and records the actual exit code.
"""

import threading

import pytest

import web.app as webapp
from agent import AgentWorker
from config import Settings
from conversation import ConversationStore
from verification import ChangeKind

FAILING_TEST = """
from billing.tax import total


def test_total_includes_vat():
    assert total(100) == 115
"""

PASSING_TEST = """
from billing.tax import total


def test_total_includes_vat():
    assert round(total(100), 2) == 115
"""


class FakeModels:
    available = False

    def is_available(self):
        return self.available

    def active(self):
        return "qwen2.5-coder:3b"

    def list_models(self):
        return []

    def version(self):
        return "test"


@pytest.fixture()
def state(tmp_path, monkeypatch):
    workspace = tmp_path / "proj"
    workspace.mkdir()
    (workspace / "billing").mkdir()
    (workspace / "billing" / "tax.py").write_text(
        "def total(amount):\n    return amount * 1.2\n", encoding="utf-8"
    )
    (workspace / "test_tax.py").write_text(FAILING_TEST, encoding="utf-8")

    settings = Settings()
    settings.workspace_root = workspace
    settings.logs_dir = tmp_path / "logs"
    settings.backups_dir = settings.logs_dir / "backups"
    settings.conversations_dir = settings.logs_dir / "conversations"
    settings.ensure_dirs()

    monkeypatch.setattr(webapp, "settings", settings)

    holder = webapp.AgentState.__new__(webapp.AgentState)
    holder.worker = AgentWorker(settings, ConversationStore(settings.conversations_dir))
    holder.models = FakeModels()
    holder.events = []
    holder.lock = threading.Lock()
    holder.busy = False
    holder.workspace = workspace
    monkeypatch.setattr(webapp, "state", holder)
    return holder


@pytest.fixture()
def client(state):
    app = webapp.create_app()
    app.config.update(TESTING=True)
    return app.test_client()


def test_index_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Local Antigravity" in body


def test_file_endpoint_returns_content(client):
    payload = client.get("/api/file?path=billing/tax.py").get_json()
    assert payload["ok"] is True
    assert payload["language"] == "Python"
    assert payload["is_test"] is False
    assert "amount * 1.2" in payload["content"]


def test_file_endpoint_marks_test_files(client):
    payload = client.get("/api/file?path=test_tax.py").get_json()
    assert payload["is_test"] is True


def test_file_endpoint_rejects_paths_outside_the_workspace(client):
    response = client.get("/api/file?path=../secrets.txt")
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_file_endpoint_requires_a_path(client):
    assert client.get("/api/file").status_code == 400


def test_tree_is_nested(client):
    payload = client.get("/api/tree").get_json()
    names = {node["name"]: node for node in payload["tree"]}
    assert names["billing"]["type"] == "dir"
    assert names["billing"]["children"][0]["path"] == "billing/tax.py"
    assert names["test_tax.py"]["type"] == "file"
    # The flat list stays available for compatibility.
    assert any(item["path"] == "billing/tax.py" for item in payload["files"])


def test_diff_endpoint_returns_nothing_without_backup(client):
    payload = client.get("/api/diff?path=billing/tax.py").get_json()
    assert payload["ok"] is True
    assert payload["diff"] == ""


def test_diff_endpoint_compares_against_the_newest_backup(state, client):
    manager = state.workspace_manager()
    manager.write_file("billing/tax.py", "def total(amount):\n    return amount * 1.15\n")
    payload = client.get("/api/diff?path=billing/tax.py").get_json()
    assert "-    return amount * 1.2" in payload["diff"]
    assert "+    return amount * 1.15" in payload["diff"]


def test_verify_runs_the_real_command_and_records_a_failure(client, state):
    client.post("/api/verification")  # warm up: nothing has run yet
    payload = client.post("/api/verify").get_json()

    assert payload["ok"] is True
    assert "pytest" in payload["command"]
    assert payload["result"]["exit_code"] == 1
    checks = state.worker.verification.checks
    assert len(checks) == 1
    assert checks[0].ok is False
    assert checks[0].source == "gate"


def test_verify_records_a_pass_and_marks_the_task_verified(client, state):
    state.worker.verification.start_task(state.workspace)
    state.worker.verification.record_change("billing/tax.py", ChangeKind.EDITED)
    (state.workspace / "billing" / "tax.py").write_text(
        "def total(amount):\n    return amount * 1.15\n", encoding="utf-8"
    )
    # 100 * 1.15 is 114.99999999999999, so the test compares rounded values.
    (state.workspace / "test_tax.py").write_text(PASSING_TEST, encoding="utf-8")

    payload = client.post("/api/verify").get_json()
    assert payload["result"]["exit_code"] == 0
    assert payload["verification"]["status"] == "verified"
    assert payload["verification"]["claim_allowed"] is True
    assert payload["verification"]["evidence"] == "tests"


def test_verification_endpoint_reports_the_current_task(client, state):
    state.worker.verification.start_task(state.workspace)
    state.worker.verification.record_change("billing/tax.py", ChangeKind.EDITED)

    payload = client.get("/api/verification").get_json()
    assert payload["verification"]["status"] == "unverified"
    assert "pytest" in payload["check_command"]


def test_stop_with_nothing_running_is_a_no_op(client):
    payload = client.post("/api/stop").get_json()
    assert payload["ok"] is False


def test_events_include_the_verification_summary(client, state):
    state.worker.verification.start_task(state.workspace)
    state.worker.verification.record_change("billing/tax.py", ChangeKind.EDITED)
    payload = client.get("/api/events?cursor=0").get_json()
    assert payload["verification"]["status"] == "unverified"


def test_state_endpoint_does_not_crash_without_ollama(client):
    payload = client.get("/api/state").get_json()
    assert payload["ollama"]["available"] is False
    assert payload["workspace"]
    assert payload["verification"]["status"] == "no_changes"
