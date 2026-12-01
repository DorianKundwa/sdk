"""Tests for the Ollama <-> OpenAI tool-call bridge."""

import json

import pytest

from ollama_bridge import parse_tool_calls, strip_tool_text

ALLOWED = {"view_file", "create_file", "run_command"}


def test_parses_bare_json_call():
    text = '{"name": "view_file", "arguments": {"AbsolutePath": "src/app.py"}}'
    calls = parse_tool_calls(text, ALLOWED)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "view_file"
    assert json.loads(calls[0]["function"]["arguments"])["AbsolutePath"] == "src/app.py"


def test_parses_markdown_fenced_call():
    text = '```json\n{"name": "run_command", "arguments": {"CommandLine": "pytest -q"}}\n```'
    calls = parse_tool_calls(text, ALLOWED)
    assert calls and calls[0]["function"]["name"] == "run_command"


def test_parses_multiple_calls_in_order():
    text = (
        '{"name": "view_file", "arguments": {"AbsolutePath": "a.py"}}\n'
        '{"name": "run_command", "arguments": {"CommandLine": "pytest"}}'
    )
    calls = parse_tool_calls(text, ALLOWED)
    assert [c["function"]["name"] for c in calls] == ["view_file", "run_command"]


def test_ignores_unknown_tool_names():
    text = '{"name": "delete_everything", "arguments": {}}'
    assert parse_tool_calls(text, ALLOWED) == []


def test_ignores_plain_json_data():
    text = 'The config is {"port": 8080, "debug": true}'
    assert parse_tool_calls(text, ALLOWED) == []


def test_parses_openai_style_tool_calls_block():
    text = '{"tool_calls": [{"function": {"name": "view_file", "arguments": {"AbsolutePath": "b.py"}}}]}'
    calls = parse_tool_calls(text, ALLOWED)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "view_file"


def test_arguments_as_json_string_are_decoded():
    text = '{"name": "view_file", "arguments": "{\\"AbsolutePath\\": \\"c.py\\"}"}'
    calls = parse_tool_calls(text, ALLOWED)
    assert json.loads(calls[0]["function"]["arguments"]) == {"AbsolutePath": "c.py"}


def test_strip_removes_only_tool_json():
    text = 'Here you go.\n{"name": "view_file", "arguments": {"AbsolutePath": "a.py"}}\nDone.'
    cleaned = strip_tool_text(text, ALLOWED)
    assert "view_file" not in cleaned
    assert "Here you go." in cleaned


def test_strip_keeps_regular_prose():
    text = "The function returns the sum of two numbers."
    assert strip_tool_text(text, ALLOWED) == text


@pytest.mark.parametrize("bad", ["", "{}", "[1,2,3]", "not json at all"])
def test_malformed_input_is_safe(bad):
    assert parse_tool_calls(bad, ALLOWED) == []
