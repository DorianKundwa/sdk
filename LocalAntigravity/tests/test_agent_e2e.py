"""End-to-end tests that drive the real Antigravity SDK against Ollama.

These are slow (a local 3B model generates ~8 tokens/second) and need a
running Ollama, so they only run when explicitly enabled:

    set ANTIGRAVITY_E2E=1
    .venv\\Scripts\\python -m pytest tests/test_agent_e2e.py -v

Set ANTIGRAVITY_E2E_MODEL to test a different model.
"""

import os
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("ANTIGRAVITY_E2E") != "1",
    reason="set ANTIGRAVITY_E2E=1 to run the slow real-model tests",
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import safety  # noqa: E402
from agent import AgentSettings, AgentWorker  # noqa: E402
from config import Settings  # noqa: E402
from model_manager import ModelManager  # noqa: E402

MODEL = os.environ.get("ANTIGRAVITY_E2E_MODEL", "qwen2.5-coder:3b")


def run_turn(worker: AgentWorker, message: str, agent_settings, timeout: float = 900) -> dict:
    events = worker.chat_stream(message, agent_settings)
    tokens: list[str] = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            event = events.get(timeout=30)
        except Exception:
            continue
        if event["type"] == "token":
            tokens.append(event["text"])
        elif event["type"] == "done":
            return {"text": event["text"], "tokens": tokens}
        elif event["type"] == "error":
            return {"text": "", "error": event["error"]}
    return {"text": "".join(tokens), "error": "timeout"}


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    settings = Settings()
    settings.logs_dir = tmp_path_factory.mktemp("logs")
    settings.backups_dir = settings.logs_dir / "backups"
    settings.conversations_dir = settings.logs_dir / "conversations"
    settings.active_model_file = settings.logs_dir / "active_model.txt"
    settings.set_active_model(MODEL)
    settings.permission_level = "trusted"
    settings.ensure_dirs()

    if not ModelManager(settings).is_available():
        pytest.skip("Ollama is not running")
    if MODEL not in ModelManager(settings).model_names():
        pytest.skip(f"{MODEL} is not installed")

    worker = AgentWorker(settings)
    worker.approvals.auto_approve = True
    yield worker
    worker.shutdown()


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("project")
    (root / "math_utils.py").write_text(
        "def add(a, b):\n    return a - b  # BUG: should add\n", encoding="utf-8"
    )
    (root / "test_math_utils.py").write_text(
        "from math_utils import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return root


def test_agent_reads_and_fixes_a_real_bug(worker, project):
    agent_settings = AgentSettings(
        model=MODEL,
        workspace=project,
        permission=safety.PermissionLevel.TRUSTED,
    )
    result = run_turn(
        worker,
        "The project has a failing test. Read math_utils.py and test_math_utils.py, "
        "fix the bug in add(), then run the test suite and tell me the result.",
        agent_settings,
    )
    assert "error" not in result, result.get("error")

    fixed = (project / "math_utils.py").read_text(encoding="utf-8")
    tool_names = [a.tool for a in worker.activity]

    assert "a + b" in fixed.replace(" ", "").replace("a+b", "a + b") or "+ b" in fixed, (
        "the model did not fix the file; contents were:\n" + fixed
    )
    assert any(name in ("view_file", "edit_file", "create_file") for name in tool_names)
    print("\n--- agent reply ---\n" + result["text"][:1500])
