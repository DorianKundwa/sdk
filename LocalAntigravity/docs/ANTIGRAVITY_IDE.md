# Antigravity IDE integration — compatibility report

**Tested installation:** Antigravity IDE **2.9.0** (VS Code core 1.107.0), agent extension
`google-antigravity` 1.13.0, installed at
`C:\Users\admin\AppData\Local\Programs\Antigravity IDE`.
**Investigated:** 2026-12-01 on the target laptop.

## Short answer

**The Antigravity IDE cannot be pointed at a local model, and no supported switch exists in
version 2.9.0.** The local-model path that *is* supported is the **Antigravity SDK**
(`LocalOpenAIAgentConfig`) — which is System B of this project and is running and tested.

Cloud models inside the IDE therefore remain necessary for the IDE's own chat/agent panel.
The local agent you have here runs *next to* the IDE and edits the same project folders.

## Evidence

### 1. Official policy

The Antigravity plans documentation states that bring-your-own-key and
bring-your-own-endpoint are **not supported**. Multiple independent write-ups from
Nov 2026 confirm the same, and report that writing `antigravity.ai.provider` /
`antigravity.openai-compatible.*` keys into `settings.json` has no effect.

### 2. Strings inside the installed 2.9.0 build

Searched the actual bundles on this machine (not the docs):

| Search term | `extensions/agy/dist/extension.js` | `extensions/agy/bridge.js` | `out/vs/workbench/workbench.desktop.main.js` |
|---|---|---|---|
| `custom_models` | 0 | 0 | **1** |
| `openai-compatible` | 0 | 0 | 0 |
| `antigravity.ai.provider` | 0 | 0 | 0 |
| `11434` (Ollama port) | 0 | 0 | 1 (a localization key id, not a port) |

The single `custom_models` hit is the decisive one:

```js
var dTu="last_selected_agent_model_sentinel_key",
gfa=cTu({topic:"uss-modelPreferences", sentinelKey:dTu, ...});
pfa="custom_models";
function M7t(t){const e=t.data[pfa]?.value; ...}
function P7t(t){...topicName:"uss-modelPreferences"...}
```

`custom_models` is a **topic in the user's cloud-synced account preferences**
(`uss-modelPreferences`), not a local configuration file. There is no reader for a local
`custom_models.json`, so the community "add a model" patch that writes
`~/.gemini/antigravity/custom_models.json` **does not apply to this build** — the file would
simply be ignored.

### 3. Extension settings surface

The full `contributes.configuration` list of `google-antigravity` 1.13.0 contains **no**
model, provider or endpoint setting. It covers keybindings, server ports, telemetry, diff
behaviour, comments and CA certificates only. A `BYOK` enum exists in the billing code
(`BILLING_MODE.BYOK = 3`) but it is plan/billing plumbing, not a user-facing provider switch.

## What works instead

| Option | Status | Notes |
|---|---|---|
| **Antigravity SDK + local model** (this project) | **Implemented and tested** | The documented, supported way to run Antigravity agents locally. Edits the same project folders the IDE has open. |
| Run the local agent in the IDE's integrated terminal | **Works now** | `python main.py chat` inside the IDE terminal gives you local AI in the same window, with full file access to the open project. |
| Local-AI extension from Open VSX (e.g. Continue 2.1.0) | Available, **not installed** | Antigravity's extension gallery is `open-vsx.org`; Continue can talk to Ollama at `http://127.0.0.1:11434/v1` for inline completion and chat. This is a separate assistant, not the Antigravity agent. Installing it needs your approval. |
| MCP servers for tools | Supported by the IDE | Gives the IDE's cloud agent your local tools/data; does not make the model local. |
| Patching the IDE to accept local endpoints | **Not viable on 2.9.0** | No local config reader exists (see evidence above). Would require disabling signature checks and rewriting remote-synced preferences — unsafe and out of scope. |

## Recommended workflow

1. Open the project in Antigravity IDE as usual.
2. In the IDE's terminal: `powershell -ExecutionPolicy Bypass -File scripts\launch.ps1`
   (or open the web UI once and keep it in a browser tab).
3. Use the IDE for editing/navigation and the local agent for offline work — refactors,
   bug fixing, test runs — on the same files. Both see the same folder; the agent only ever
   writes inside the selected project, and every overwrite is backed up to
   `logs/backups`.

## If you want to re-check after an IDE update

```powershell
$app = "$env:LOCALAPPDATA\Programs\Antigravity IDE\resources\app"
Select-String -Path "$app\out\vs\workbench\workbench.desktop.main.js" -Pattern "custom_models|openai-compatible"
```

If a future release ships a real local-provider UI, this report becomes obsolete — re-run the
checks above before assuming it does.
