"""The coding agent: Antigravity SDK + local Ollama model + safety policies.

The SDK supplies the agent loop, builtin file/terminal tools and context
management. This module adds:

  * our permission levels translated into SDK policies,
  * a path guard hook (defence in depth on top of ``workspaces``),
  * per-command approval,
  * an activity log the UI can display,
  * a background event loop so a Flask request never blocks the agent.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import safety
from config import Settings
from conversation import Conversation, ConversationStore
from verification import ChangeKind, VerificationTracker, is_test_path

#: How many times the same tool call may repeat in one turn before it is blocked.
MAX_IDENTICAL_CALLS = 3

#: Tools whose success means a file on disk changed.
WRITE_TOOLS = {"edit_file", "create_file", "delete_file"}

#: Argument names the SDK uses for a target file, most specific first.
_PATH_ARG_KEYS = ("TargetFile", "AbsolutePath", "Path", "path", "file", "FilePath")

#: Tools the agent needs to inspect a project, not just edit it.
#: NOTE: ``.lightweight()`` would otherwise install ``BuiltinTools.minimal()``
#: (run_command, view_file, create_file, edit_file) and silently drop directory
#: listing and search, which forces the model to guess paths.
def enabled_tools_for(level: safety.PermissionLevel) -> list:
    """The builtin tools exposed to the model at a given permission level."""
    from google.antigravity import types

    tools = [
        types.BuiltinTools.VIEW_FILE,
        types.BuiltinTools.LIST_DIR,
        types.BuiltinTools.SEARCH_DIR,
        types.BuiltinTools.FIND_FILE,
    ]
    if level.allows_writes:
        tools += [types.BuiltinTools.CREATE_FILE, types.BuiltinTools.EDIT_FILE]
    if level.allows_commands:
        tools.append(types.BuiltinTools.RUN_COMMAND)
    tools += [types.BuiltinTools.ASK_QUESTION, types.BuiltinTools.FINISH]
    return tools


@dataclass
class Activity:
    timestamp: float
    kind: str  # "tool" | "result" | "info" | "error" | "thinking"
    tool: str = ""
    detail: str = ""
    #: Monotonic counter so the UI can pick up only new entries.
    seq: int = 0

    def as_dict(self) -> dict:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "time": time.strftime("%H:%M:%S", time.localtime(self.timestamp)),
            "kind": self.kind,
            "tool": self.tool,
            "detail": self.detail[:1500],
        }


SYSTEM_PROMPT = """You are a local coding assistant running fully offline on the user's laptop.
You work inside a single project workspace and you are driven by a small local model.

Rules:
1. Inspect before you change: list the directory or read the relevant file first.
2. Make the smallest change that fully solves the task. Prefer editing existing files.
3. Never invent file contents you have not read.
4. After changing code, run the project's tests or a quick syntax check when a terminal is available.
5. If a tool is denied, do not retry it; explain what you need instead.
6. When you finish, state exactly which files changed and what you verified.
7. Keep replies short. The user is waiting on a CPU-only machine.
8. NEVER edit a test file to make a failing test pass. Fix the code the test exercises.
   Read the test first: whatever it imports is the file to open and change.
   Changing an assertion so a wrong implementation passes is not a fix, and it is
   blocked unless the user approves it. Files marked (TEST) below are test files.
9. If a test still fails after one attempt, re-read the file before editing again.
   Never repeat an identical edit; if it was blocked or failed, change your approach.
10. Do not claim a task is complete unless you ran a test or check and saw it pass.
    Report the exact command you ran and its result.
"""


@dataclass
class AgentSettings:
    model: str
    workspace: Path
    permission: safety.PermissionLevel
    num_ctx: int = 16384
    max_tokens: int = 2048
    temperature: float = 0.15

    @classmethod
    def from_config(cls, settings: Settings, workspace: Path | None = None) -> "AgentSettings":
        return cls(
            model=settings.active_model(),
            workspace=(workspace or settings.workspace_root).resolve(),
            permission=safety.PermissionLevel.parse(settings.permission_level),
            num_ctx=settings.num_ctx,
            max_tokens=settings.max_tokens,
            temperature=settings.temperature,
        )


def build_file_tools(worker: "AgentWorker", workspace: Path) -> list:
    """Extra file tools the SDK does not ship: delete (confirmed) and mkdir.

    Defined at module level so they can be tested without a running model.
    """
    from workspace_manager import WorkspaceManager

    manager = WorkspaceManager(workspace, worker.settings.backups_dir)

    async def delete_file(path: str) -> str:
        """Delete a file inside the project. The user must confirm first.

        Args:
          path: Path relative to the project root, e.g. 'old_module.py'.
        """
        try:
            target = manager.resolve(path, must_exist=True)
        except (safety.PathAccessError, FileNotFoundError) as exc:
            return f"Refused: {exc}"
        if target.is_dir():
            return "Refused: that is a directory. Delete files individually."
        relative = manager.relative(target)
        approved = await asyncio.to_thread(
            worker.approvals.request,
            "delete_file",
            f"Delete {relative}\n(a backup is kept in logs/backups)",
            300.0,
        )
        if not approved:
            worker.log("info", "delete_denied", relative)
            return "The user declined this deletion. Do not retry it."
        result = manager.delete_file(relative)
        worker.log("info", "deleted", f"{relative} (backup: {result['backup']})")
        worker.verification.record_change(relative, ChangeKind.DELETED)
        return f"Deleted {relative}. A backup was kept at {result['backup']}."

    async def create_folder(path: str) -> str:
        """Create a folder inside the project.

        Args:
          path: Folder path relative to the project root, e.g. 'src/utils'.
        """
        try:
            result = manager.make_dir(path)
        except (safety.PathAccessError, OSError) as exc:
            return f"Refused: {exc}"
        worker.log("info", "folder_created", result["path"])
        return f"Folder ready: {result['path']}"

    return [delete_file, create_folder]


class ApprovalBroker:
    """Thread-safe queue of pending approvals for terminal commands."""

    def __init__(self):
        self._pending: dict[str, dict] = {}
        self._events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._counter = 0
        self.auto_approve = False
        # Per-instance (previously a class attribute shared by every broker).
        self._decisions: dict[str, bool] = {}

    def request(self, tool: str, detail: str, timeout: float = 300.0) -> bool:
        if self.auto_approve:
            return True
        with self._lock:
            self._counter += 1
            request_id = f"req-{self._counter}-{int(time.time())}"
            event = threading.Event()
            self._events[request_id] = event
            self._pending[request_id] = {
                "id": request_id,
                "tool": tool,
                "detail": detail[:2000],
                "created_at": time.time(),
            }
        decided = event.wait(timeout)
        with self._lock:
            verdict = self._decisions.pop(request_id, False) if decided else False
            self._pending.pop(request_id, None)
            self._events.pop(request_id, None)
        return bool(decided and verdict)

    def resolve(self, request_id: str, approved: bool) -> bool:
        with self._lock:
            event = self._events.get(request_id)
            if not event:
                return False
            self._decisions[request_id] = approved
            event.set()
            return True

    def pending(self) -> list[dict]:
        with self._lock:
            return list(self._pending.values())

    def decline_all(self) -> None:
        with self._lock:
            for request_id, event in list(self._events.items()):
                self._decisions[request_id] = False
                event.set()


class AgentWorker:
    """Owns one Antigravity agent on a private asyncio loop."""

    def __init__(self, settings: Settings, stores: ConversationStore | None = None):
        self.settings = settings
        self.conversations = stores or ConversationStore(settings.conversations_dir)
        self.approvals = ApprovalBroker()
        self.activity: list[Activity] = []
        self.current: Conversation | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._agent = None
        self._signature: tuple | None = None
        self._lock = threading.RLock()
        self.last_error: str | None = None
        self.current_workspace: str | None = None
        self._activity_hook = None
        # Identical tool calls repeated within one turn (loop detection).
        self._call_counts: dict[str, int] = {}
        self._call_lock = threading.Lock()
        self._activity_seq = 0
        # Deterministic verification gate for the current task.
        self.verification = VerificationTracker()
        # Pre-tool facts, keyed by tool-call id, consumed by the post-tool hook.
        # ToolResult carries no args, so this is the only way to pair the two.
        self._pending_calls: dict[str, dict] = {}
        self._current_task = None
        self.cancelled = False
        #: Permission level of the running turn, used by the test-edit guard.
        self.current_permission = safety.PermissionLevel.STANDARD

    # -- infrastructure ------------------------------------------------------
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop and self._loop.is_running():
                return self._loop
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run_loop, name="agent-loop", daemon=True
            )
            self._thread.start()
            return self._loop

    def _run_loop(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro):
        loop = self._ensure_loop()
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def log(self, kind: str, tool: str = "", detail: str = "") -> None:
        self._activity_seq += 1
        entry = Activity(
            timestamp=time.time(), kind=kind, tool=tool, detail=detail, seq=self._activity_seq
        )
        self.activity.append(entry)
        del self.activity[:-200]
        try:
            with (self.settings.logs_dir / "activity.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry.as_dict()) + "\n")
        except OSError:
            pass

    # -- policies ------------------------------------------------------------
    def build_policies(self, agent_settings: AgentSettings) -> list:
        from google.antigravity.hooks import policy
        from google.antigravity import types

        level = agent_settings.permission
        file_tools = [
            types.BuiltinTools.VIEW_FILE.value,
            types.BuiltinTools.LIST_DIR.value,
            types.BuiltinTools.SEARCH_DIR.value,
            types.BuiltinTools.FIND_FILE.value,
        ]
        write_tools = [
            types.BuiltinTools.CREATE_FILE.value,
            types.BuiltinTools.EDIT_FILE.value,
        ]

        if level is safety.PermissionLevel.READ_ONLY:
            allowed = file_tools + [
                types.BuiltinTools.ASK_QUESTION.value,
                types.BuiltinTools.FINISH.value,
            ]
            return [policy.deny_all()] + [policy.allow(tool, name="read_only") for tool in allowed]

        # STANDARD and TRUSTED both expose the terminal; they differ only in
        # whether a risky command is auto-approved.
        auto_approve_risky = level.auto_approves_commands

        async def approve_command(tool_call, reason: str = "") -> bool:
            detail = self._describe_tool_call(tool_call)
            command = self._command_from(tool_call)
            verdict = safety.classify_command(
                command, allow_install=self.settings.allow_network_install
            )

            if verdict.risk is safety.CommandRisk.BLOCKED:
                self.log("error", "command_blocked", f"{command}\n({verdict.reason})")
                return False

            if verdict.risk is safety.CommandRisk.SAFE:
                self.log("info", "command_auto_approved", command)
                return True

            if auto_approve_risky:
                self.log("info", "command_trusted", f"{command}\n({verdict.reason})")
                return True

            self.log("info", "approval_requested", f"{command}\n({verdict.reason})")
            approved = await asyncio.to_thread(
                self.approvals.request, "run_command", f"{command}\n({verdict.reason})", 300.0
            )
            self.log("info", "approval_" + ("granted" if approved else "denied"), command)
            return approved

        rules = [
            policy.ask_user(
                types.BuiltinTools.RUN_COMMAND.value,
                handler=approve_command,
                name="confirm_commands",
                reason="Terminal commands are classified; risky ones require approval.",
            )
        ]
        if level is safety.PermissionLevel.STANDARD:
            # Explicit allows: only the coding toolset, no image/web/subagents.
            rules += [
                policy.allow(tool, name="standard")
                for tool in file_tools + write_tools + ["delete_file", "create_folder"]
            ]
            # run_command is already covered by the ask_user rule above; adding
            # an explicit allow() for the same tool would shadow it.
            rules += [
                policy.allow(types.BuiltinTools.ASK_QUESTION.value, name="standard"),
                policy.allow(types.BuiltinTools.FINISH.value, name="standard"),
            ]
        else:
            rules += [
                policy.allow("*", name="trusted"),
                policy.allow("delete_file", name="delete_needs_confirmation"),
            ]
        return rules

    @staticmethod
    def _command_from(tool_call: Any) -> str:
        args = getattr(tool_call, "args", None) or {}
        if isinstance(args, dict):
            for key in ("command", "cmd", "CommandLine", "command_line"):
                if key in args and isinstance(args[key], str):
                    return args[key]
        return str(args)[:500]

    def _describe_tool_call(self, tool_call: Any) -> str:
        try:
            args = getattr(tool_call, "arguments", None) or getattr(tool_call, "args", None)
            if args is None and hasattr(tool_call, "as_dict"):
                args = tool_call.as_dict()
            name = getattr(tool_call, "name", "tool")
            return f"{name} {json.dumps(args, default=str) if isinstance(args, dict) else args}"
        except Exception:  # noqa: BLE001 - display only
            return str(tool_call)[:800]

    def _write_target(self, name: str, args: dict) -> str | None:
        """The file a write tool is about to touch, as an absolute path."""
        if name not in WRITE_TOOLS or not isinstance(args, dict):
            return None
        candidate = None
        for key in _PATH_ARG_KEYS:
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                candidate = value.strip()
                break
        if candidate is None:
            for value in args.values():
                if isinstance(value, str) and ("\\" in value or "/" in value):
                    candidate = value.strip()
                    break
        if not candidate:
            return None
        path = Path(candidate)
        if not path.is_absolute() and self.current_workspace:
            path = Path(self.current_workspace) / path
        return str(path)

    def _record_tool_outcome(self, pending: dict, error: Any, result: str) -> None:
        """Feed a finished tool call into the verification gate.

        Only successful calls count as changes, and a write is only recorded
        when the file on disk actually differs from the pre-call snapshot.
        """
        name = pending.get("name", "")
        failed = bool(error)

        if name in WRITE_TOOLS and not failed:
            raw = pending.get("path")
            if raw:
                path = Path(raw)
                existed = bool(pending.get("existed"))
                before = pending.get("stat")
                if name == "delete_file":
                    if not path.exists():
                        self.verification.record_change(path, ChangeKind.DELETED)
                elif path.exists():
                    try:
                        stat = path.stat()
                        after = (stat.st_mtime_ns, stat.st_size)
                    except OSError:
                        after = None
                    if not existed:
                        self.verification.record_change(path, ChangeKind.CREATED)
                    elif after is not None and after != before:
                        self.verification.record_change(path, ChangeKind.EDITED)
            return

        if name == "run_command":
            command = pending.get("command", "")
            if not command:
                return
            if failed:
                # A command that never ran is not evidence of a failure: record
                # it as unknown so the task stays unverified rather than failed.
                self.verification.record_check(
                    command,
                    ok=None,
                    source="agent",
                    summary=f"command did not run: {str(error)[:120]}",
                    output=str(error),
                )
            else:
                self.verification.record_command(command, result)

    @staticmethod
    def _system_prompt(workspace: Path) -> str:
        """Base prompt plus the workspace map the small model needs."""
        try:
            files = sorted(
                p.relative_to(workspace).as_posix()
                for p in workspace.rglob("*")
                if p.is_file()
                and not any(
                    part in {'.git', 'node_modules', '__pycache__', '.venv', 'dist', 'build'}
                    for part in p.relative_to(workspace).parts
                )
            )[:60]
        except OSError:
            files = []
        def _mark(name: str) -> str:
            return f"  - {name}  (TEST)" if is_test_path(name) else f"  - {name}"

        listing = "\n".join(_mark(name) for name in files) or "  (empty workspace)"
        return (
            f"{SYSTEM_PROMPT}\n"
            f"WORKSPACE ROOT: {workspace}\n"
            "File tools take ABSOLUTE paths. Build them from the root above, e.g.\n"
            f"  {workspace / 'app.py'}\n"
            "Relative paths such as 'app.py' are rejected. Never invent a path, and\n"
            "never use a path outside the workspace root.\n"
            "If a search returns nothing, widen it (search the workspace root, or\n"
            "list the directory) instead of repeating the same call.\n"
            "Files that exist right now (may be truncated for large projects):\n"
            f"{listing}\n"
        )

    # -- agent lifecycle -----------------------------------------------------
    async def _start_agent(self, agent_settings: AgentSettings):
        from google.antigravity import Agent, LocalOpenAIAgentConfig

        self.current_permission = agent_settings.permission
        signature = (
            agent_settings.model,
            str(agent_settings.workspace),
            agent_settings.permission.value,
        )
        if self._agent is not None and self._signature == signature:
            return self._agent

        await self._stop_agent()

        from ollama_bridge import ensure_bridge

        bridge = ensure_bridge(
            self.settings.ollama_host,
            self.settings.bridge_port,
            self.settings.num_thread,
            self.settings.num_ctx,
        )

        from google.antigravity import types as ag_types

        config = LocalOpenAIAgentConfig(
            model=agent_settings.model,
            base_url=bridge.base_url,
            workspaces=[str(agent_settings.workspace)],
            capabilities=ag_types.CapabilitiesConfig(
                enabled_tools=enabled_tools_for(agent_settings.permission)
            ),
            policies=self.build_policies(agent_settings),
            system_instructions=self._system_prompt(agent_settings.workspace),
            hooks=self._make_hooks(),
            tools=build_file_tools(self, agent_settings.workspace)
            if agent_settings.permission.allows_writes
            else None,
        ).lightweight()

        self._agent = Agent(config)
        await self._agent.__aenter__()
        self._signature = signature
        self.log("info", "agent_started", f"{agent_settings.model} @ {agent_settings.workspace}")
        return self._agent

    def _make_hooks(self) -> list:
        from google.antigravity.hooks import hooks as hooks_mod
        from google.antigravity import types

        worker = self

        class ActivityHook(hooks_mod.PreToolCallDecideHook):
            """Logs every tool call and enforces the workspace path guard."""

            async def run(self, context, data):
                name = getattr(data, "name", "tool")
                args = getattr(data, "args", None) or {}
                detail = worker._describe_tool_call(data)
                worker.log("tool", name, detail)

                # A model that cannot fix the code will try to fix the test
                # instead. Changing a test is therefore a separate, visible
                # decision: it needs approval unless the level is ``trusted``.
                target = worker._write_target(name, args)
                if target and name in WRITE_TOOLS and is_test_path(target):
                    if worker.current_permission is not safety.PermissionLevel.TRUSTED:
                        approved = await asyncio.to_thread(
                            worker.approvals.request,
                            name,
                            f"Change a TEST file: {target}\n\nEditing the test can hide the real bug. "
                            "Allow only if the test itself is wrong.",
                            600.0,
                        )
                        if not approved:
                            worker.log("error", "test_edit_denied", target)
                            return types.HookResult(
                                allow=False,
                                message=(
                                    "Blocked: this is a test file and the user did not approve "
                                    "changing it. Fix the source file the test exercises "
                                    "instead, or report what is wrong with the test."
                                ),
                            )
                        worker.log("info", "test_edit_approved", target)

                # Loop breaker: a small model will happily repeat the same
                # failing call forever. Allow a couple of retries, then say so.
                signature = f"{name}:{json.dumps(getattr(data, 'args', {}), sort_keys=True, default=str)}"
                with worker._call_lock:
                    worker._call_counts[signature] = worker._call_counts.get(signature, 0) + 1
                    repeats = worker._call_counts[signature]
                if repeats > MAX_IDENTICAL_CALLS:
                    worker.log("error", "loop_blocked", detail)
                    return types.HookResult(
                        allow=False,
                        message=(
                            "Blocked: you have already made this exact call "
                            f"{repeats - 1} times and the result will not change. "
                            "Do something different: widen the search (use the "
                            "workspace root instead of a subfolder), list the "
                            "directory, or answer with what you know."
                        ),
                    )

                workspace = worker.current_workspace
                if workspace:
                    for value in (getattr(data, "args", None) or {}).values():
                        if not isinstance(value, str) or not value.strip():
                            continue
                        if len(value) > 260 or "\n" in value:
                            continue
                        looks_like_path = (
                            (":\\" in value or value.startswith(("/", ".\\", "./")))
                            and any(sep in value for sep in ("\\", "/"))
                        )
                        if not looks_like_path:
                            continue
                        reason = safety.protected_reason(value)
                        if reason:
                            worker.log("error", "path_blocked", f"{value} ({reason})")
                            return types.HookResult(
                                allow=False,
                                message=f"Access denied: {reason}.",
                            )

                # Remember what this call is about: the post-tool hook receives
                # a ToolResult with no args, so this is where the facts come from.
                call_id = getattr(data, "id", "")
                info = {"name": name, "args": args, "at": time.time()}
                if target:
                    info["path"] = target
                    try:
                        stat = Path(target).stat()
                        info["existed"] = True
                        info["stat"] = (stat.st_mtime_ns, stat.st_size)
                    except OSError:
                        info["existed"] = False
                        info["stat"] = None
                if name == "run_command":
                    info["command"] = worker._command_from(data)
                with worker._call_lock:
                    worker._pending_calls[call_id or f"{name}:{len(worker._pending_calls)}"] = info
                    while len(worker._pending_calls) > 64:
                        worker._pending_calls.pop(next(iter(worker._pending_calls)))
                return types.HookResult(allow=True)

        class ResultHook(hooks_mod.PostToolCallHook):
            async def run(self, context, data):
                name = getattr(data, "name", "tool")
                error = getattr(data, "error", None)
                result = getattr(data, "result", "") or ""
                worker.log(
                    "error" if error else "result",
                    name,
                    str(error or result)[:1500],
                )

                call_id = getattr(data, "id", "")
                with worker._call_lock:
                    pending = worker._pending_calls.pop(call_id, None)
                    if pending is None:
                        # Ids can differ between the two hooks; match by tool name.
                        for key, value in list(worker._pending_calls.items()):
                            if value.get("name") == name:
                                pending = worker._pending_calls.pop(key)
                                break
                if pending:
                    try:
                        worker._record_tool_outcome(pending, error, str(result))
                    except Exception as exc:  # noqa: BLE001 - never break the turn
                        worker.log("error", "verification", f"{type(exc).__name__}: {exc}")

        return [ActivityHook(), ResultHook()]

    async def _stop_agent(self) -> None:
        if self._agent is not None:
            try:
                await self._agent.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass
            self._agent = None
            self._signature = None

    # -- chat ----------------------------------------------------------------
    def new_conversation(self, model: str = "") -> Conversation:
        self.current = Conversation(model=model or self.settings.active_model())
        self.conversations.save(self.current)
        return self.current

    def load_conversation(self, conversation_id: str) -> Conversation | None:
        convo = self.conversations.load(conversation_id)
        if convo:
            self.current = convo
        return convo

    def chat_stream(self, message: str, agent_settings: AgentSettings):
        """Start a turn and return a thread-safe queue of token/done/error events."""
        import queue as thread_queue

        events: thread_queue.Queue = thread_queue.Queue()
        self.current_workspace = str(agent_settings.workspace)
        self.verification.start_task(agent_settings.workspace)
        self.cancelled = False
        with self._call_lock:
            self._call_counts.clear()
            self._pending_calls.clear()

        async def runner():
            self._current_task = asyncio.current_task()
            try:
                agent = await self._start_agent(agent_settings)
                response = await agent.chat(message)
                collected = []
                async for token in response:
                    text = token if isinstance(token, str) else str(token)
                    collected.append(text)
                    events.put({"type": "token", "text": text})
                full = "".join(collected).strip()
                if not full:
                    try:
                        full = (await response.text()).strip()
                    except Exception:  # noqa: BLE001
                        full = ""
                events.put(self._finish_event(full))
            except asyncio.CancelledError:
                self.cancelled = True
                self.log("info", "cancelled", "stopped by the user")
                events.put(self._finish_event("Stopped by the user.", cancelled=True))
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.log("error", "chat", self.last_error)
                events.put({"type": "error", "error": self.last_error})
            finally:
                self._current_task = None

        def _drain():
            asyncio.run_coroutine_threadsafe(runner(), self._ensure_loop())

        threading.Thread(target=_drain, name="agent-submit", daemon=True).start()
        return events

    def _finish_event(self, text: str, cancelled: bool = False) -> dict:
        """Build the closing event, with a deterministic verdict attached.

        When the gate cannot back up the turn, the shortfall is appended to the
        message itself so it survives into the conversation history.
        """
        evaluation = self.verification.evaluate()
        self.log("info", "verification", f"{evaluation.status.value}: {evaluation.headline()}")
        note = evaluation.note()
        final = f"{text}\n\n{note}".strip() if note else text
        payload = {"type": "done", "text": final, "verification": evaluation.as_dict()}
        if cancelled:
            payload["cancelled"] = True
        return payload

    def cancel(self) -> bool:
        """Stop the running turn. Returns False when nothing is running."""
        loop = self._loop
        task = self._current_task
        if loop is None or task is None or task.done():
            return False
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            return False
        self.approvals.decline_all()
        return True

    def shutdown(self) -> None:
        self.approvals.decline_all()
        try:
            self._submit(self._stop_agent()).result(timeout=30)
        except Exception:  # noqa: BLE001
            pass
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)
