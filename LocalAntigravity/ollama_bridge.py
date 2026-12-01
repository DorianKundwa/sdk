"""Local OpenAI-compatible bridge between the Antigravity SDK and Ollama.

Why this exists
---------------
Ollama >=0.4 can expose ``/v1/chat/completions``, but for the quantised
Qwen2.5-Coder builds tested here it returns tool calls as *text* inside
``message.content`` (a JSON blob or a ```json fenced block) instead of
populating ``message.tool_calls``. The Antigravity SDK therefore never sees a
tool call and the agent silently does nothing.

This module serves an OpenAI-compatible endpoint on loopback that:

  * forwards chat requests to Ollama,
  * tells the model, in one short system line, exactly how to request a tool,
  * parses JSON tool calls out of the reply text,
  * re-emits them as proper OpenAI ``tool_calls`` (finance_reason="tool_calls"),
  * converts OpenAI ``tool`` result messages back into plain text for Ollama.

It is standard library only, binds to 127.0.0.1, and never touches the network.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

#: Injected only when the caller supplies tools.
TOOL_PROTOCOL = (
    "TOOL CALL FORMAT (mandatory):\n"
    "When you need a tool, reply with NOTHING but one JSON object:\n"
    '{"name": "<tool name>", "arguments": {<arguments>}}\n'
    "To call several tools in a row, output one such object per line.\n"
    "Do not wrap it in markdown, do not explain, do not invent paths.\n"
    "When you are done, reply with normal prose and no JSON.\n"
)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _balanced_objects(text: str) -> list[str]:
    """Extract every top-level balanced {...} block, ignoring braces in strings."""
    blocks: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    blocks.append(text[start : index + 1])
                    start = -1
    return blocks


def _looks_like_tool_call(obj: Any, allowed: set[str] | None) -> bool:
    if not isinstance(obj, dict):
        return False
    name = obj.get("name") or obj.get("tool") or obj.get("function")
    if isinstance(name, dict):
        name = name.get("name")
    if not isinstance(name, str) or not name:
        return False
    if allowed and name not in allowed:
        return False
    args = obj.get("arguments", obj.get("parameters", obj.get("args", {})))
    return isinstance(args, (dict, str, type(None)))


def parse_tool_calls(text: str, allowed: set[str] | None = None) -> list[dict]:
    """Find tool calls embedded in model text.

    Handles: bare JSON objects, ```json fenced blocks, a JSON array of calls,
    OpenAI-style {"tool_calls": [...]}, and one call per line.
    """
    if not text:
        return []

    candidates: list[str] = []
    for match in _FENCE_RE.finditer(text):
        candidates.append(match.group(1).strip())
    candidates.extend(_balanced_objects(text))

    calls: list[dict] = []
    seen: set[str] = set()

    for candidate in candidates:
        payloads: list[Any] = []
        try:
            payloads.append(json.loads(candidate))
        except (json.JSONDecodeError, ValueError):
            continue

        for payload in list(payloads):
            if isinstance(payload, dict) and "tool_calls" in payload:
                nested = payload["tool_calls"]
                if isinstance(nested, list):
                    payloads = [n for n in nested] + payloads
            elif isinstance(payload, list):
                payloads = payload + payloads

        for payload in payloads:
            if not _looks_like_tool_call(payload, allowed):
                continue
            name = payload.get("name") or payload.get("tool") or payload.get("function")
            if isinstance(name, dict):
                name = name.get("name", "")
            args = payload.get("arguments", payload.get("parameters", payload.get("args", {})))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if not isinstance(args, dict):
                args = {}
            signature = name + json.dumps(args, sort_keys=True)
            if signature in seen:
                continue
            seen.add(signature)
            calls.append(
                {
                    "id": f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            )
    calls.sort(key=lambda c: text.find(c["function"]["name"]))
    return calls


def strip_tool_text(text: str, allowed: set[str] | None = None) -> str:
    """Remove tool-call JSON from text so the user never sees raw JSON."""
    cleaned = text
    for block in _balanced_objects(text):
        try:
            payload = json.loads(block)
        except json.JSONDecodeError:
            continue
        if _looks_like_tool_call(payload, allowed):
            cleaned = cleaned.replace(block, "")
    cleaned = _FENCE_RE.sub(
        lambda m: "" if parse_tool_calls(m.group(1), allowed) else m.group(0), cleaned
    )
    return cleaned.strip()


_BRIDGES: dict[tuple[str, int], "BridgeServer"] = {}


def ensure_bridge(
    ollama_host: str, port: int = 11435, num_thread: int = 16, num_ctx: int = 16384
) -> "BridgeServer":
    """Start (once per process) the bridge the SDK should talk to."""
    key = (ollama_host, port)
    existing = _BRIDGES.get(key)
    if existing is not None:
        return existing
    server = BridgeServer(ollama_host, port, num_thread, num_ctx)
    try:
        server.start()
    except OSError:
        # Port already bound (a previous run or the launch script owns it).
        # The endpoint is still valid, we simply do not own the socket.
        server._server = None
    _BRIDGES[key] = server
    return server


class BridgeServer:
    """A tiny OpenAI-compatible HTTP server in front of Ollama."""

    def __init__(self, ollama_host: str, port: int = 11435, num_thread: int = 16, num_ctx: int = 16384):
        self.ollama_host = ollama_host.rstrip("/")
        self.port = port
        self.num_thread = num_thread
        self.num_ctx = num_ctx
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> "BridgeServer":
        if self._server is not None:
            return self

        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # keep stdout clean
                pass

            def do_GET(self):
                if self.path.rstrip("/") in ("/v1/models", "/models"):
                    bridge._send_json(self, {"object": "list", "data": bridge._model_list()})
                elif self.path.rstrip("/") in ("/health", "/v1/health"):
                    bridge._send_json(self, {"status": "ok"})
                else:
                    self.send_error(404)

            def do_POST(self):
                if self.path.rstrip("/") not in ("/v1/chat/completions", "/chat/completions"):
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, json.JSONDecodeError):
                    self.send_error(400)
                    return
                try:
                    if payload.get("stream"):
                        bridge._handle_stream(self, payload)
                    else:
                        bridge._send_json(self, bridge._completion(payload))
                except urllib.error.URLError as exc:
                    bridge._send_json(
                        self,
                        {
                            "error": {
                                "message": f"Cannot reach Ollama at {bridge.ollama_host}: {exc}",
                                "type": "ollama_unreachable",
                            }
                        },
                        status=503,
                    )
                except Exception as exc:  # noqa: BLE001 - surfaced to the caller
                    bridge._send_json(
                        self, {"error": {"message": str(exc), "type": "bridge_error"}}, status=500
                    )

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="ollama-bridge", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _send_json(handler: BaseHTTPRequestHandler, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _model_list(self) -> list[dict]:
        try:
            with urllib.request.urlopen(f"{self.ollama_host}/api/tags", timeout=10) as response:
                tags = json.loads(response.read().decode())
        except (urllib.error.URLError, json.JSONDecodeError):
            return []
        return [
            {"id": m.get("name"), "object": "model", "owned_by": "ollama"}
            for m in tags.get("models", [])
        ]

    def _tool_names(self, payload: dict) -> set[str]:
        names = set()
        for tool in payload.get("tools") or []:
            fn = tool.get("function") or {}
            if fn.get("name"):
                names.add(fn["name"])
        return names

    def _build_messages(self, payload: dict) -> list[dict]:
        messages: list[dict] = []
        system_parts: list[str] = []

        for message in payload.get("messages", []):
            role = message.get("role")
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(
                    part.get("text", "") for part in content if isinstance(part, dict)
                )
            content = content or ""

            if role == "system":
                system_parts.append(content)
                continue
            if role == "tool":
                label = message.get("name") or "tool"
                messages.append({"role": "user", "content": f"[RESULT of {label}]\n{content}"})
                continue
            if role == "assistant":
                calls = message.get("tool_calls") or []
                text = content
                for call in calls:
                    fn = call.get("function", {})
                    text += f"\n{{\"name\": \"{fn.get('name')}\", \"arguments\": {fn.get('arguments', '{}')}}}"
                messages.append({"role": "assistant", "content": text.strip() or "(thinking)"})
                continue
            messages.append({"role": "user", "content": content})

        if payload.get("tools"):
            system_parts.append(TOOL_PROTOCOL)
        if system_parts:
            messages.insert(0, {"role": "system", "content": "\n\n".join(system_parts)})
        return messages

    def _ollama_chat(self, payload: dict) -> dict:
        options = {
            "temperature": payload.get("temperature", 0.15),
            "num_thread": self.num_thread,
            "num_ctx": self.num_ctx,
        }
        if payload.get("max_tokens"):
            options["num_predict"] = int(payload["max_tokens"])
        body = {
            "model": payload.get("model"),
            "messages": self._build_messages(payload),
            "stream": False,
            "options": options,
        }
        if payload.get("tools"):
            body["tools"] = payload["tools"]
        if payload.get("stop"):
            body["options"]["stop"] = payload["stop"]

        request = urllib.request.Request(
            f"{self.ollama_host}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=1800) as response:
            return json.loads(response.read().decode("utf-8"))

    def _completion(self, payload: dict) -> dict:
        result = self._ollama_chat(payload)
        message = result.get("message", {}) or {}
        text = message.get("content", "") or ""
        allowed = self._tool_names(payload)

        calls = list(message.get("tool_calls") or [])
        if not calls:
            calls = parse_tool_calls(text, allowed)

        normalised = []
        for call in calls:
            fn = call.get("function", call)
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            normalised.append(
                {
                    "id": call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": fn.get("name", ""), "arguments": json.dumps(args)},
                }
            )

        choice_message: dict[str, Any] = {"role": "assistant", "content": None if normalised else text}
        if normalised:
            choice_message["tool_calls"] = normalised

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model", ""),
            "choices": [
                {
                    "index": 0,
                    "message": choice_message,
                    "finish_reason": "tool_calls" if normalised else "stop",
                }
            ],
            "usage": {
                "prompt_tokens": result.get("prompt_eval_count", 0),
                "completion_tokens": result.get("eval_count", 0),
                "total_tokens": result.get("prompt_eval_count", 0) + result.get("eval_count", 0),
            },
        }

    def _handle_stream(self, handler: BaseHTTPRequestHandler, payload: dict) -> None:
        completion = self._completion(payload)
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()

        base = {
            "id": completion["id"],
            "object": "chat.completion.chunk",
            "created": completion["created"],
            "model": completion["model"],
        }
        choice = completion["choices"][0]
        message = choice["message"]

        def emit(delta: dict, finish: str | None = None) -> None:
            chunk = dict(base)
            chunk["choices"] = [{"index": 0, "delta": delta, "finish_reason": finish}]
            handler.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
            handler.wfile.flush()

        emit({"role": "assistant"})
        if message.get("tool_calls"):
            emit({"tool_calls": [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]})
            emit({}, "tool_calls")
        else:
            text = message.get("content") or ""
            for start in range(0, len(text), 48):
                emit({"content": text[start : start + 48]})
            emit({}, choice["finish_reason"])

        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()
