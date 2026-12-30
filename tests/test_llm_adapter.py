"""Unit tests for hardened CLI LLM adapters."""

import json
import os
import subprocess

import pytest

from pipeline.llm_adapter import ClaudeCLIProvider, CodexCLIProvider, LLMAuthError, LLMError, MockLLMProvider
from pipeline.schemas import PASS1_JSON_SCHEMA


def test_claude_command_flags_enforce_no_tools_and_no_bare():
    p = ClaudeCLIProvider(fast_model="haiku", smart_model="sonnet")
    cmd = p.build_command(model_tier="smart", json_schema={"type": "object"})
    assert "--tools" in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--no-session-persistence" in cmd
    assert "--permission-prompts" in cmd
    assert "--output-format" in cmd
    assert "--json-schema" in cmd
    assert "--bare" not in cmd
    assert "sonnet" in cmd


def test_claude_worker_user_sets_traversable_temp_dir(monkeypatch):
    seen_mode: dict[str, int] = {}

    def fake_run(cmd, *, stdin_text, cwd, timeout_sec, worker_user=None):
        seen_mode["mode"] = os.stat(cwd).st_mode & 0o777
        seen_mode["worker_user"] = worker_user
        env = json.dumps({"is_error": False, "structured_output": {"ok": True}})
        return subprocess.CompletedProcess(cmd, 0, env, "")

    monkeypatch.setattr("pipeline.llm_adapter._run_isolated_subprocess", fake_run)
    p = ClaudeCLIProvider(worker_user="nc-llm")
    out = p.call_json("hi", model_tier="fast", json_schema={"type": "object"})
    assert out == {"ok": True}
    assert seen_mode["mode"] == 0o755
    assert seen_mode["worker_user"] == "nc-llm"


def test_mock_provider_ignores_brackets_in_recent_headlines():
    prompt = (
        "<UNTRUSTED_CANDIDATES_deadbeef>\n"
        "RECENT HEADLINES:\n- [World] Earlier headline\n\n"
        'DAILY CANDIDATES:\n[{"candidate_id":"C1","topic":"Science","title":"T"}]\n'
        "</UNTRUSTED_CANDIDATES_deadbeef>"
    )
    out = MockLLMProvider().call_json(prompt, model_tier="fast", json_schema=PASS1_JSON_SCHEMA)
    assert out["clusters"] == [{"candidate_ids": ["C1"], "topic": "Science", "rank": 1}]


def test_claude_parses_structured_output_envelope(monkeypatch):
    p = ClaudeCLIProvider()
    envelope = json.dumps({
        "type": "result",
        "is_error": False,
        "result": '{"ok":true}',
        "structured_output": {"ok": True, "headline": "Test"},
    })
    monkeypatch.setattr(
        "pipeline.llm_adapter._run_isolated_subprocess",
        lambda *a, **k: subprocess.CompletedProcess(["claude"], 0, envelope, ""),
    )
    out = p.call_json("hi", model_tier="fast", json_schema={"type": "object"})
    assert out == {"ok": True, "headline": "Test"}


def test_claude_classifies_auth_error(monkeypatch):
    p = ClaudeCLIProvider()
    monkeypatch.setattr(
        "pipeline.llm_adapter._run_isolated_subprocess",
        lambda *a, **k: subprocess.CompletedProcess(["claude"], 1, "", "Error: Not logged in / OAuth token expired"),
    )
    with pytest.raises(LLMAuthError):
        p.call_json("hi", model_tier="fast", json_schema={"type": "object"})


def test_codex_disabled_by_default_for_untrusted_text():
    p = CodexCLIProvider(enabled_for_untrusted=False)
    with pytest.raises(LLMError, match="disabled for unattended untrusted web text"):
        p.call_json("hi", model_tier="fast", json_schema={"type": "object"})
