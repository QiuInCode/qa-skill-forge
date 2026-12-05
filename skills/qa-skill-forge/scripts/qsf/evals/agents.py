"""Headless Agent adapters for S6 evals and qsf-bench (DESIGN.md §15.3).

Adapters are ONLY used during eval/bench, never during SKILL generation (ADR-02).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


@dataclass(frozen=True)
class AgentResult:
    agent: str
    exit_code: int
    transcript: str
    duration_s: float
    usage: Dict[str, Any]


class BaseAgentAdapter:
    name: str = "base"

    def is_available(self) -> bool:
        return False

    def build_command(self, prompt: str, skill_dirs: Sequence[Path]) -> List[str]:
        raise NotImplementedError

    def run(
        self,
        prompt: str,
        cwd: Path,
        skill_dirs: Sequence[Path] = (),
        *,
        timeout_s: int = 300,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> AgentResult:
        cmd = self.build_command(prompt, skill_dirs)
        env = dict(os.environ)
        if env_overrides:
            env.update(env_overrides)
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_s,
            )
            rc = int(proc.returncode)
            out = proc.stdout or ""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            raw = exc.stdout or b""
            out = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        except FileNotFoundError as exc:
            rc = 127
            out = f"agent binary not found: {exc}"
        dur = round(time.monotonic() - t0, 3)
        return AgentResult(agent=self.name, exit_code=rc, transcript=out, duration_s=dur, usage={"chars": len(out)})


class ClaudeAdapter(BaseAgentAdapter):
    name = "claude"

    def is_available(self) -> bool:
        return shutil.which("claude") is not None

    def build_command(self, prompt: str, skill_dirs: Sequence[Path]) -> List[str]:
        return ["claude", "-p", prompt]


class CodexAdapter(BaseAgentAdapter):
    name = "codex"

    def is_available(self) -> bool:
        return shutil.which("codex") is not None

    def build_command(self, prompt: str, skill_dirs: Sequence[Path]) -> List[str]:
        return ["codex", "exec", prompt]


class GeminiAdapter(BaseAgentAdapter):
    name = "gemini"

    def is_available(self) -> bool:
        return shutil.which("gemini") is not None

    def build_command(self, prompt: str, skill_dirs: Sequence[Path]) -> List[str]:
        return ["gemini", "-p", prompt]


class MockAgentAdapter(BaseAgentAdapter):
    """Deterministic offline adapter for CI and harness unit testing."""

    name = "mock"

    def __init__(self, response_fn: Any = None) -> None:
        self._response_fn = response_fn

    def is_available(self) -> bool:
        return True

    def run(
        self,
        prompt: str,
        cwd: Path,
        skill_dirs: Sequence[Path] = (),
        *,
        timeout_s: int = 300,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> AgentResult:
        text = self._response_fn(prompt, cwd, skill_dirs) if self._response_fn else f"MOCK_OK: {prompt[:80]}"
        return AgentResult(agent="mock", exit_code=0, transcript=text, duration_s=0.01, usage={"tokens": len(text.split())})


def get_adapter(name: str) -> BaseAgentAdapter:
    mapping = {
        "claude": ClaudeAdapter,
        "codex": CodexAdapter,
        "gemini": GeminiAdapter,
        "mock": MockAgentAdapter,
    }
    cls = mapping.get(name.lower())
    if cls is None:
        raise ValueError(f"unknown headless agent adapter: {name!r}")
    return cls()
