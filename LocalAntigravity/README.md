# Local Antigravity

A fully local AI coding environment for Windows: the official **Google Antigravity SDK**
driving a **local Ollama model** on a CPU-only laptop, with a permission system, a
lightweight web UI, model management and tests.

No cloud API key. No NVIDIA GPU. No subscription. Internet is only needed for the initial
downloads.

---

## Status — what is actually verified

Measured on the target machine (HP ProBook x360 435 G7, Ryzen 7 PRO 4750U, 16 GB, Windows 11),
2026-12-01.

| Capability | Status | Evidence |
|---|---|---|
| Ollama + local model serving | **Working** | Ollama 0.40.19, `qwen2.5-coder:3b` / `7b` installed |
| Antigravity SDK imports and runs locally | **Working** | `google-antigravity` 0.1.24, Python 3.12 |
| Agent reads a project, fixes a real bug, runs the tests | **Working** | 3/3 real runs; `1 passed` from pytest inside the agent loop |
| File create / edit / folder create with backup | **Working** | live run created `hello.py`; 63 automated tests |
| Agent-driven file **deletion**, always confirmed | **Working** | live run deleted `scratch.txt` via the custom tool; backup kept |
| Conversation history in the UI | **Working** | `logs/conversations/*.json`, sidebar list, click to reload |
| Terminal with policy + approval | **Working** | safe commands auto-approved, risky ones blocked/asked |
| Multi-panel workspace UI (explorer, editor, agent, terminal) | **Working** | loaded in a real browser: tree, tabs, syntax highlighting, model list, stage strip, no console errors |
| Verification gate (deterministic pass/fail per task) | **Working** | 49 automated tests; “Run check” ran pytest for real (exit 0) and rendered `tests, gate` |
| Stop a running task | **Working** | `/api/stop` cancels the turn; covered by tests, not yet exercised against a 2-minute generation |
| Offline operation | **Working** | full fix+test cycle with all outbound HTTP routed to a dead proxy |
| Antigravity **IDE** using a local model | **Not supported** | see [docs/ANTIGRAVITY_IDE.md](docs/ANTIGRAVITY_IDE.md) |
| Model speeds | **Measured** | 5–8.4 tok/s (3B), 2–3.8 tok/s (7B) depending on system load |
| CPU utilisation / RAM during inference | **Measured** | 42 % of 16 threads, 2.5 GB RAM (3B) — see [docs/BENCHMARKS.md](docs/BENCHMARKS.md) |

Not tested: sustained multi-minute generation under thermal load, and the IDE extension
option described in the IDE report (not installed, needs your approval).

Known limit: the 3B model is reliable on single-file tasks but not yet on *multi-file target
selection* ("find the source of this failure among dozens of files"). Real runs and the
failure modes are recorded in [docs/RELIABILITY.md](docs/RELIABILITY.md).

## Architecture

```
 your project folder  ──►  Antigravity SDK agent loop  ──►  Ollama (127.0.0.1:11434)
        ▲                        │                                  ▲
        │                        │ tools: view/create/edit_file,     │
        │                        │        run_command, list_directory│
        │                        ▼                                  │
        │              ollama_bridge.py (127.0.0.1:11435/v1) ───────┘
        │              OpenAI-compatible adapter that turns
        │              the model's text tool calls into real
        │              OpenAI tool_calls
        │
   web UI (Flask, 127.0.0.1:8765)  ── chat, model switching, approvals, activity
```

### Why the bridge exists

Ollama's `/v1` endpoint (and its native `/api/chat`) returns tool calls from these quantised
Qwen2.5-Coder builds as **text**, not as `tool_calls`. The SDK therefore never saw a tool
call and the agent silently did nothing. `ollama_bridge.py` serves an OpenAI-compatible
endpoint that parses those text tool calls into real `tool_calls`. It is standard library
only, binds to loopback, and is the piece that makes local agents actually work.

## Requirements

* Windows 10/11 x64
* Python **3.10+** (3.12 used here; the SDK requires ≥3.10 — the system default 3.9 is not enough)
* [Ollama for Windows](https://ollama.com/download/windows)
* ~6 GB free disk for the 3B + 7B models

## Install

```powershell
cd LocalAntigravity
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

The script finds a suitable Python, creates `.venv`, installs `requirements.txt`, verifies
Ollama, pulls `qwen2.5-coder:3b` if missing, creates `.env` and runs diagnostics.
It never installs system software — if Ollama or Python is missing it tells you what to do.

## Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch.ps1
```

Opens <http://127.0.0.1:8765>. Options: `-Workspace C:\code\myapp`, `-Port 8800`,
`-StartOllama`, `-NoBrowser`.

Stop:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\shutdown.ps1
```

Stops the recorded server process (and its children) and unloads models from RAM.

### Terminal-only use

```powershell
.venv\Scripts\python.exe main.py chat          # interactive session
.venv\Scripts\python.exe main.py ask "explain app.py"
.venv\Scripts\python.exe main.py --workspace C:\code\myapp chat
```

## Using the agent

1. **Point it at a project** — web UI *Project* box, or `-Workspace`, or
   `ANTIGRAVITY_WORKSPACE` in `.env`.
2. **Pick a permission level** (web UI *Permission*):

| Level | Can do |
|---|---|
| `read_only` | list, search, read files |
| `standard` *(default)* | + create/edit/delete files, run **safe** commands (tests, lint, `git status`) automatically; anything risky asks first |
| `trusted` | + risky commands auto-approved (nothing is asked); destructive commands still refused |

`standard` can run the test suite, which is what makes the implement → test → repair loop
work without prompting you for every `pytest` run. Destructive commands (`format`,
registry edits, privilege elevation, piping downloads into a shell) are refused at **every**
level, including `trusted`.

3. **Ask for work.** Good prompts are concrete:
   * "Read app.py and test_app.py, then add a `due_date` field to the task model and update the tests."
   * "The test in test_app.py fails; find the cause, fix it and run pytest."
   * "Refactor `count_done` into a reusable helper and explain the change."

The agent inspects first, plans, edits, runs tests, and reports what it changed. Every
overwrite **and every deletion** is backed up to `logs/backups/<timestamp>/`.

Deletion is a custom tool (the SDK has none): the agent can only remove a file inside the
workspace, and it must ask you first — in the UI an *Allow / Deny* panel appears, in the
console it prompts `[y/N]`.

### Extra tools the agent has

The agent is given the full coding toolset — `view_file`, `list_directory`,
`search_directory`, `find_file`, `create_file`, `edit_file`, `run_command` — explicitly via
`CapabilitiesConfig(enabled_tools=...)`. This matters: the SDK's `.lightweight()` preset
would otherwise install `BuiltinTools.minimal()` (only `view_file`, `create_file`,
`edit_file`, `run_command`) and silently remove directory listing and search, leaving the
model to guess file paths. A regression test (`tests/test_agent_config.py`) builds a real
config and asserts those tools survive the preset.

A second, separate guard covers the most damaging shortcut a small model takes: changing
the test until it passes. Below `trusted`, any `edit_file`/`create_file`/`delete_file` that
targets a test file raises an approval request (*“Change a TEST file: tests/test_x.py”*), and
a denial blocks the call with an instruction to fix the source instead. The prompt also
lists test files with a `(TEST)` marker so the model can tell them apart. Covered by
`tests/test_verification_wiring.py`.

Beyond that, this project registers two more tools (`agent.py` → `build_file_tools`):

* `delete_file(path)` — confirmation required, backup kept,
* `create_folder(path)` — creates nested folders inside the project.

**Expect ~8 tokens/second.** A small fix takes 1–3 minutes. Give it a focused task rather
than a vague one; the 3B model is a good pair programmer, not an architect.

### Approvals

At `standard` and `trusted` every terminal command is classified first:

* **safe** (`pytest`, `git status`, `python x.py`, …) → runs automatically,
* **needs approval** (installs, deletes, unknown binaries) → the UI shows an *Allow / Deny*
  panel; the console `chat` mode asks `[y/N]`,
* **blocked** (format, registry, diskpart, privilege elevation, piping downloads into a shell) → always refused.

File tools are additionally restricted to the workspace, and credential/IDE/system paths
(`C:\Windows`, `C:\Program Files`, `.ssh`, `.aws`, browser profiles, `AppData\…\Antigravity`,
`.env`) are refused even inside it.

## Workspace UI

The web interface is a four-panel coding workspace, not a chat page:

```
┌──────────────────────────────────────────────────────────────────────────┐
│ LA Local Antigravity   workspace/        permission ▾   panel toggles    │
├────┬─────────────────┬────────────────────────────┬──────────────────────┤
│ ▣  │ EXPLORER     ⟳  │  test_app.py ×  app.py ×   │ Agent    model ▾  +  │
│ ⌕  │ ▾ demo_project  │ ────────────────────────── │ Inspecting→Planning  │
│ ⟳  │    app.py       │  1  from app import ...    │ →Editing→Testing→…   │
│ ✓  │    test_app.py  │  2  def test_count():      │  messages, tool cards│
│    │ HISTORY         │                            │  approvals, verdict  │
│    │                 ├────────────────────────────┤  composer  Send/Stop │
│ ⚙  │                 │ Terminal│Tests│Problems│Log│                      │
├────┴─────────────────┴────────────────────────────┴──────────────────────┤
│ ● ollama 0.40.19  qwen2.5-coder:3b  standard    ⚠ unverified  workspace  │
└──────────────────────────────────────────────────────────────────────────┘
```

What each part does, and the endpoint behind it:

| Panel | Actions | Backed by |
|---|---|---|
| Explorer | expand/collapse folders, open files, refresh | `GET /api/tree` |
| Search | full-text search across the project | `GET /api/search?q=` |
| Editor | tabs, line numbers, syntax highlighting, diff against the last backup | `GET /api/file`, `GET /api/diff` |
| Agent | chat, model switch, live tool cards, approvals, stop | `/api/chat`, `/api/events`, `/api/approve`, `/api/stop` |
| Terminal / Tests / Problems / Log | command output, check results, errors, full activity | `GET /api/activity`, `/api/verification` |
| Status bar | ollama state, model, permission, verification verdict, workspace | `GET /api/state` |

The stage strip (*Inspecting → Planning → Editing → Running tests → Fixing → Verifying*) is
derived from the actual tool events of the current turn. Nothing advances on a timer, and no
progress is invented: an unvisited stage stays grey.

No frontend framework or CDN is used — one stylesheet, one script, no build step. Syntax
highlighting is a ~90-line tokeniser in `web/static/app.js` (no highlight.js), so the UI
loads instantly and works offline.

Keyboard: `Ctrl+B` toggles the explorer, `Ctrl+J` the agent panel, `Enter` sends,
`Shift+Enter` newlines. Under 980 px wide the agent panel stacks below the editor rather
than disappearing.

## Verification gate

A task is judged by fixed rules, never by asking the model whether it finished.

Every turn records two things: the files that changed, and the checks that ran.

* Changes come from the pre-tool arguments of `edit_file` / `create_file` / `delete_file`,
  confirmed against the filesystem (a write that changed nothing is not a change).
  `ToolResult` carries no arguments, so the two hooks are paired by tool-call id.
* Checks are classified by pattern: test runs (`pytest`, `npm test`, `flutter test`, …),
  syntax checks (`py_compile`, `compileall`, `node --check`), type checkers (`mypy`, `tsc`),
  and linters (`ruff`, `eslint`). `python app.py`, `git status` and friends prove nothing.

Then one of four verdicts:

| Verdict | Rule |
|---|---|
| `no_changes` | nothing was modified |
| `failed` | a check that ran *after* a change reported failure |
| `verified` | every change is covered by a check that ran after it |
| `unverified` | changes exist that no passing check covers |

A check only covers a change if it is capable of exercising it: a Python suite covers `.py`
files, not `.js`; `py_compile a.py` covers `a.py` only. A test run that collected no tests
covers nothing, and a command that failed to start is recorded as *unknown*, not as a
failure. When the verdict is not `verified`, a short deterministic note is appended to the
agent's reply, so the claim and its caveat stay together in the history.

**Run check** (`POST /api/verify`) is the ground truth: it runs the project's own command
through `terminal_manager` and reads the real exit code, because the SDK's `run_command`
returns text with no exit status. Exit code 5 from pytest ("no tests collected") is recorded
as *unknown* rather than as a failure.

Deliberate limitation: a green suite is treated as covering changed source files of the same
language. That is an assumption, so a verdict is reported as coverage rather than proof that
the whole application works — and `verified (syntax only)` is shown distinctly from
`verified`.

## Models

```powershell
scripts\models.ps1                              # list, with the active model marked *
scripts\models.ps1 -Pull qwen2.5-coder:7b       # download
scripts\models.ps1 -Use qwen2.5-coder:7b        # switch (also in the web UI)
scripts\models.ps1 -Info qwen2.5-coder:3b
scripts\models.ps1 -Remove <name>               # asks first
scripts\models.ps1 -Benchmark                   # measures tok/s, load, TTFT
```

Measured on this laptop:

| Model | Disk | tok/s | Verdict |
|---|---|---|---|
| `qwen2.5-coder:3b` | 1.9 GB | **8.35** | default — fast, solved the test task every run |
| `qwen2.5-coder:7b` | 4.7 GB | 3.77 | better diffs, ~2× slower |
| `qwen3:4b` | 2.5 GB | 5.82 | chatty, worse at tool use here |
| `qwen3.5:9b` | 6.6 GB | 3.00 | too slow for an agent loop on this CPU |

Only one model is loaded at a time; `keep_alive=10m` releases it when idle.

## Configuration (`.env`)

Copy `.env.example` → `.env` (setup does it). Key entries:

```ini
ANTIGRAVITY_MODEL=qwen2.5-coder:3b
ANTIGRAVITY_NUM_THREAD=16        # measured best on this CPU
ANTIGRAVITY_NUM_CTX=16384
ANTIGRAVITY_MAX_TOKENS=2048
ANTIGRAVITY_PERMISSION=standard  # read_only | standard | trusted
ANTIGRAVITY_APPROVE_COMMANDS=true
ANTIGRAVITY_WEB_PORT=8765
# ANTIGRAVITY_WORKSPACE=C:/code/my-project
```

## Tests

```powershell
.venv\Scripts\python.exe -m pytest tests -q            # 148 passed, 1 skipped
```

The slow real-model test is opt-in:

```powershell
$env:ANTIGRAVITY_E2E=1
.venv\Scripts\python.exe -m pytest tests/test_agent_e2e.py -v -s
```

It starts a real agent against Ollama, has it fix a failing test in a temp project, and
asserts the file changed. Takes ~2.5 minutes with the 3B.

## Diagnostics

```powershell
scripts\diagnostics.ps1        # hardware, Python, Ollama, models, UI, IDE version
.venv\Scripts\python.exe main.py doctor
```

If Ollama is down the scripts say so explicitly rather than failing quietly:

```
[!] Ollama is not responding at http://127.0.0.1:11434
    Start it with:  ollama serve
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `No module named google.antigravity` | Wrong Python. Use `.venv\Scripts\python.exe` (3.12); the SDK needs ≥3.10 |
| `Cannot reach Ollama` | Start Ollama (`ollama serve` or the Start-menu app), then re-run |
| Agent answers without reading your files | Vague prompt at 3B. Say "read `app.py` first and quote the function" |
| Agent invents a path / loops on `view_file` | Model lost track of the root. Restart the conversation; keep the project small |
| `google-antigravity` install fails | Python < 3.10. `py -3.12` must exist; create the venv with it |
| Web UI port busy | `-Port 8800`, or run `scripts\shutdown.ps1` |
| Agent tool calls do nothing | The bridge is not running — it is started automatically; check the console for `Cannot reach Ollama` |
| Very slow (>5 min for a small fix) | 7B or 9B active, or another model is still in RAM: `scripts\shutdown.ps1`, then switch to 3B |

## Offline operation

After setup, everything runs without internet. Verified by running a complete agent cycle
(fix a bug → run pytest → pass) with `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` pointed at a
dead port and only `127.0.0.1` exempt. The SDK uses no API key; all endpoints are loopback
(`11434` Ollama, `11435` bridge, `8765` UI). A true airgap test (disabling the network
adapter) needs your approval and was not performed.

## Updating

```powershell
.venv\Scripts\python.exe -m pip install -U -r requirements.txt   # Python deps
ollama pull qwen2.5-coder:3b                                     # model refresh
```

Antigravity IDE updates itself; re-check [docs/ANTIGRAVITY_IDE.md](docs/ANTIGRAVITY_IDE.md)
after a major version bump.

## Project layout

```
LocalAntigravity/
  main.py              CLI: chat, ask, serve, models, bench, doctor
  config.py            settings from .env, tuned defaults
  agent.py             SDK agent, policies, approvals, activity log, cancel
  verification.py      deterministic verification gate (changes, checks, verdict)
  ollama_bridge.py     OpenAI-compatible adapter (text tool calls -> tool_calls)
  safety.py            permission levels, path guards, command classification
  workspace_manager.py project scan, file ops, backups, diffs
  terminal_manager.py  controlled subprocess execution
  model_manager.py     list/pull/use/remove/info/benchmark
  conversation.py      JSON conversation history
  web/                 Flask app + the four-panel workspace UI
  scripts/             setup / launch / shutdown / diagnostics / models
  tests/               148 unit tests + opt-in real-model test
  docs/                IDE compatibility report, benchmark report
  workspace/demo_project/  small Flask project to try the agent on
```

## Hardware limits to keep in mind

16 GB of RAM shared with Windows and the IDE is the real constraint, not the CPU. The 3B
model leaves ~5–8 GB free; the 7B roughly halves that. Nothing here will make a 7B model
feel fast on this laptop — it is honest local inference, not a cloud substitute. It is
genuinely useful for scoped work: read this file, fix this function, run these tests.
