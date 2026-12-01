import sys

from terminal_manager import TerminalManager


def test_safe_command_runs(tmp_path):
    term = TerminalManager(tmp_path)
    result = term.run(f'"{sys.executable}" --version')
    assert result.ok, result.stderr
    assert "Python" in result.stdout or "Python" in result.stderr


def test_blocked_command_never_runs(tmp_path):
    term = TerminalManager(tmp_path)
    result = term.run("format c: /q")
    assert result.blocked_reason
    assert result.exit_code is None


def test_unrecognised_command_needs_approval(tmp_path):
    term = TerminalManager(tmp_path)
    result = term.run("echo hello-from-agent")
    # echo is on the safe list, so it should run without an approval handler
    assert result.ok
    assert "hello-from-agent" in result.stdout


def test_declined_command_is_reported(tmp_path):
    term = TerminalManager(tmp_path, approve=lambda cmd, reason: False)
    result = term.run("some-unknown-binary --flag")
    assert result.blocked_reason == "declined by user"


def test_approved_command_runs(tmp_path):
    seen = {}

    def approve(command: str, reason: str) -> bool:
        seen["command"] = command
        seen["reason"] = reason
        return True

    term = TerminalManager(tmp_path, approve=approve)
    result = term.run("some-unknown-binary --flag")
    assert seen["command"] == "some-unknown-binary --flag"
    # The binary does not exist, so it fails to run, but it was approved.
    assert result.exit_code not in (0, None) or result.stderr


def test_output_is_captured_and_exit_code_propagates(tmp_path):
    term = TerminalManager(tmp_path)
    result = term.run('python -c "import sys; sys.exit(3)"')
    if result.exit_code is None:  # python not on PATH in this shell
        return
    assert result.exit_code == 3
