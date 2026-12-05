"""Evidence anchor parsing and verification against a target repository."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LINE_RANGE_RE = re.compile(r"^L(\d+)(?:-L(\d+))?$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_JSON_PATH_SEG_RE = re.compile(r"\.([a-zA-Z0-9_-]+)|\[(\d+)\]")


@dataclass(frozen=True)
class AnchorResult:
    ok: bool
    message: str
    resolved_path: str | None = None


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _check_quote_similarity(quote: str, actual_snippet: str, threshold: float = 0.8) -> tuple[bool, float]:
    q = _normalize_ws(quote)
    a = _normalize_ws(actual_snippet)
    if not q:
        return True, 1.0
    if q in a:
        return True, 1.0
    ratio = difflib.SequenceMatcher(None, q, a).ratio()
    return ratio >= threshold, ratio


def _safe_repo_path(repo_root: Path, rel_path: str) -> Path | None:
    if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
        return None
    full = (repo_root / rel_path).resolve()
    try:
        full.relative_to(repo_root.resolve())
    except ValueError:
        return None
    return full


def _resolve_json_path(data: Any, expr: str) -> tuple[bool, Any]:
    if expr == "$":
        return True, data
    if not expr.startswith("$"):
        return False, None
    pos = 1
    cur = data
    while pos < len(expr):
        m = _JSON_PATH_SEG_RE.match(expr, pos)
        if not m:
            return False, None
        key, idx = m.group(1), m.group(2)
        if key is not None:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return False, None
        else:
            i = int(idx)
            if isinstance(cur, list) and 0 <= i < len(cur):
                cur = cur[i]
            else:
                return False, None
        pos = m.end()
    return True, cur


def verify_evidence(
    evidence: dict[str, Any],
    repo_root: Path,
    kb_root: Path | None = None,
    qsf_dir: Path | None = None,
) -> AnchorResult:
    """Verify a single Evidence dict ({kind, ref, quote?, at?}) against disk."""
    kind = evidence.get("kind")
    ref = evidence.get("ref", "")
    quote = evidence.get("quote")

    if not isinstance(kind, str) or not isinstance(ref, str) or not ref:
        return AnchorResult(False, "evidence must have non-empty string 'kind' and 'ref'")

    if kind == "code":
        if "#" not in ref:
            return AnchorResult(False, f"code anchor must have format path#Lstart-Lend: {ref}")
        rel_path, frag = ref.split("#", 1)
        m = _LINE_RANGE_RE.match(frag)
        if not m:
            return AnchorResult(False, f"invalid code line range '{frag}' in {ref}")
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        if start < 1 or end < start:
            return AnchorResult(False, f"invalid line bounds L{start}-L{end} in {ref}")
        full = _safe_repo_path(repo_root, rel_path)
        if full is None or not full.is_file():
            return AnchorResult(False, f"code file not found: {rel_path}")
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        if end > len(lines):
            return AnchorResult(False, f"line range L{start}-L{end} exceeds file length {len(lines)} in {rel_path}")
        if quote:
            snippet = "\n".join(lines[start - 1 : end])
            ok, ratio = _check_quote_similarity(quote, snippet)
            if not ok:
                return AnchorResult(
                    False, f"quote mismatch in {ref} (similarity {ratio:.2f} < 0.80)"
                )
        return AnchorResult(True, "ok", rel_path)

    if kind == "doc":
        rel_path, frag = ref.split("#", 1) if "#" in ref else (ref, "")
        full = _safe_repo_path(repo_root, rel_path)
        if full is None or not full.is_file():
            return AnchorResult(False, f"doc file not found: {rel_path}")
        text = full.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        if frag:
            m = _LINE_RANGE_RE.match(frag)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else start
                if start < 1 or end < start or end > len(lines):
                    return AnchorResult(False, f"doc line range L{start}-L{end} out of bounds in {rel_path}")
                snippet = "\n".join(lines[start - 1 : end])
            else:
                heading_idx = None
                target = _normalize_ws(frag).lower()
                for idx, line in enumerate(lines):
                    hm = _HEADING_RE.match(line)
                    if hm and target in _normalize_ws(hm.group(2)).lower():
                        heading_idx = idx
                        break
                if heading_idx is None:
                    return AnchorResult(False, f"doc heading '{frag}' not found in {rel_path}")
                snippet = "\n".join(lines[heading_idx : min(len(lines), heading_idx + 40)])
        else:
            snippet = text
        if quote:
            ok, ratio = _check_quote_similarity(quote, snippet)
            if not ok:
                return AnchorResult(False, f"doc quote mismatch in {ref} (similarity {ratio:.2f} < 0.80)")
        return AnchorResult(True, "ok", rel_path)

    if kind == "config":
        if "#" not in ref:
            return AnchorResult(False, f"config anchor must have format path#Lx-Ly or path#$.json.path: {ref}")
        rel_path, frag = ref.split("#", 1)
        full = _safe_repo_path(repo_root, rel_path)
        if full is None or not full.is_file():
            return AnchorResult(False, f"config file not found: {rel_path}")
        text = full.read_text(encoding="utf-8", errors="replace")
        if frag.startswith("$"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                return AnchorResult(False, f"config file is not valid JSON for JSONPath {ref}: {exc}")
            found, val = _resolve_json_path(parsed, frag)
            if not found:
                return AnchorResult(False, f"JSONPath '{frag}' not found in {rel_path}")
            if quote:
                val_str = json.dumps(val, ensure_ascii=False)
                ok, ratio = _check_quote_similarity(quote, val_str)
                if not ok:
                    return AnchorResult(False, f"config quote mismatch in {ref} (similarity {ratio:.2f} < 0.80)")
            return AnchorResult(True, "ok", rel_path)
        m = _LINE_RANGE_RE.match(frag)
        if not m:
            return AnchorResult(False, f"invalid config fragment '{frag}' in {ref}")
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        lines = text.splitlines()
        if start < 1 or end < start or end > len(lines):
            return AnchorResult(False, f"config line range L{start}-L{end} out of bounds in {rel_path}")
        if quote:
            snippet = "\n".join(lines[start - 1 : end])
            ok, ratio = _check_quote_similarity(quote, snippet)
            if not ok:
                return AnchorResult(False, f"config quote mismatch in {ref} (similarity {ratio:.2f} < 0.80)")
        return AnchorResult(True, "ok", rel_path)

    if kind == "default":
        if not ref.startswith("kb:"):
            return AnchorResult(False, f"default anchor must start with 'kb:': {ref}")
        if kb_root is not None:
            kb_part = ref[3:].split("#", 1)[0]
            candidates = [kb_root / kb_part, kb_root / f"{kb_part}.toml", kb_root / f"{kb_part}.md"]
            if not any(c.is_file() for c in candidates):
                return AnchorResult(False, f"KB entry not found for default anchor: {ref}")
        return AnchorResult(True, "ok", None)

    if kind in ("run", "observe", "human"):
        if qsf_dir is not None:
            if kind == "human":
                ans_file = qsf_dir / "h1-answers.json"
                if not ans_file.is_file():
                    return AnchorResult(False, f"human anchor {ref} requires {ans_file}")
                q_id = ref.split("#", 1)[1] if "#" in ref else ref
                ans = json.loads(ans_file.read_text(encoding="utf-8"))
                if q_id not in ans:
                    return AnchorResult(False, f"human answer '{q_id}' not found in h1-answers.json")
            elif kind == "observe":
                obs_path = _safe_repo_path(qsf_dir, ref)
                if obs_path is None or not obs_path.is_file():
                    return AnchorResult(False, f"observe artifact not found: {ref}")
            elif kind == "run":
                run_base = ref.split("#", 1)[0]
                candidates = [qsf_dir / run_base, qsf_dir / f"{run_base}.json", qsf_dir / run_base / "run.json"]
                if not any(c.exists() for c in candidates):
                    return AnchorResult(False, f"run record not found: {ref}")
        return AnchorResult(True, "ok", None)

    return AnchorResult(False, f"unknown evidence kind: {kind}")
