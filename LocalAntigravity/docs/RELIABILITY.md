# Agent reliability: what was measured, what still fails

Measured on the target laptop with `qwen2.5-coder:3b`, Ollama 0.40.19, default
`standard` permission. This file records real runs, including the failures.

## Fixed in this stage (verified)

| Problem | Cause | Fix | Evidence |
|---|---|---|---|
| Agent guessed file paths, e.g. `C:\Users\admin\.gemini\antigravity\math_utils.py` | `.lightweight()` installs `BuiltinTools.minimal()` = `view_file, create_file, edit_file, run_command`, silently removing `list_directory`, `search_directory`, `find_file`. The model had no way to look around. | Pass `CapabilitiesConfig(enabled_tools=...)` explicitly before `.lightweight()` (`agent.py` → `enabled_tools_for`) | `list_directory` and `find_file` observed running in a live agent run; `tests/test_agent_config.py::test_lightweight_preset_preserves_the_coding_toolset` asserts the real config keeps them |
| Agent could not run tests at the default permission | `standard` had `policy.deny(run_command)` | `standard` now classifies commands: safe ones (`pytest`, `git status`, `python x.py`) run directly; risky ones ask; destructive ones are refused. `trusted` auto-approves risky ones. | Live run: `command_auto_approved: python -m pytest -q`, then `[100%] 1 passed` |
| Agent repeated the same failing tool call indefinitely | No loop detection | `MAX_IDENTICAL_CALLS = 3` in the pre-tool hook: the 4th identical call is blocked with an instruction to change approach | 6 identical `find_file` calls in the old build vs `loop_blocked` entries in the new one |
| Prompt told the model to use relative paths | Builtin tools require absolute paths (`pkg must be an absolute path`) | Prompt now gives the workspace root and states that tools take absolute paths | Absolute paths used correctly in the live run |
| Agent tried to make a failing test pass by editing the test | Weak instruction | Rule 8: never edit a test to make it pass — read it, then change the module it imports | Not yet re-verified end to end (see below) |

## Still failing (honest result)

**Task used:** a 70-file project where the bug is in `billing/tax.py`, which is *not* in
the 60-file list injected into the prompt. The agent must discover it and fix it.

| Run | Result | Detail |
|---|---|---|
| Before this stage | Failed | No discovery tools at all; looped on `find_file` |
| After P1/P1b | Failed, but progressed much further | `list_directory` → `pytest` → `find_file` (root) → `view_file` all worked; the model then latched onto `test_tax.py`, tried to edit it, was blocked by the loop guard, and never opened `billing/tax.py` |
| After adding rules 8–10 | Failed | No tool call at all for 6+ minutes; `llama-server` was busy (~2 cores) generating prose |

No files were damaged in any run: the workspace copies were byte-identical afterwards, and
every overwrite/deletion keeps a backup in `logs/backups`.

**Conclusion:** with the 3B model, *single-file* tasks work reliably (read → edit → test →
pass, reproduced repeatedly). *Multi-file target selection* — "find the source of this
failure among 70 files" — is not reliable at 3B, and the failure mode is now safe and
visible rather than silent.

## Next steps, in order

1. **Verification gate (P2).** Track files changed and commands run per turn; if a turn
   changed code without running a check, mark the result *unverified* in the UI instead of
   letting the claim stand. Deterministic, no model needed.
2. **Plan mode (P3).** Force an explicit plan turn (read-only) before edits on large tasks.
   `AgentBehavior.INTERACTIVE` also removes the `ASK_QUESTION is enabled, but
   agent_behavior is not INTERACTIVE` warning and enables planning features.
3. **Better retrieval.** Instead of listing 60 files, give the model the failing test's
   import graph (which module the test imports) before it chooses a file.
4. **Re-test the same scenario with `qwen2.5-coder:7b`** to quantify how much of this is
   model size. At ~3.8 tok/s a run takes 4–6 minutes, so it has not been done yet.
