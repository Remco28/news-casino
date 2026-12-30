"""Swappable hardened CLI LLM adapter (Claude CLI default, gated Codex CLI, Mock)."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Any, Protocol


class LLMError(RuntimeError):
    """Base error for LLM invocation failures."""


class LLMAuthError(LLMError):
    """Authentication or subscription failure — should trip circuit breaker immediately."""


class LLMProvider(Protocol):
    name: str

    def call_json(
        self,
        prompt: str,
        *,
        model_tier: str,
        json_schema: dict[str, Any],
        timeout_sec: int = 90,
    ) -> dict[str, Any]:
        ...


def _minimal_env() -> dict[str, str]:
    """Pass only minimal environment variables needed for CLI execution & auth."""
    keep = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")
    env = {k: v for k, v in os.environ.items() if k in keep and v}
    env.setdefault("LC_ALL", "C.UTF-8")
    return env


def _run_isolated_subprocess(
    cmd: list[str],
    *,
    stdin_text: str,
    cwd: str,
    timeout_sec: int,
    worker_user: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run subprocess in its own process group so timeouts kill the whole tree."""
    full_cmd = cmd
    if worker_user:
        # Delegate execution to dedicated unprivileged Unix user (e.g. nc-llm)
        # configured in sudoers with NOPASSWD for only the CLI binary.
        full_cmd = ["sudo", "-n", "-u", worker_user, "--", *cmd]

    proc = subprocess.Popen(
        full_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_minimal_env(),
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        raise LLMError(f"LLM subprocess timed out after {timeout_sec}s") from exc

    return subprocess.CompletedProcess(full_cmd, proc.returncode, stdout, stderr)


def _looks_like_auth_error(text: str) -> bool:
    lowered = text.lower()
    markers = (
        "not logged in",
        "authentication",
        "unauthorized",
        "invalid api key",
        "expired",
        "oauth",
        "login required",
        "401",
    )
    return any(m in lowered for m in markers)


@dataclass
class ClaudeCLIProvider:
    binary: str = "claude"
    fast_model: str = "haiku"
    smart_model: str = "sonnet"
    worker_user: str | None = None
    name: str = "claude_cli"

    def build_command(self, *, model_tier: str, json_schema: dict[str, Any]) -> list[str]:
        model = self.fast_model if model_tier == "fast" else self.smart_model
        return [
            self.binary,
            "-p",
            "--tools",
            "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--permission-prompts",
            "none",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(json_schema, separators=(",", ":")),
            "--model",
            model,
        ]

    def call_json(
        self,
        prompt: str,
        *,
        model_tier: str,
        json_schema: dict[str, Any],
        timeout_sec: int = 90,
    ) -> dict[str, Any]:
        cmd = self.build_command(model_tier=model_tier, json_schema=json_schema)
        tmp_dir = tempfile.mkdtemp(prefix="nc-claude-")
        try:
            if self.worker_user:
                # Allow unprivileged worker user (e.g. nc-llm) to chdir into the empty temp dir.
                os.chmod(tmp_dir, 0o755)
            res = _run_isolated_subprocess(
                cmd,
                stdin_text=prompt,
                cwd=tmp_dir,
                timeout_sec=timeout_sec,
                worker_user=self.worker_user,
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or "").strip()[:400]
            if _looks_like_auth_error(err_msg):
                raise LLMAuthError(f"Claude CLI auth failure: {err_msg}")
            raise LLMError(f"Claude CLI exited {res.returncode}: {err_msg}")

        try:
            envelope = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise LLMError(f"Claude CLI returned non-JSON stdout: {res.stdout[:200]}") from exc

        if not isinstance(envelope, dict):
            raise LLMError("Claude CLI JSON envelope is not an object")
        if envelope.get("is_error"):
            err_text = str(envelope.get("result") or envelope.get("error") or "unknown error")
            if _looks_like_auth_error(err_text):
                raise LLMAuthError(f"Claude CLI auth error: {err_text[:300]}")
            raise LLMError(f"Claude CLI returned is_error=true: {err_text[:300]}")

        # Prefer structured_output (verified empirically on Claude Code 2.1.358),
        # fall back to parsing JSON string in result.
        structured = envelope.get("structured_output")
        if isinstance(structured, dict):
            return structured
        raw_result = envelope.get("result")
        if isinstance(raw_result, str):
            try:
                parsed = json.loads(raw_result)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                raise LLMError(f"Claude CLI result field was not valid JSON: {raw_result[:200]}") from exc

        raise LLMError("Claude CLI envelope contained neither structured_output nor JSON result")


@dataclass
class CodexCLIProvider:
    binary: str = "codex"
    fast_model: str = "gpt-6.2-sol"
    smart_model: str = "gpt-6.2-sol"
    worker_user: str | None = None
    enabled_for_untrusted: bool = False
    name: str = "codex_cli"

    def build_command(
        self,
        *,
        model_tier: str,
        empty_cwd: str,
        schema_path: str,
        output_path: str,
    ) -> list[str]:
        model = self.fast_model if model_tier == "fast" else self.smart_model
        return [
            self.binary,
            "exec",
            "-m",
            model,
            "-s",
            "read-only",
            "--web-search",
            "disabled",
            "--no-subagents",
            "--no-read-memories",
            "--ephemeral",
            "--skip-git-repo-check",
            "-C",
            empty_cwd,
            "--output-schema",
            schema_path,
            "-o",
            output_path,
            "-",
        ]

    def call_json(
        self,
        prompt: str,
        *,
        model_tier: str,
        json_schema: dict[str, Any],
        timeout_sec: int = 90,
    ) -> dict[str, Any]:
        if not self.enabled_for_untrusted:
            raise LLMError(
                "codex_cli is disabled for unattended untrusted web text until an isolated worker "
                "boundary passes a canary-file prompt-injection test (set enabled_for_untrusted: true only after)."
            )
        tmp_dir = tempfile.mkdtemp(prefix="nc-codex-")
        empty_cwd = str(pathlib.Path(tmp_dir) / "empty")
        out_dir = pathlib.Path(tmp_dir) / "out"
        os.makedirs(empty_cwd, exist_ok=True)
        out_dir.mkdir(exist_ok=True)
        schema_path = str(pathlib.Path(tmp_dir) / "schema.json")
        output_path = str(out_dir / "output.json")
        try:
            pathlib.Path(schema_path).write_text(json.dumps(json_schema), encoding="utf-8")
            if self.worker_user:
                os.chmod(tmp_dir, 0o755)
                os.chmod(empty_cwd, 0o555)
                os.chmod(schema_path, 0o644)
                os.chmod(out_dir, 0o1777)
            cmd = self.build_command(
                model_tier=model_tier,
                empty_cwd=empty_cwd,
                schema_path=schema_path,
                output_path=output_path,
            )
            res = _run_isolated_subprocess(
                cmd,
                stdin_text=prompt,
                cwd=empty_cwd,
                timeout_sec=timeout_sec,
                worker_user=self.worker_user,
            )
            if res.returncode != 0:
                err_msg = (res.stderr or res.stdout or "").strip()[:400]
                if _looks_like_auth_error(err_msg):
                    raise LLMAuthError(f"Codex CLI auth failure: {err_msg}")
                raise LLMError(f"Codex CLI exited {res.returncode}: {err_msg}")

            out_file = pathlib.Path(output_path)
            if not out_file.exists():
                raise LLMError("Codex CLI did not produce its output file")
            parsed = json.loads(out_file.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise LLMError("Codex CLI output JSON is not an object")
            return parsed
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class MockLLMProvider:
    """Deterministic local provider for unit tests and offline dry runs."""

    name = "mock"

    def call_json(
        self,
        prompt: str,
        *,
        model_tier: str,
        json_schema: dict[str, Any],
        timeout_sec: int = 90,
    ) -> dict[str, Any]:
        if "clusters" in json_schema.get("properties", {}):
            # Extract candidate JSON list after DAILY CANDIDATES: inside the untrusted block
            # so bracketed topic tags like [World] in RECENT_HEADLINES cannot break parsing.
            section = prompt
            marker = "DAILY CANDIDATES:"
            marker_idx = prompt.find(marker)
            if marker_idx != -1:
                section = prompt[marker_idx + len(marker) :]
            closing = re.search(r"</UNTRUSTED_CANDIDATES_[0-9a-fA-F]+>", section)
            if closing:
                section = section[: closing.start()]
            start = section.find("[")
            end = section.rfind("]")
            clusters = []
            if start != -1 and end > start:
                try:
                    cands = json.loads(section[start : end + 1])
                    for idx, c in enumerate(cands[:30], start=1):
                        clusters.append(
                            {
                                "candidate_ids": [c["candidate_id"]],
                                "topic": c.get("topic", "World"),
                                "rank": idx,
                            }
                        )
                except json.JSONDecodeError:
                    pass
            return {"clusters": clusters}

        # Pass 2 synthesis mock (blurb ~210 chars matching SPEC 200-260 target)
        return {
            "topic": "World",
            "headline": "Wire Desk Reports Steady Global Activity",
            "blurb": (
                "Officials confirmed routine administrative developments across regional capitals "
                "on Tuesday following quarterly coordination meetings. Agencies published initial "
                "compliance figures without issuing additional policy guidance."
            ),
            "body": [
                "Officials confirmed routine administrative developments across regional capitals on Tuesday, according to agency statements released after quarterly meetings.",
                "Initial compliance figures were published Tuesday morning. Independent reviewers had not issued additional findings by press time.",
            ],
        }


def build_provider(llm_cfg: dict[str, Any]) -> LLMProvider:
    provider_name = str(llm_cfg.get("provider", "claude_cli"))
    worker_user = llm_cfg.get("worker_user")
    if provider_name == "claude_cli":
        sub = llm_cfg.get("claude_cli", {})
        return ClaudeCLIProvider(
            binary=str(sub.get("binary", "claude")),
            fast_model=str(sub.get("fast_model", "haiku")),
            smart_model=str(sub.get("smart_model", "sonnet")),
            worker_user=worker_user,
        )
    if provider_name == "codex_cli":
        sub = llm_cfg.get("codex_cli", {})
        return CodexCLIProvider(
            binary=str(sub.get("binary", "codex")),
            fast_model=str(sub.get("fast_model", "gpt-6.2-sol")),
            smart_model=str(sub.get("smart_model", "gpt-6.2-sol")),
            worker_user=worker_user,
            enabled_for_untrusted=bool(sub.get("enabled_for_untrusted", False)),
        )
    if provider_name == "mock":
        return MockLLMProvider()
    raise ValueError(f"Unsupported LLM provider: {provider_name!r}")
