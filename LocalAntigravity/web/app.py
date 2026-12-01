"""Flask web interface for the local coding agent.

Kept intentionally small: one page, JSON endpoints, polling for streamed
tokens. No build step, no frontend framework.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

from flask import Flask, jsonify, render_template, request

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import safety  # noqa: E402
from agent import AgentSettings, AgentWorker  # noqa: E402
from config import settings  # noqa: E402
from conversation import ConversationStore  # noqa: E402
from model_manager import ModelManager, OllamaError  # noqa: E402
from terminal_manager import TerminalManager  # noqa: E402
from verification import (  # noqa: E402
    classify_check,
    detect_check_command,
    is_test_path,
    parse_outcome,
)
from workspace_manager import LANGUAGE_BY_EXT, WorkspaceManager  # noqa: E402


class AgentState:
    """Process-wide agent plus the event buffer the browser polls."""

    def __init__(self):
        self.worker = AgentWorker(settings, ConversationStore(settings.conversations_dir))
        self.models = ModelManager(settings)
        self.events: list[dict] = []
        self.lock = threading.Lock()
        self.busy = False
        self.workspace = settings.workspace_root

    def workspace_manager(self) -> WorkspaceManager:
        return WorkspaceManager(self.workspace, settings.backups_dir)

    def push(self, event: dict) -> None:
        with self.lock:
            self.events.append(event)
            del self.events[:-2000]

    def since(self, cursor: int) -> tuple[list[dict], int]:
        with self.lock:
            return self.events[cursor:], len(self.events)


state: AgentState | None = None
state_guard = threading.Lock()


def get_state() -> AgentState:
    global state
    with state_guard:
        if state is None:
            state = AgentState()
        return state


def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["JSON_SORT_KEYS"] = False

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/state")
    def api_state():
        agent_state = get_state()
        available = agent_state.models.is_available()
        active = agent_state.models.active()
        return jsonify(
            {
                "ollama": {
                    "available": available,
                    "host": settings.ollama_host,
                    "version": agent_state.models.version(),
                },
                "model": active,
                "models": [m.as_dict() for m in agent_state.models.list_models()]
                if available
                else [],
                "permission": safety.PermissionLevel.parse(settings.permission_level).value,
                "workspace": str(agent_state.workspace),
                "busy": agent_state.busy,
                "conversation": agent_state.worker.current.as_dict()
                if agent_state.worker.current
                else None,
                "approvals": agent_state.worker.approvals.pending(),
                "last_error": agent_state.worker.last_error,
                "verification": agent_state.worker.verification.summary(),
                "check_command": detect_check_command(agent_state.workspace)[0],
            }
        )

    @app.post("/api/model")
    def api_set_model():
        agent_state = get_state()
        name = (request.json or {}).get("name", "")
        try:
            agent_state.models.set_active(name)
        except OllamaError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "model": name})

    @app.post("/api/permission")
    def api_set_permission():
        level = (request.json or {}).get("level", "standard")
        parsed = safety.PermissionLevel.parse(level)
        settings.permission_level = parsed.value
        return jsonify({"ok": True, "permission": parsed.value})

    @app.post("/api/project")
    def api_set_project():
        agent_state = get_state()
        raw = (request.json or {}).get("path", "").strip()
        if not raw:
            return jsonify({"ok": False, "error": "path required"}), 400
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            options = [settings.workspace_root / candidate, BASE / candidate]
            candidate = next((p for p in options if p.is_dir()), options[0])
        if not candidate.is_dir():
            return jsonify({"ok": False, "error": f"{candidate} is not a directory"}), 400
        reason = safety.protected_reason(candidate)
        if reason:
            return jsonify({"ok": False, "error": reason}), 400
        agent_state.workspace = candidate.resolve()
        settings.workspace_root = agent_state.workspace
        return jsonify({"ok": True, "workspace": str(agent_state.workspace)})

    @app.get("/api/tree")
    def api_tree():
        agent_state = get_state()
        manager = agent_state.workspace_manager()
        return jsonify(
            {
                "workspace": str(agent_state.workspace),
                "files": manager.tree(),
                "tree": manager.nested_tree(),
                "summary": manager.summary(),
            }
        )

    @app.get("/api/file")
    def api_file():
        agent_state = get_state()
        relative = request.args.get("path", "").strip()
        if not relative:
            return jsonify({"ok": False, "error": "path required"}), 400
        manager = agent_state.workspace_manager()
        try:
            content = manager.read_file(relative)
            path = manager.resolve(relative, must_exist=True)
        except (safety.PathAccessError, FileNotFoundError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        suffix = path.suffix.lower()
        return jsonify(
            {
                "ok": True,
                "path": manager.relative(path),
                "name": path.name,
                "content": content,
                "language": LANGUAGE_BY_EXT.get(suffix, ""),
                "is_test": is_test_path(path),
                "lines": content.count("\n") + 1,
                "truncated": "[truncated" in content,
            }
        )

    @app.get("/api/diff")
    def api_diff():
        agent_state = get_state()
        relative = request.args.get("path", "").strip()
        if not relative:
            return jsonify({"ok": False, "error": "path required"}), 400
        manager = agent_state.workspace_manager()
        try:
            diff = manager.diff_against_backup(relative)
        except (safety.PathAccessError, FileNotFoundError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "path": relative, "diff": diff})

    @app.get("/api/search")
    def api_search():
        needle = request.args.get("q", "").strip()
        if len(needle) < 2:
            return jsonify({"ok": False, "error": "type at least two characters"}), 400
        manager = get_state().workspace_manager()
        hits = manager.search(needle, max_results=80)
        return jsonify({"ok": True, "query": needle, "hits": hits})

    @app.get("/api/verification")
    def api_verification():
        agent_state = get_state()
        return jsonify(
            {
                "ok": True,
                "verification": agent_state.worker.verification.summary(),
                "check_command": detect_check_command(agent_state.workspace)[0],
            }
        )

    @app.post("/api/verify")
    def api_verify():
        """Run the project's own check and record the real exit code.

        The agent's own commands can only be judged from their output, because
        ``run_command`` reports text and no exit code. This endpoint is the
        ground truth: it runs the same command itself.
        """
        agent_state = get_state()
        command, reason = detect_check_command(agent_state.workspace)
        if not command:
            return jsonify({"ok": False, "error": reason}), 400

        terminal = TerminalManager(
            agent_state.workspace,
            timeout=settings.command_timeout,
            allow_install=False,
        )
        result = terminal.run(command)
        output = (result.stdout or "") + (result.stderr or "")
        spec = classify_check(command)
        outcome = parse_outcome(spec, output)

        if result.blocked_reason:
            ok = None
        elif result.exit_code == 5 and spec.runner == "pytest":
            ok = None  # exit code 5 means "no tests collected", not a failure
        elif result.exit_code is None:
            ok = False
        else:
            ok = result.exit_code == 0

        last_line = next((line for line in reversed(output.strip().splitlines()) if line.strip()), "")
        agent_state.worker.verification.record_check(
            command,
            ok=ok,
            source="gate",
            output=output,
            spec=spec,
            summary=last_line[:200],
            ran_tests=outcome.ran_tests,
        )
        agent_state.worker.log("info", "gate_check", f"{command} -> exit {result.exit_code}")
        agent_state.push(
            {
                "type": "check",
                "command": command,
                "exit_code": result.exit_code,
                "ok": ok,
                "output": output[-4000:],
            }
        )
        return jsonify(
            {
                "ok": True,
                "command": command,
                "reason": reason,
                "result": result.as_dict(),
                "verification": agent_state.worker.verification.summary(),
            }
        )

    @app.post("/api/stop")
    def api_stop():
        agent_state = get_state()
        stopped = agent_state.worker.cancel()
        return jsonify({"ok": stopped, "busy": agent_state.busy})

    @app.get("/api/models")
    def api_models():
        agent_state = get_state()
        try:
            return jsonify(
                {
                    "ok": True,
                    "models": [m.as_dict() for m in agent_state.models.list_models()],
                    "active": agent_state.models.active(),
                    "recommendation": agent_state.models.recommend(),
                }
            )
        except OllamaError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 503

    @app.post("/api/chat")
    def api_chat():
        agent_state = get_state()
        message = (request.json or {}).get("message", "").strip()
        if not message:
            return jsonify({"ok": False, "error": "message required"}), 400
        if agent_state.busy:
            return jsonify({"ok": False, "error": "agent is already working"}), 409
        if not agent_state.models.is_available():
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Ollama is not running. Start it with 'ollama serve'.",
                    }
                ),
                503,
            )

        convo = agent_state.worker.current or agent_state.worker.new_conversation(
            agent_state.models.active()
        )
        convo.model = agent_state.models.active()
        convo.add("user", message)
        agent_state.worker.conversations.save(convo)

        agent_settings = AgentSettings.from_config(settings, agent_state.workspace)
        agent_settings.model = agent_state.models.active()

        events = agent_state.worker.chat_stream(message, agent_settings)
        agent_state.busy = True

        def drain() -> None:
            collected = []
            try:
                while True:
                    try:
                        event = events.get(timeout=1800)
                    except Exception:
                        agent_state.push({"type": "error", "error": "agent timed out"})
                        break
                    kind = event.get("type")
                    if kind == "token":
                        collected.append(event.get("text", ""))
                        agent_state.push(event)
                    elif kind == "done":
                        agent_state.push(event)
                        convo.add("assistant", event.get("text", ""))
                        agent_state.worker.conversations.save(convo)
                        break
                    elif kind == "error":
                        agent_state.push(event)
                        break
            finally:
                agent_state.busy = False

        threading.Thread(target=drain, name="chat-drain", daemon=True).start()
        return jsonify({"ok": True})

    @app.get("/api/events")
    def api_events():
        agent_state = get_state()
        cursor = int(request.args.get("cursor", "0"))
        events, latest = agent_state.since(cursor)
        return jsonify(
            {
                "events": events,
                "cursor": latest,
                "busy": agent_state.busy,
                "approvals": agent_state.worker.approvals.pending(),
                "verification": agent_state.worker.verification.summary(),
            }
        )

    @app.get("/api/activity")
    def api_activity():
        agent_state = get_state()
        return jsonify({"activity": [a.as_dict() for a in agent_state.worker.activity[-120:]]})

    @app.post("/api/approve")
    def api_approve():
        agent_state = get_state()
        payload = request.json or {}
        request_id = payload.get("id", "")
        approved = bool(payload.get("approved"))
        ok = agent_state.worker.approvals.resolve(request_id, approved)
        return jsonify({"ok": ok})

    @app.post("/api/conversation/new")
    def api_new_conversation():
        agent_state = get_state()
        convo = agent_state.worker.new_conversation(agent_state.models.active())
        return jsonify({"ok": True, "conversation": convo.as_dict()})

    @app.get("/api/conversations")
    def api_conversations():
        agent_state = get_state()
        return jsonify({"conversations": ConversationStore(settings.conversations_dir).list()})

    @app.get("/api/conversation/<conversation_id>")
    def api_conversation(conversation_id: str):
        agent_state = get_state()
        convo = agent_state.worker.load_conversation(conversation_id)
        if not convo:
            return jsonify({"ok": False, "error": "not found"}), 404
        return jsonify({"ok": True, "conversation": convo.as_dict()})

    @app.post("/api/benchmark")
    def api_benchmark():
        agent_state = get_state()
        name = (request.json or {}).get("name", agent_state.models.active())
        try:
            result = agent_state.models.benchmark(name)
        except OllamaError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 503
        return jsonify({"ok": True, "result": result})

    @app.get("/api/health")
    def api_health():
        agent_state = get_state()
        return jsonify(
            {
                "ok": True,
                "ollama": agent_state.models.is_available(),
                "model": agent_state.models.active(),
                "permission": settings.permission_level,
                "workspace": str(agent_state.workspace),
            }
        )

    return app


if __name__ == "__main__":
    create_app().run(
        host=settings.web_host, port=settings.web_port, debug=False, threaded=True
    )
