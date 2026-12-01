"""Regression tests for agent wiring: tool exposure and permission policies.

These guard the bug where ``.lightweight()`` installed ``BuiltinTools.minimal()``
and silently removed directory listing and search, so the model had to guess
file paths.
"""

import pytest

import safety
from agent import enabled_tools_for


def names(tools) -> set[str]:
    return {str(tool) for tool in tools}


@pytest.mark.parametrize(
    "level",
    [safety.PermissionLevel.STANDARD, safety.PermissionLevel.TRUSTED],
)
def test_discovery_and_search_tools_are_exposed(level):
    tools = names(enabled_tools_for(level))
    assert "list_directory" in tools
    assert "search_directory" in tools
    assert "find_file" in tools
    assert "view_file" in tools


@pytest.mark.parametrize(
    "level",
    [safety.PermissionLevel.STANDARD, safety.PermissionLevel.TRUSTED],
)
def test_editing_tools_are_exposed(level):
    tools = names(enabled_tools_for(level))
    assert {"create_file", "edit_file"} <= tools


@pytest.mark.parametrize(
    "level",
    [safety.PermissionLevel.STANDARD, safety.PermissionLevel.TRUSTED],
)
def test_terminal_is_available_for_testing_work(level):
    assert "run_command" in names(enabled_tools_for(level))


def test_read_only_cannot_write_or_run_commands():
    tools = names(enabled_tools_for(safety.PermissionLevel.READ_ONLY))
    assert {"list_directory", "search_directory", "view_file"} <= tools
    assert not ({"create_file", "edit_file", "run_command"} & tools)


def test_no_irrelevant_tools_are_exposed():
    tools = names(enabled_tools_for(safety.PermissionLevel.STANDARD))
    for unwanted in ("generate_image", "search_web", "read_url_content", "invoke_subagent"):
        assert unwanted not in tools


def worker_for(tmp_path):
    from agent import AgentWorker
    from config import Settings

    settings = Settings()
    settings.logs_dir = tmp_path
    settings.backups_dir = tmp_path / "backups"
    settings.conversations_dir = tmp_path / "conv"
    settings.active_model_file = tmp_path / "active.txt"
    settings.ensure_dirs()
    return AgentWorker(settings)


def policy_map(rules):
    """tool name -> set of decisions requested for it."""
    return {rule.tool: rule.decision for rule in rules}


def test_standard_asks_before_risky_commands_but_does_not_deny_them(tmp_path):
    from agent import AgentSettings
    from google.antigravity.hooks import policy

    worker = worker_for(tmp_path)
    settings = AgentSettings(
        model="test",
        workspace=tmp_path,
        permission=safety.PermissionLevel.STANDARD,
    )
    decisions = policy_map(worker.build_policies(settings))
    assert "run_command" in decisions
    assert decisions["run_command"] is policy.Decision.ASK_USER


def test_trusted_also_asks_at_policy_level(tmp_path):
    """Trusted skips the *prompt* inside the handler, not the policy rule."""
    from agent import AgentSettings
    from google.antigravity.hooks import policy

    worker = worker_for(tmp_path)
    settings = AgentSettings(
        model="test",
        workspace=tmp_path,
        permission=safety.PermissionLevel.TRUSTED,
    )
    decisions = policy_map(worker.build_policies(settings))
    assert decisions["run_command"] is policy.Decision.ASK_USER
    assert decisions["*"] is policy.Decision.APPROVE


def test_read_only_denies_everything_by_default(tmp_path):
    from agent import AgentSettings
    from google.antigravity.hooks import policy

    worker = worker_for(tmp_path)
    settings = AgentSettings(
        model="test",
        workspace=tmp_path,
        permission=safety.PermissionLevel.READ_ONLY,
    )
    decisions = policy_map(worker.build_policies(settings))
    assert decisions["*"] is policy.Decision.DENY
    assert decisions["view_file"] is policy.Decision.APPROVE
    assert "run_command" not in {t for t, d in decisions.items() if d is policy.Decision.APPROVE}


def test_approval_brokers_do_not_share_decisions():
    from agent import ApprovalBroker

    first, second = ApprovalBroker(), ApprovalBroker()
    assert first._decisions is not second._decisions


def test_lightweight_preset_preserves_the_coding_toolset():
    """The real guard: build the config the agent uses and inspect the result."""
    from google.antigravity import LocalOpenAIAgentConfig, types

    config = LocalOpenAIAgentConfig(
        model="qwen2.5-coder:3b",
        base_url="http://127.0.0.1:11435/v1",
        capabilities=types.CapabilitiesConfig(
            enabled_tools=enabled_tools_for(safety.PermissionLevel.STANDARD)
        ),
    ).lightweight()

    exposed = {str(tool) for tool in config.capabilities.enabled_tools}
    assert "list_directory" in exposed, "lightweight() dropped directory listing"
    assert "search_directory" in exposed, "lightweight() dropped search"
    assert "find_file" in exposed
    assert "run_command" in exposed
    assert {"view_file", "create_file", "edit_file"} <= exposed


def _tool_call(name, args):
    from google.antigravity import types

    return types.ToolCall(name=name, args=args)


def run_hook(worker, count, name="find_file", args=None):
    """Run the pre-tool hook `count` times with the same call."""
    import asyncio

    hook = worker._make_hooks()[0]
    call = _tool_call(name, args or {"SearchDirectory": "C:/proj/pkg", "Pattern": "test_*.py"})

    async def go():
        return [await hook.run(None, call) for _ in range(count)]

    return asyncio.run(go())


def test_identical_repeated_calls_are_blocked(tmp_path):
    from agent import MAX_IDENTICAL_CALLS

    worker = worker_for(tmp_path)
    results = run_hook(worker, MAX_IDENTICAL_CALLS + 2)

    assert all(r.allow for r in results[:MAX_IDENTICAL_CALLS])
    assert not results[MAX_IDENTICAL_CALLS].allow
    assert "already made this exact call" in (results[MAX_IDENTICAL_CALLS].message or "")


def test_different_arguments_are_not_blocked(tmp_path):
    from agent import MAX_IDENTICAL_CALLS

    worker = worker_for(tmp_path)
    # Use up the allowance for one signature...
    first = run_hook(worker, MAX_IDENTICAL_CALLS, args={"SearchDirectory": "C:/proj", "Pattern": "test_*.py"})
    # ...a different signature must start with a fresh allowance.
    second = run_hook(worker, 1, args={"SearchDirectory": "C:/proj", "Pattern": "*.py"})

    assert all(r.allow for r in first)
    assert second[0].allow


def test_loop_counter_is_reset_per_turn(tmp_path):
    from agent import AgentSettings, MAX_IDENTICAL_CALLS

    worker = worker_for(tmp_path)
    run_hook(worker, MAX_IDENTICAL_CALLS)  # exhaust the allowance
    worker.chat_stream("noop", AgentSettings(
        model="test",
        workspace=tmp_path,
        permission=safety.PermissionLevel.STANDARD,
    ))
    # chat_stream clears the counters at the start of a turn
    assert worker._call_counts == {}
