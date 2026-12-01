"""Tests for the deterministic verification gate.

These cover the judgement rules end to end using the real outputs recorded in
``logs/activity.jsonl`` from actual pytest runs on this machine.
"""

import time

import pytest

from verification import (
    ChangeKind,
    CheckKind,
    TaskStatus,
    VerificationTracker,
    classify_check,
    is_test_path,
    language_for,
    parse_outcome,
)

# Real output shapes captured from live runs.
PYTEST_PASS = ".\r\n1 passed in 0.02s\r\n"
PYTEST_FAIL = (
    "F                                                                        [100%]\r\n"
    "================================== FAILURES ===================================\r\n"
    "E       assert 120.0 == 115\r\n"
    "=========================== short test summary info ===========================\r\n"
    "FAILED test_tax.py::test_total_includes_vat - assert 120.0 == 115\r\n"
    "1 failed in 4.27s\r\n"
)
PYTEST_NO_TESTS = "no tests ran in 0.03s\r\n"


# -- classification ---------------------------------------------------------
@pytest.mark.parametrize(
    "command,kind,language",
    [
        ("python -m pytest -q", CheckKind.TESTS, "python"),
        ("pytest tests/test_tax.py", CheckKind.TESTS, "python"),
        ("npm test", CheckKind.TESTS, "node"),
        ("npx jest --silent", CheckKind.TESTS, "node"),
        ("flutter test", CheckKind.TESTS, "dart"),
        ("cargo test", CheckKind.TESTS, "rust"),
        ("python -m mypy src", CheckKind.TYPECHECK, "python"),
        ("ruff check .", CheckKind.LINT, "python"),
        ("python -m py_compile app.py", CheckKind.SYNTAX, ""),
    ],
)
def test_classify_check(command, kind, language):
    spec = classify_check(command)
    assert spec.kind is kind
    assert spec.language == language


@pytest.mark.parametrize(
    "command",
    ["python app.py", "dir", "git status", "pip list", "echo hi", "ls"],
)
def test_non_verifying_commands_are_not_checks(command):
    assert classify_check(command).kind is CheckKind.NONE


def test_syntax_check_records_its_named_file():
    spec = classify_check('python -m py_compile "billing/tax.py"')
    assert spec.kind is CheckKind.SYNTAX
    assert any(t.endswith("billing/tax.py") for t in spec.targets)


# -- outcome parsing --------------------------------------------------------
def test_parse_passing_pytest():
    outcome = parse_outcome(classify_check("pytest"), PYTEST_PASS)
    assert outcome.ok is True
    assert outcome.ran_tests == 1


def test_parse_failing_pytest():
    outcome = parse_outcome(classify_check("pytest"), PYTEST_FAIL)
    assert outcome.ok is False
    assert outcome.ran_tests == 1


def test_pytest_with_no_tests_proves_nothing():
    outcome = parse_outcome(classify_check("pytest"), PYTEST_NO_TESTS)
    assert outcome.ok is None


def test_unrecognisable_output_proves_nothing():
    assert parse_outcome(classify_check("pytest"), "whatever happened").ok is None


def test_tool_error_is_a_failure():
    outcome = parse_outcome(classify_check("pytest"), "", error="tool crashed")
    assert outcome.ok is False


def test_jest_summary_is_parsed():
    output = "\n  Tests:       2 failed, 3 passed, 5 total\n"
    outcome = parse_outcome(classify_check("npm test"), output)
    assert outcome.ok is False
    assert outcome.ran_tests == 5


def test_language_and_test_detection():
    assert language_for("billing/tax.py") == "python"
    assert language_for("web/app.js") == "node"
    assert language_for("README.md") == "text"
    assert is_test_path("tests/test_tax.py")
    assert is_test_path("src/foo.test.ts")
    assert not is_test_path("billing/tax.py")


# -- judgement rules --------------------------------------------------------
def tracker(tmp_path):
    return VerificationTracker(tmp_path)


def test_no_changes_is_not_verified(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    assert gate.evaluate().status is TaskStatus.NO_CHANGES


def test_change_without_any_check_is_unverified(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("billing/tax.py", ChangeKind.EDITED)
    evaluation = gate.evaluate()
    assert evaluation.status is TaskStatus.UNVERIFIED
    assert evaluation.uncovered[0].path == "billing/tax.py"
    assert not evaluation.claim_allowed


def test_change_then_passing_test_is_verified(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("billing/tax.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python -m pytest -q", PYTEST_PASS)
    assert gate.evaluate().status is TaskStatus.VERIFIED


def test_failing_test_marks_task_failed(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("billing/tax.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python -m pytest -q", PYTEST_FAIL)
    evaluation = gate.evaluate()
    assert evaluation.status is TaskStatus.FAILED
    assert "pytest" in evaluation.failed_check.command


def test_test_run_before_the_change_does_not_count(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_command("python -m pytest -q", PYTEST_PASS)
    time.sleep(0.001)
    gate.record_change("billing/tax.py", ChangeKind.EDITED)
    assert gate.evaluate().status is TaskStatus.UNVERIFIED


def test_python_suite_does_not_cover_javascript(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("web/app.js", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python -m pytest -q", PYTEST_PASS)
    evaluation = gate.evaluate()
    assert evaluation.status is TaskStatus.UNVERIFIED
    assert "not covered" in evaluation.reasons[0]


def test_syntax_check_covers_only_its_own_file(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("billing/tax.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python -m py_compile billing/tax.py", "")
    assert gate.evaluate().status is TaskStatus.VERIFIED

    gate.record_change("billing/other.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python -m py_compile billing/tax.py", "")
    # The second change is still uncovered by the syntax check on the first file.
    assert gate.evaluate().status is TaskStatus.UNVERIFIED


def test_generic_command_never_verifies(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("python app.py", "server started on :8000")
    assert gate.evaluate().status is TaskStatus.UNVERIFIED


def test_failure_after_success_is_still_a_failure(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("pytest", PYTEST_PASS)
    time.sleep(0.001)
    gate.record_command("pytest", PYTEST_FAIL)
    assert gate.evaluate().status is TaskStatus.FAILED


def test_repeated_edits_collapse_to_one_change(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.CREATED)
    gate.record_change("app.py", ChangeKind.EDITED)
    gate.record_change("app.py", ChangeKind.EDITED)
    assert len(gate.changes) == 1
    assert gate.changes[0].kind is ChangeKind.CREATED


def test_deleted_file_is_recorded_as_deleted(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("old.py", ChangeKind.EDITED)
    gate.record_change("old.py", ChangeKind.DELETED)
    assert gate.changes[0].kind is ChangeKind.DELETED


def test_absolute_paths_are_stored_relative(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change(tmp_path / "pkg" / "tax.py", ChangeKind.EDITED)
    assert gate.changes[0].path == "pkg/tax.py"


def test_note_explains_unverified_work(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.EDITED)
    note = gate.evaluate().note()
    assert "UNVERIFIED" in note
    assert "app.py" in note


def test_verified_task_has_no_note(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("pytest", PYTEST_PASS)
    assert gate.evaluate().note() == ""


def test_leaving_a_dict_for_a_failing_suite_is_reported(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path)
    gate.record_change("app.py", ChangeKind.EDITED)
    time.sleep(0.001)
    gate.record_command("pytest", PYTEST_PASS)
    time.sleep(0.001)
    gate.record_change("app.py", ChangeKind.EDITED)
    evaluation = gate.evaluate()
    assert evaluation.status is TaskStatus.UNVERIFIED
    assert evaluation.uncovered[0].path == "app.py"


def test_summary_is_json_ready(tmp_path):
    gate = tracker(tmp_path)
    gate.start_task(tmp_path, task_id="t1")
    gate.record_change("app.py", ChangeKind.EDITED)
    data = gate.summary()
    assert data["task_id"] == "t1"
    assert data["status"] == "unverified"
    assert data["changes"][0]["path"] == "app.py"
    assert data["claim_allowed"] is False
