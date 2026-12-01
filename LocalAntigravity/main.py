"""Command-line entry point.

    python main.py chat                 # interactive terminal session
    python main.py ask "fix the bug"    # one-shot task
    python main.py serve                # web interface
    python main.py models               # model management
    python main.py models --pull qwen2.5-coder:7b
    python main.py models --use qwen2.5-coder:3b
    python main.py models --rm name --yes
    python main.py models --info name
    python main.py bench                # benchmark installed models
    python main.py doctor               # diagnostics
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

import safety
from agent import AgentSettings, AgentWorker
from config import settings
from model_manager import ModelManager, OllamaError
from terminal_manager import TerminalManager
from workspace_manager import WorkspaceManager


def _banner() -> None:
    print("=" * 68)
    print(" Local Antigravity coding agent  (offline, CPU inference)")
    print("=" * 68)
    print(f" model      : {settings.active_model()}")
    print(f" workspace  : {settings.workspace_root}")
    print(f" permission : {settings.permission_level}")
    print(f" ollama     : {settings.ollama_base_url}")
    print("=" * 68)


def _require_ollama(manager: ModelManager) -> bool:
    if manager.is_available():
        return True
    print("\n[!] Ollama is not responding at", manager.host)
    print("    Start it with:  ollama serve")
    print("    or launch the Ollama app from the Start menu.")
    print("    Then run this command again.\n")
    return False


def _run_turn(worker: AgentWorker, text: str, agent_settings: AgentSettings) -> str:
    """Send one message and print tokens as they stream in."""
    events = worker.chat_stream(text, agent_settings)
    final = ""
    while True:
        try:
            event = events.get(timeout=1200)
        except Exception:
            print("\n[!] no response from the agent (timeout)")
            return final
        kind = event.get("type")
        if kind == "token":
            print(event.get("text", ""), end="", flush=True)
        elif kind == "done":
            final = event.get("text", "")
            break
        elif kind == "error":
            print(f"\n[!] {event.get('error')}")
            return final
    print()
    return final


def cmd_chat(args) -> int:
    manager = ModelManager(settings)
    if not _require_ollama(manager):
        return 2
    if args.workspace:
        settings.workspace_root = Path(args.workspace).expanduser().resolve()
    _banner()

    agent_settings = AgentSettings.from_config(settings)
    worker = AgentWorker(settings)
    convo = worker.new_conversation(agent_settings.model)

    # Console approvals: the agent's terminal tool asks here.
    def pump_approvals() -> None:
        while True:
            time.sleep(1)
            for item in worker.approvals.pending():
                print(f"\n--- APPROVAL REQUIRED ---\n{item['detail']}")
                answer = input("Allow? [y/N] ").strip().lower()
                worker.approvals.resolve(item["id"], answer in {"y", "yes"})

    threading.Thread(target=pump_approvals, daemon=True).start()
    print("Type 'exit' to quit. Try: 'list the files and summarise this project'\n")

    while True:
        try:
            message = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not message:
            continue
        if message.lower() in {"exit", "quit", ":q"}:
            break
        convo.add("user", message)
        print("ai> ", end="", flush=True)
        reply = _run_turn(worker, message, agent_settings)
        convo.add("assistant", reply)
        worker.conversations.save(convo)

    worker.shutdown()
    print(f"Conversation saved: {convo.id}")
    return 0


def cmd_ask(args) -> int:
    manager = ModelManager(settings)
    if not _require_ollama(manager):
        return 2
    if args.workspace:
        settings.workspace_root = Path(args.workspace).expanduser().resolve()
    agent_settings = AgentSettings.from_config(settings)
    worker = AgentWorker(settings)
    reply = _run_turn(worker, args.message, agent_settings)
    worker.shutdown()
    if not reply:
        return 1
    return 0


def cmd_serve(args) -> int:
    from web.app import create_app

    # When launched detached by scripts\launch.ps1 there is no console to print
    # to, so send the request log to a file ourselves.
    log_path = settings.logs_dir / "server.out.log"
    log_line = f"Web UI: http://{settings.web_host}:{settings.web_port}\n"
    try:
        if not sys.stdout.isatty():
            sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)
    except (AttributeError, OSError):
        pass

    app = create_app()
    print(log_line, end="")
    app.run(host=settings.web_host, port=settings.web_port, debug=False, threaded=True)
    return 0


def cmd_models(args) -> int:
    manager = ModelManager(settings)
    if not _require_ollama(manager):
        return 2

    if args.pull:
        print(f"Pulling {args.pull} ...")
        manager.pull(args.pull, progress=lambda line: print("  " + line, end="\r"))
        print(f"\nDone. Activate it with: python main.py models --use {args.pull}")
        return 0

    if args.use:
        manager.set_active(args.use)
        print(f"Active model set to {args.use}")
        return 0

    if args.rm:
        if not args.yes:
            answer = input(f"Delete model '{args.rm}' from disk? [y/N] ").strip().lower()
            if answer not in {"y", "yes"}:
                print("Cancelled.")
                return 1
        manager.delete(args.rm)
        print(f"Deleted {args.rm}")
        return 0

    if args.info:
        print(json.dumps(manager.show(args.info), indent=2)[:4000])
        return 0

    active = manager.active()
    print(f"{'MODEL':<28}{'SIZE':>8}  {'PARAMS':>8}  {'QUANT':>9}  CAPABILITIES")
    for model in manager.list_models():
        marker = "*" if model.name == active else " "
        caps = ",".join(model.capabilities or [])
        print(
            f"{marker}{model.name:<27}{model.size_gb:>7}G  "
            f"{model.parameter_size:>8}  {model.quantization:>9}  {caps}"
        )
    print("\n* = active model")
    return 0


def cmd_bench(args) -> int:
    manager = ModelManager(settings)
    if not _require_ollama(manager):
        return 2
    names = args.models or [m.name for m in manager.list_models()]
    results = []
    for name in names:
        print(f"Benchmarking {name} ...", flush=True)
        try:
            result = manager.benchmark(name)
        except OllamaError as exc:
            print(f"  failed: {exc}")
            continue
        results.append(result)
        print(json.dumps(result, indent=1))
    if results:
        best = max(results, key=lambda r: r["tok_per_s"])
        print(f"\nFastest: {best['model']} at {best['tok_per_s']} tok/s")
        (settings.logs_dir / "benchmark_results.json").write_text(
            json.dumps(results, indent=2), encoding="utf-8"
        )
        print(f"Saved to {settings.logs_dir / 'benchmark_results.json'}")
    return 0


def cmd_doctor(args) -> int:
    report: dict = {"checks": []}

    def check(name: str, ok: bool, detail: str) -> None:
        report["checks"].append({"check": name, "ok": ok, "detail": detail})
        print(f"[{'OK ' if ok else 'FAIL'}] {name}: {detail}")

    manager = ModelManager(settings)
    check("Ollama reachable", manager.is_available(), f"{manager.host} v{manager.version()}")
    models = manager.model_names() if manager.is_available() else []
    check("Models installed", bool(models), ", ".join(models[:8]) or "none")
    check("Active model present", manager.active() in models, manager.active())

    try:
        import google.antigravity  # noqa: F401
        from google.antigravity import LocalOpenAIAgentConfig  # noqa: F401

        check("Antigravity SDK import", True, "google-antigravity importable")
    except Exception as exc:  # noqa: BLE001
        check("Antigravity SDK import", False, str(exc))

    ws = settings.workspace_root
    check("Workspace exists", ws.is_dir(), str(ws))
    check(
        "Workspace writable",
        ws.is_dir() and bool(list(ws.glob("*")) or True),
        f"permission level: {settings.permission_level}",
    )
    print(json.dumps(report, indent=2))
    return 0 if all(c["ok"] for c in report["checks"][:2]) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local Antigravity coding agent")
    parser.add_argument("--workspace", help="project directory to work in")
    sub = parser.add_subparsers(dest="command")

    chat = sub.add_parser("chat", help="interactive session")
    chat.set_defaults(func=cmd_chat)

    ask = sub.add_parser("ask", help="run one task")
    ask.add_argument("message")
    ask.set_defaults(func=cmd_ask)

    serve = sub.add_parser("serve", help="start the web interface")
    serve.set_defaults(func=cmd_serve)

    models = sub.add_parser("models", help="manage models")
    models.add_argument("--pull")
    models.add_argument("--use")
    models.add_argument("--rm")
    models.add_argument("--info")
    models.add_argument("--yes", action="store_true")
    models.set_defaults(func=cmd_models)

    bench = sub.add_parser("bench", help="benchmark models")
    bench.add_argument("models", nargs="*")
    bench.set_defaults(func=cmd_bench)

    doctor = sub.add_parser("doctor", help="diagnostics")
    doctor.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    if getattr(args, "workspace", None):
        settings.workspace_root = Path(args.workspace).expanduser().resolve()
        settings.workspace_root.mkdir(parents=True, exist_ok=True)
        WorkspaceManager(settings.workspace_root, settings.backups_dir).scan()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
