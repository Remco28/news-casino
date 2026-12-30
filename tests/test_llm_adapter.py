"""Unit tests for hardened CLI LLM adapters."""

import json
import subprocess

import pytest

from pipeline.llm_adapter import ClaudeCLIProvider, CodexCLIProvider, LLMAuthError, LLMError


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
