"""Headless Agent adapters for S6 evals and qsf-bench (DESIGN.md §15.3).

Adapters are ONLY used during eval/bench, never during SKILL generation (ADR-02).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qsf.runtime_eval import compute_staging_sha256, sha256_bytes

_VALID_LOAD_EVENTS = frozenset({"skill_loaded", "skill_load", "load_skill", "skill_activated"})
_POSITIVE_LOAD_STATUSES = frozenset({"ok", "loaded", "success"})


@dataclass(frozen=True)
class AgentResult:
    agent: str
    exit_code: int
    transcript: str
    duration_s: float
    usage: Dict[str, Any]
    skill_evidence: Dict[str, Any] = field(default_factory=dict)


def make_verified_skill_load_event(skill_dir: Path) -> Dict[str, Any]:
    """Construct a verifiable host skill-load event with resolved path and content digests."""
    sdir = skill_dir.resolve()
    sfile = sdir / "SKILL.md"
    return {
        "event": "skill_loaded",
        "status": "ok",
        "skill_name": sdir.name,
        "path": str(sfile.resolve()),
        "skill_md_sha256": sha256_bytes(sfile.read_bytes()),
        "skill_sha256": compute_staging_sha256(sdir),
    }


def _extract_structured_load_events(transcript: str) -> List[Dict[str, Any]]:
    """Extract ONLY structured host JSON skill-load event objects (NEVER regex-match freeform text/paths)."""
    events: List[Dict[str, Any]] = []
    if not transcript:
        return events
    for line in transcript.splitlines():
        s = line.strip()
        if not (s.startswith("{") and s.endswith("}")):
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        ev_type = str(obj.get("event") or obj.get("type") or "").lower()
        if ev_type in _VALID_LOAD_EVENTS:
            events.append(obj)
    return events


def _verify_host_load_events(
    cwd: Path,
    skill_dirs: Sequence[Path],
    raw_events: Sequence[Any],
) -> Tuple[List[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Verify host skill-load events against installed artifact path AND content digest.

    Rejects:
    - bare skill-name strings without path & digest,
    - events with missing/non-positive status (e.g. 'failed', 'error', 'denied'),
    - events whose resolved path does not match the installed skill directory or its SKILL.md,
    - events lacking a content digest or whose digest mismatches the installed artifact.
    """
    expected: Dict[str, Dict[str, Any]] = {}
    for sdir in skill_dirs:
        sfile = sdir / "SKILL.md"
        if not sfile.is_file():
            continue
        expected[sdir.name] = {
            "dir_real": sdir.resolve(),
            "md_real": sfile.resolve(),
            "md_sha": sha256_bytes(sfile.read_bytes()),
            "bundle_sha": compute_staging_sha256(sdir),
        }

    verified_names: List[str] = []
    verified_events: List[Dict[str, Any]] = []
    rejected_events: List[Dict[str, Any]] = []

    for ev in raw_events:
        if not isinstance(ev, dict):
            rejected_events.append({"event": ev, "reason": "non_structured_event"})
            continue
        ev_type = str(ev.get("event") or ev.get("type") or "skill_loaded").lower()
        if ev_type not in _VALID_LOAD_EVENTS:
            rejected_events.append({"event": ev, "reason": f"unexpected_event_type:{ev_type}"})
            continue
        ev_status = str(ev.get("status") or "").strip().lower()
        if ev_status not in _POSITIVE_LOAD_STATUSES:
            rejected_events.append({"event": ev, "reason": f"non_positive_status:{ev_status or 'missing'}"})
            continue
        ev_name = ev.get("skill_name") or ev.get("skill") or ev.get("name")
        if not isinstance(ev_name, str) or ev_name not in expected:
            rejected_events.append({"event": ev, "reason": f"unknown_skill_name:{ev_name!r}"})
            continue

        raw_path = ev.get("path") or ev.get("skill_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            rejected_events.append({"event": ev, "reason": "missing_path"})
            continue
        p = Path(raw_path)
        resolved = (cwd / p).resolve() if not p.is_absolute() else p.resolve()
        exp = expected[ev_name]
        if resolved not in (exp["dir_real"], exp["md_real"]):
            rejected_events.append({"event": ev, "reason": f"path_mismatch:{resolved}"})
            continue

        md_sha = ev.get("skill_md_sha256")
        bundle_sha = ev.get("skill_sha256")
        generic_sha = ev.get("sha256")
        if not (md_sha or bundle_sha or generic_sha):
            rejected_events.append({"event": ev, "reason": "missing_digest"})
            continue
        if md_sha is not None and md_sha != exp["md_sha"]:
            rejected_events.append({"event": ev, "reason": "skill_md_sha256_mismatch"})
            continue
        if bundle_sha is not None and bundle_sha != exp["bundle_sha"]:
            rejected_events.append({"event": ev, "reason": "skill_sha256_mismatch"})
            continue
        if generic_sha is not None and generic_sha not in (exp["md_sha"], exp["bundle_sha"]):
            rejected_events.append({"event": ev, "reason": "sha256_mismatch"})
            continue

        if ev_name not in verified_names:
            verified_names.append(ev_name)
        verified_events.append({
            "event": ev_type,
            "status": ev_status,
            "skill_name": ev_name,
            "resolved_path": str(resolved),
            "skill_md_sha256": exp["md_sha"],
            "skill_sha256": exp["bundle_sha"],
        })

    return sorted(verified_names), verified_events, rejected_events


def _collect_skill_evidence(
    cwd: Path,
    skill_dirs: Sequence[Path],
    transcript: str,
    cmd: Sequence[str],
    *,
    host_load_events: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    names = [p.name for p in skill_dirs]
    present = [p.name for p in skill_dirs if (p / "SKILL.md").is_file()]
    combined_events: List[Any] = list(host_load_events or ()) + _extract_structured_load_events(transcript)
    verified_loaded, verified_events, rejected_events = _verify_host_load_events(cwd, skill_dirs, combined_events)
    return {
        "skill_dirs_passed": [str(p) for p in skill_dirs],
        "skill_names_passed": names,
        "skill_files_present": present,
        "command": list(cmd),
        "verified_load_events": verified_events,
        "rejected_load_events": rejected_events,
        "verified_loaded_skills": verified_loaded,
        "reported_loaded_skills": verified_loaded,
    }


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
        return AgentResult(
            agent=self.name,
            exit_code=rc,
            transcript=out,
            duration_s=dur,
            usage={"chars": len(out)},
            skill_evidence=_collect_skill_evidence(cwd, skill_dirs, out, cmd),
        )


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
    """Deterministic offline adapter for CI and harness unit testing.

    Does NOT fabricate skill-load confirmation merely because `SKILL.md` exists on disk or
    because freeform text mentions a path: callers must either set `emit_load_event=True`
    (which reads the actual installed SKILL.md and hashes it) or return structured
    `{"transcript": ..., "loaded_skill_events": [{event, status, skill_name, path, skill_md_sha256}]}`.
    """

    name = "mock"

    def __init__(self, response_fn: Any = None, *, emit_load_event: bool = False) -> None:
        self._response_fn = response_fn
        self._emit_load_event = emit_load_event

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
        raw = self._response_fn(prompt, cwd, skill_dirs) if self._response_fn else f"MOCK_OK: {prompt[:80]}"
        raw_events: List[Any] = []
        if isinstance(raw, dict):
            text = str(raw.get("transcript", ""))
            if isinstance(raw.get("loaded_skill_events"), list):
                raw_events.extend(raw["loaded_skill_events"])
            if isinstance(raw.get("loaded_skills"), list):
                # Bare names are passed through verbatim so `_verify_host_load_events` rejects unverified strings
                raw_events.extend(raw["loaded_skills"])
        else:
            text = str(raw)
        if self._emit_load_event and not raw_events:
            raw_events = [make_verified_skill_load_event(p) for p in skill_dirs if (p / "SKILL.md").is_file()]
        return AgentResult(
            agent="mock",
            exit_code=0,
            transcript=text,
            duration_s=0.01,
            usage={"tokens": len(text.split())},
            skill_evidence=_collect_skill_evidence(
                cwd, skill_dirs, text, ["mock"], host_load_events=raw_events
            ),
        )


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
