#!/usr/bin/env python3
"""qa-skill-forge single-file runtime (Python >= 3.8, stdlib only, DESIGN.md §10 & §13.1).

Self-locates SKILL directory via __file__ and target repo root via `git rev-parse --show-toplevel`.
Clean-clone self-sufficient: derives all scoring, P0 checks, Cov_d, and ResidualRisk solely from
bundled `assets/policy.json`, `assets/universe.json`, `assets/index.json`, `assets/test-bindings.json`,
and `manifest.json` without requiring `.qsf/profile.json` or `.qsf/plan.json`.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

__rt_version__ = "0.1.0"

_LINE_RANGE_RE = re.compile(r"^(.+)#L(\d+)(?:-L(\d+))?$")
_ENV_PREFIX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)\s+(.*)$")
_NPM_RUN_RE = re.compile(r"^(?:npm|pnpm|yarn)\s+(?:run\s+)?([A-Za-z0-9_:-]+)(?:\s+--\s+(.*))?$")
_MAKE_RE = re.compile(r"^make\s+([A-Za-z0-9_.-]+)$")
_STRONG_LEVELS = frozenset({"O2", "O3", "O4", "O5"})
_IGNORED_PARTS = frozenset({".git", "node_modules", ".qsf", "__pycache__", ".venv"})

SAFE_ENV_ALLOWLIST = frozenset({
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "CI",
    "NODE_ENV",
    "PYTHONPATH",
    "VIRTUAL_ENV",
    "JAVA_HOME",
    "ANDROID_HOME",
    "ANDROID_SDK_ROOT",
    "DEVELOPER_DIR",
    "XDG_CACHE_HOME",
})
_SAFE_ENV_KEYS = SAFE_ENV_ALLOWLIST

# Canonical rule specs: mirrored identically from `qsf/safety.py` (verified by tools/sync_skill.py & tests)
DESTRUCTIVE_RULE_SPECS: Tuple[Tuple[str, str, bool], ...] = (
    ("rm -rf", r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r|\brm\s+-rf\b", False),
    ("git clean", r"\bgit\s+clean\b", False),
    ("git reset --hard", r"\bgit\s+reset\s+--hard\b", False),
    ("git push", r"\bgit\s+push\b", False),
    ("git tag", r"\bgit\s+tag\b", False),
    ("simctl erase", r"\bsimctl\s+erase\b", False),
    ("adb uninstall", r"\badb\s+(?:-s\s+\S+\s+)?uninstall\b", False),
    ("pm clear", r"\bpm\s+clear\b", False),
    ("db drop/reset", r"\b(?:drop\s+database|drop\s+table|db:reset|db:drop|prisma\s+migrate\s+reset)\b", True),
    ("deploy/publish/release", r"\b(?:npm|yarn|pnpm)\s+publish\b|\bfastlane\s+deliver\b|\btwine\s+upload\b|\bgh\s+release\s+create\b|\bterraform\s+destroy\b|\bvercel\s+--prod\b", False),
    ("prod url mutation", r"\bcurl\b.*(?<!\S)(?:-X\s*(?:POST|PUT|DELETE|PATCH)|--data(?:-[a-z]+)?)(?=\s|=).*https?://(?!localhost|127\.0\.0\.1)", True),
)

SIDE_EFFECT_RULE_SPECS: Tuple[Tuple[str, str, bool], ...] = (
    ("cap sync/native", r"\bcap\s+(?:sync|copy|add|update)\b", False),
    ("package install", r"\b(?:npm|yarn|pnpm)\s+(?:install|ci|add|remove|update)\b|\bpip3?\s+install\b|\bbrew\s+install\b", False),
    ("device install", r"\bdevicectl\s+device\s+install\b|\badb\s+(?:-s\s+\S+\s+)?install\b|\bgradlew\s+.*install\w*\b", False),
    ("dev server", r"\b(?:vite(?!\s+build\b)|next\s+dev|webpack-dev-server|npm\s+run\s+(?:dev|start|serve|preview)|python3?\s+-m\s+http\.server)\b", False),
    ("apk/xcode archive", r"\b(?:npm|yarn|pnpm)\s+run\s+(?:apk|playtest|ios|android)\b|\bxcodebuild\s+archive\b|\bgradlew\s+.*assemble\w*\b", False),
    ("git write", r"\bgit\s+(?:commit|checkout|merge|rebase|stash|add)\b", False),
    ("codegen/format write", r"\b(?:prettier\b.*--write|eslint\b.*--fix|ruff\s+check\b.*--fix|black\s+(?!.*--check))\b", False),
)

SAFE_RULE_SPECS: Tuple[Tuple[str, str, bool], ...] = (
    ("node test/lint/typecheck/build", r"^(?:npx\s+)?(?:vitest|jest|tsc|eslint|prettier\s+--check|tsx|node|playwright|mocha|ava|tap|biome|vite\s+build)\b", False),
    ("python test/lint/check", r"^(?:python3?(?:\.\d+)?\s+-m\s+(?:unittest|pytest|py_compile|qsf|mypy|ruff|flake8)|pytest|mypy|ruff\s+check|flake8|black\s+--check)\b", False),
    ("swift test/build", r"^swift\s+(?:test|build|package\s+(?:dump-package|describe))\b", False),
    ("xcodebuild test", r"^xcodebuild\b.*\b(?:test|build-for-testing|-list)\b", False),
    ("gradle test/check", r"^(?:\./)?gradlew\s+(?:test\w*|check|lint\w*|compile\w*|tasks)\b", False),
    ("godot headless", r"^godot\b.*--headless\b", False),
    ("cargo/go test", r"^(?:cargo|go)\s+(?:test|check|vet|build|clippy)\b", False),
    ("readonly shell", r"^(?:echo|true|false|pwd|ls|cat|head|tail|wc|grep|rg|git\s+(?:status|diff|log|rev-parse|ls-files))\b", False),
)

_DESTRUCTIVE_RE = tuple(re.compile(pat, re.I if icase else 0) for _, pat, icase in DESTRUCTIVE_RULE_SPECS)
_SIDE_EFFECT_RE = tuple(re.compile(pat, re.I if icase else 0) for _, pat, icase in SIDE_EFFECT_RULE_SPECS)
_SAFE_CMD_RE = tuple(re.compile(pat, re.I if icase else 0) for _, pat, icase in SAFE_RULE_SPECS)


# ---------------------------------------------------------------------------
# Path discovery & deterministic helpers
# ---------------------------------------------------------------------------


def locate_skill_dir(override: Optional[str] = None) -> Path:
    return Path(override).resolve() if override else Path(__file__).resolve().parent.parent


def locate_repo_root(skill_dir: Path, override: Optional[str] = None) -> Path:
    if override:
        return Path(override).resolve()
    try:
        top = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=str(skill_dir), text=True, stderr=subprocess.DEVNULL).strip()
        if top:
            return Path(top).resolve()
    except Exception:
        pass
    for p in (Path.cwd().resolve(), *Path.cwd().resolve().parents):
        if (p / ".git").exists():
            return p
    return Path.cwd().resolve()


def ensure_qsf_dir(repo_root: Path) -> Path:
    qdir = repo_root / ".qsf"
    qdir.mkdir(parents=True, exist_ok=True)
    if not (qdir / ".gitignore").exists():
        (qdir / ".gitignore").write_text("*\n", encoding="utf-8")
    return qdir


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def read_json(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def snapshots_equal(a: Any, b: Any) -> bool:
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    c1, d1, t1 = a.get("commit"), a.get("dirty"), a.get("tree_sha")
    c2, d2, t2 = b.get("commit"), b.get("dirty"), b.get("tree_sha")
    if not (isinstance(c1, str) and c1 and isinstance(t1, str) and t1 and isinstance(d1, bool)):
        return False
    if not (isinstance(c2, str) and c2 and isinstance(t2, str) and t2 and isinstance(d2, bool)):
        return False
    return c1 == c2 and d1 is d2 and t1 == t2


def capture_source_snapshot(repo_root: Path) -> Dict[str, Any]:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(repo_root), text=True).strip()
    porcelain = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(repo_root), text=True)
    dirty = bool(porcelain.strip())
    if not dirty:
        tree_sha = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=str(repo_root), text=True).strip()
        return {"commit": commit, "dirty": False, "tree_sha": tree_sha}
    fd, tmp_idx = tempfile.mkstemp(prefix="qsf-rt-idx-")
    os.close(fd)
    try:
        os.unlink(tmp_idx)
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = tmp_idx
        subprocess.check_call(["git", "read-tree", "HEAD"], cwd=str(repo_root), env=env)
        subprocess.check_call(["git", "add", "-A"], cwd=str(repo_root), env=env)
        tree_sha = subprocess.check_output(["git", "write-tree"], cwd=str(repo_root), env=env, text=True).strip()
    finally:
        if os.path.exists(tmp_idx):
            os.unlink(tmp_idx)
    return {"commit": commit, "dirty": True, "tree_sha": tree_sha}


def compute_files_sha256(repo_root: Path, rel_paths: Sequence[str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(set(rel_paths)):
        norm = Path(rel).as_posix()
        full = repo_root / norm
        h.update(norm.encode("utf-8"))
        h.update(b"\x00")
        if full.is_file():
            h.update(b"F")
            h.update(full.read_bytes())
        else:
            h.update(b"M")
        h.update(b"\x00")
    return "sha256:" + h.hexdigest()


def expand_repo_globs(repo_root: Path, patterns: Sequence[str]) -> List[str]:
    expanded = set()
    for pat in patterns:
        eff_pat = f"{pat}/*" if pat.endswith("/**") else pat
        if any(ch in eff_pat for ch in ("*", "?", "[")):
            for match in repo_root.glob(eff_pat):
                if not match.is_file():
                    continue
                rel = match.relative_to(repo_root)
                if any(part in _IGNORED_PARTS for part in rel.parts):
                    continue
                expanded.add(rel.as_posix())
        else:
            expanded.add(Path(pat).as_posix())
    return sorted(expanded)


def compute_test_block_sha256(repo_root: Path, test_ref: str) -> str:
    m = _LINE_RANGE_RE.match(test_ref)
    if not m:
        return "sha256:INVALID_REF"
    rel, start = m.group(1), int(m.group(2))
    end = int(m.group(3)) if m.group(3) else start
    full = repo_root / rel
    if not full.is_file():
        return "sha256:MISSING"
    lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
    if start < 1 or end > len(lines) or end < start:
        return "sha256:OUT_OF_RANGE"
    snippet = "\n".join(line.strip() for line in lines[start - 1 : end])
    return sha256_text(snippet)


# ---------------------------------------------------------------------------
# Inline command safety classifier (DESIGN.md §16.1)
# ---------------------------------------------------------------------------


def _split_env(raw: str) -> Tuple[Dict[str, str], str]:
    env_vars: Dict[str, str] = {}
    rest = raw.strip()
    while True:
        m = _ENV_PREFIX_RE.match(rest)
        if not m:
            break
        env_vars[m.group(1)] = m.group(2)
        rest = m.group(3).strip()
    return env_vars, rest


def _split_segments(cmd: str) -> List[str]:
    segs: List[str] = []
    buf: List[str] = []
    q: Optional[str] = None
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if q:
            buf.append(ch)
            if ch == q and (i == 0 or cmd[i - 1] != "\\"):
                q = None
            i += 1
            continue
        if ch in ("'", '"'):
            q = ch
            buf.append(ch)
            i += 1
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            s = "".join(buf).strip()
            if s:
                segs.append(s)
            buf = []
            i += 2
            continue
        if ch in (";", "|"):
            s = "".join(buf).strip()
            if s:
                segs.append(s)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segs.append(tail)
    return segs


def _load_makefile_targets(work: Path) -> Dict[str, List[str]]:
    mf = work / "Makefile"
    if not mf.is_file():
        return {}
    targets: Dict[str, List[str]] = {}
    cur: Optional[str] = None
    for line in mf.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("\t") and cur:
            r = line.strip().lstrip("@-")
            if r:
                targets[cur].append(r)
        elif ":" in line and not line.startswith(("#", " ")):
            nm = line.split(":", 1)[0].strip()
            cur = nm if (nm and " " not in nm and not nm.startswith(".")) else None
            if cur:
                targets.setdefault(cur, [])
        elif not line.strip():
            cur = None
    return targets


def analyze_command_rt(raw_cmd: str, repo_root: Path, cwd: str = ".", extra_env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    pref_env, core = _split_env(raw_cmd)
    merged_env = dict(pref_env)
    if extra_env:
        merged_env.update(extra_env)
    work = (repo_root / cwd).resolve()
    pkg = read_json(work / "package.json", {})
    raw_scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
    scripts = {str(k): str(v) for k, v in raw_scripts.items()} if isinstance(raw_scripts, dict) else {}
    make_targets = _load_makefile_targets(work)

    def expand(seg: str, depth: int) -> Tuple[List[str], bool]:
        if depth > 3:
            return [seg], True
        _, c = _split_env(seg)
        m = _NPM_RUN_RE.match(c)
        if m and m.group(1) in scripts:
            name = m.group(1)
            out, exc = [], False
            for h in ("pre" + name, name, "post" + name):
                if h in scripts:
                    for sub in _split_segments(str(scripts[h])):
                        s_exp, s_exc = expand(sub, depth + 1)
                        out.extend(s_exp)
                        exc = exc or s_exc
            return out, exc
        mm = _MAKE_RE.match(c)
        if mm and mm.group(1) in make_targets:
            out, exc = [], False
            for r in make_targets[mm.group(1)]:
                for sub in _split_segments(r):
                    s_exp, s_exc = expand(sub, depth + 1)
                    out.extend(s_exp)
                    exc = exc or s_exc
            return out, exc
        return [seg], False

    expanded, exceeded = [], False
    for s in _split_segments(core):
        e, x = expand(s, 0)
        expanded.extend(e)
        exceeded = exceeded or x

    order = {"safe": 0, "side_effect": 1, "unknown": 2, "destructive": 3}
    worst = "unknown" if exceeded or not expanded else "safe"
    for seg in expanded:
        _, c = _split_env(seg)
        if "$(" in c or "`" in c:
            lvl = "unknown"
        elif any(p.search(c) for p in _DESTRUCTIVE_RE):
            lvl = "destructive"
        elif any(p.search(c) for p in _SIDE_EFFECT_RE):
            lvl = "side_effect"
        elif any(p.search(c) for p in _SAFE_CMD_RE):
            lvl = "safe"
        else:
            lvl = "unknown"
        if order[lvl] > order[worst]:
            worst = lvl

    exp_text = " && ".join(expanded) if expanded else core
    sig_payload = json.dumps({"cwd": cwd, "env_vars": dict(sorted(merged_env.items())), "cmd": core.strip()}, sort_keys=True, ensure_ascii=False)
    return {
        "raw_cmd": core, "cwd": cwd, "env_vars": merged_env, "level": worst,
        "expanded": expanded, "expanded_text": exp_text,
        "cmd_signature_sha256": sha256_text(sig_payload),
        "expanded_script_sha256": sha256_text(exp_text),
    }


def classify_command(raw_cmd: str, repo_root: Path, cwd: str = ".") -> Tuple[str, List[str]]:
    a = analyze_command_rt(raw_cmd, repo_root, cwd=cwd)
    return a["level"], a["expanded"]


def _host_trust_path() -> Path:
    if os.environ.get("QSF_HOME"):
        return Path(os.environ["QSF_HOME"]).expanduser().resolve() / "trust.json"
    if os.environ.get("XDG_CONFIG_HOME"):
        return (Path(os.environ["XDG_CONFIG_HOME"]).expanduser() / "qsf" / "trust.json").resolve()
    return (Path.home() / ".config" / "qsf" / "trust.json").resolve()


def _is_trusted_rt(repo_root: Path, analysis: Dict[str, Any]) -> bool:
    data = read_json(_host_trust_path(), {}) or {}
    real_repo = str(repo_root.resolve())
    for e in data.get("entries", []):
        if e.get("repo_realpath") == real_repo and e.get("cmd_signature_sha256") == analysis["cmd_signature_sha256"] and e.get("expanded_script_sha256") == analysis["expanded_script_sha256"]:
            return True
    return False


def _grant_trust_rt(repo_root: Path, analysis: Dict[str, Any]) -> None:
    if analysis["level"] == "destructive":
        return
    tpath = _host_trust_path()
    data = read_json(tpath, {"schema": "qsf/trust@1", "entries": []}) or {"schema": "qsf/trust@1", "entries": []}
    if not _is_trusted_rt(repo_root, analysis):
        data.setdefault("entries", []).append({
            "repo_realpath": str(repo_root.resolve()), "cmd": analysis["raw_cmd"], "cwd": analysis["cwd"],
            "env_vars": analysis["env_vars"], "level": analysis["level"],
            "cmd_signature_sha256": analysis["cmd_signature_sha256"],
            "expanded_script_sha256": analysis["expanded_script_sha256"],
            "granted_by": "qsf_rt_authorize", "granted_at": now_iso(),
        })
        write_json(tpath, data)


def _prepare_worktree_rt(repo_root: Path, snap: Dict[str, Any]) -> Tuple[Optional[Path], Optional[str]]:
    wt_parent = Path(tempfile.mkdtemp(prefix="qsf-rt-wt-"))
    wt_dir = wt_parent / f"{repo_root.name}-qsf"
    try:
        subprocess.check_call(["git", "worktree", "add", "--detach", str(wt_dir), snap["commit"]], cwd=str(repo_root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if snap.get("dirty"):
            diff_b = subprocess.check_output(["git", "diff", "HEAD"], cwd=str(repo_root))
            if diff_b:
                p = subprocess.run(["git", "apply", "--whitespace=nowarn"], input=diff_b, cwd=str(wt_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if p.returncode != 0:
                    _cleanup_worktree_rt(repo_root, wt_dir, wt_parent)
                    return None, "failed to sync dirty diff to worktree"
            for rel in subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard"], cwd=str(repo_root), text=True).splitlines():
                rel = rel.strip()
                if rel and not rel.startswith(".qsf/") and (repo_root / rel).is_file():
                    dst = wt_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(repo_root / rel, dst)
        if not snapshots_equal(capture_source_snapshot(wt_dir), snap):
            _cleanup_worktree_rt(repo_root, wt_dir, wt_parent)
            return None, "worktree snapshot mismatch"
        return wt_dir, None
    except Exception as exc:
        _cleanup_worktree_rt(repo_root, wt_dir, wt_parent)
        return None, str(exc)


def _cleanup_worktree_rt(repo_root: Path, wt_dir: Path, wt_parent: Optional[Path] = None) -> None:
    try:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(repo_root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    tgt = wt_parent or wt_dir.parent
    if tgt.exists() and str(tgt).startswith(tempfile.gettempdir()):
        shutil.rmtree(tgt, ignore_errors=True)


# ---------------------------------------------------------------------------
# Scoring & GatePass engine (clean-clone self-sufficient, DESIGN.md §11-§12)
# ---------------------------------------------------------------------------


def base_c_for_oracle(level: str, oracle_source: str, calibrated: bool = False) -> float:
    if oracle_source == "disputed":
        return 0.0
    if level == "O1":
        return 0.3
    if level in _STRONG_LEVELS or level == "O8":
        c = 1.0
    elif level == "O6":
        c = 0.7
    elif level == "O7":
        c = 0.7 if calibrated else 0.5
    else:
        c = 0.0
    if oracle_source == "implementation":
        c = min(c, 0.7)
    return c


def _match_run_case_rt(cases: Sequence[Dict[str, Any]], test_file: Optional[str], test_name_pattern: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """Match target case strictly: exact full ID first; legacy bare method name ONLY when uniquely matched."""
    if not test_file or not test_name_pattern:
        return None, "target_case_not_in_run"
    exact = [c for c in cases if c.get("test_file") == test_file and c.get("test_name") == test_name_pattern]
    if len(exact) == 1:
        return exact[0], "ok"
    if len(exact) > 1:
        return None, "ambiguous_target_case"
    if "::" not in test_name_pattern:
        suffix = f"::{test_name_pattern}"
        legacy = [c for c in cases if c.get("test_file") == test_file and str(c.get("test_name", "")).endswith(suffix)]
        if len(legacy) == 1:
            return legacy[0], "ok"
        if len(legacy) > 1:
            return None, "ambiguous_target_case"
    return None, "target_case_not_in_run"


def _verify_run_evidence(repo_root: Path, run_id: Optional[str], current_snapshot: Dict[str, Any], *, test_file: Optional[str] = None, test_name: Optional[str] = None, cmd_id: Optional[str] = None, env_vars: Optional[Dict[str, str]] = None, mode: str = "dedicated_case", expected_receipt: Optional[str] = None) -> Tuple[bool, str]:
    if not run_id:
        return False, "missing_run_record"
    rpath = repo_root / ".qsf" / run_id / "run.json"
    rec = read_json(rpath)
    if not isinstance(rec, dict) or rec.get("run_id") != run_id:
        return False, "missing_run_record"
    if not snapshots_equal(rec.get("source_snapshot"), current_snapshot):
        return False, "run_snapshot_mismatch"
    if cmd_id and rec.get("cmd_id") != cmd_id:
        return False, "run_cmd_mismatch"
    if env_vars is not None and (rec.get("env_vars") or {}) != env_vars:
        return False, "run_env_mismatch"
    matched, match_reason = _match_run_case_rt(rec.get("cases", []), test_file, test_name)
    if matched is None:
        return False, match_reason
    if matched.get("status") != "pass":
        return False, "target_case_not_pass"
    if mode == "assertion_trace":
        if not expected_receipt or expected_receipt not in (matched.get("assertion_receipts") or []):
            return False, "unverified_assertion"
    return True, "ok"


def score_single_binding(oracle: Dict[str, Any], binding: Dict[str, Any], result: Dict[str, Any], current_snapshot: Dict[str, Any], repo_root: Path) -> Dict[str, Any]:
    rstat = result.get("run_status", "not_run")
    if rstat != "pass":
        return {"c": 0.0, "strong_verified": False, "expectation_stale": False, "binding_stale": False, "stale_reason": "run_" + rstat, "snapshot_match": False}

    snap_ok = snapshots_equal(result.get("source_snapshot"), current_snapshot)
    env_ok = (result.get("env_vars") or {}) == (binding.get("env_vars") or {})

    exp_deps = oracle.get("expectation_deps", [])
    cur_deps_sha = compute_files_sha256(repo_root, exp_deps) if exp_deps else oracle.get("expectation_deps_sha")
    exp_stale = bool(exp_deps) and (cur_deps_sha != oracle.get("expectation_deps_sha"))
    exp_changed = binding.get("verified_expectation_sha256") != oracle.get("expectation_sha256")
    tref = binding.get("test_body_ref") or binding["assertion_ref"]
    test_mod = binding.get("verified_test_sha256") != compute_test_block_sha256(repo_root, tref)

    if exp_stale:
        return {"c": 0.3, "strong_verified": False, "expectation_stale": True, "binding_stale": exp_changed or test_mod, "stale_reason": "expectation_deps_drifted", "snapshot_match": snap_ok and env_ok}
    if exp_changed:
        return {"c": 0.3, "strong_verified": False, "expectation_stale": False, "binding_stale": True, "stale_reason": "expectation_changed", "snapshot_match": snap_ok and env_ok}
    if test_mod:
        return {"c": 0.3, "strong_verified": False, "expectation_stale": False, "binding_stale": True, "stale_reason": "test_modified", "snapshot_match": snap_ok and env_ok}

    mode = binding.get("mode", "dedicated_case")
    if mode == "suite_only":
        return {"c": 0.3, "strong_verified": False, "expectation_stale": False, "binding_stale": False, "stale_reason": "suite_only", "snapshot_match": snap_ok and env_ok}

    # Verify actual run.json record on disk (prevents forged ledger marks & proves target case + receipt)
    exp_rcpt = f"QSF_ASSERT_PASS:{binding['uid']}:{binding['assertion_ref']}" if mode == "assertion_trace" else None
    ev_ok, ev_reason = _verify_run_evidence(
        repo_root, result.get("run_id"), current_snapshot,
        test_file=binding.get("test_file"), test_name=binding.get("test_name_pattern"),
        cmd_id=binding.get("cmd_id"), env_vars=(binding.get("env_vars") or {}),
        mode=mode, expected_receipt=exp_rcpt,
    )
    if not ev_ok:
        return {"c": 0.3, "strong_verified": False, "expectation_stale": False, "binding_stale": False, "stale_reason": ev_reason, "snapshot_match": False}

    c = base_c_for_oracle(oracle["level"], oracle["oracle_source"], calibrated=bool(oracle.get("calibrated", False)))
    if not (snap_ok and env_ok):
        return {"c": min(c, 0.3), "strong_verified": False, "expectation_stale": False, "binding_stale": False, "stale_reason": "snapshot_stale", "snapshot_match": False}

    is_strong = c >= 1.0 and oracle["level"] in _STRONG_LEVELS and oracle["oracle_source"] == "intent"
    return {"c": c, "strong_verified": is_strong, "expectation_stale": False, "binding_stale": False, "stale_reason": None, "snapshot_match": True}


def evaluate_uid(uid: str, bindings: Sequence[Dict[str, Any]], ledger_item: Optional[Dict[str, Any]], policy: Dict[str, Any], current_snapshot: Dict[str, Any], repo_root: Path) -> Dict[str, Any]:
    if not bindings:
        if ledger_item:
            c_val = min(float(ledger_item.get("c", 0.0)) or 0.3, 0.3) if ledger_item.get("suite_only_pass") else float(ledger_item.get("c", 0.0))
            brs = ledger_item.get("binding_results", {})
            or_ref = ledger_item.get("oracle_ref")
            oracle = policy.get("oracles", {}).get(or_ref) if (brs and or_ref) else None
            if oracle:
                cs, any_es, all_ok = [], False, True
                for bres in brs.values():
                    snap_ok = snapshots_equal(bres.get("source_snapshot"), current_snapshot)
                    if bres.get("run_status") != "pass":
                        cs.append(0.0); all_ok = False; continue
                    exp_deps = oracle.get("expectation_deps", [])
                    es = bool(exp_deps) and compute_files_sha256(repo_root, exp_deps) != oracle.get("expectation_deps_sha")
                    any_es = any_es or es
                    # Strong O2-O5 unbound items require verified real run.json AND NEVER earn strong_verified without a verified binding!
                    if oracle["level"] in _STRONG_LEVELS:
                        tc = str(bres.get("test_case", ""))
                        tf, tn = tc.split("::", 1) if "::" in tc else ("", "")
                        ev_ok, _ = _verify_run_evidence(repo_root, bres.get("run_id"), current_snapshot, test_file=tf, test_name=tn, mode=bres.get("mode", "dedicated_case"))
                        bc = min(base_c_for_oracle(oracle["level"], oracle["oracle_source"], bool(oracle.get("calibrated"))), 0.7) if (ev_ok and snap_ok and not es and bres.get("mode") != "suite_only") else 0.3
                        if not ev_ok or not snap_ok or es:
                            all_ok = False
                    else:
                        bc = 0.3 if (es or not snap_ok or bres.get("mode") == "suite_only") else base_c_for_oracle(oracle["level"], oracle["oracle_source"], bool(oracle.get("calibrated")))
                        if not snap_ok or es:
                            all_ok = False
                    cs.append(bc)
                return {"uid": uid, "c": min(cs) if cs else 0.0, "strong_verified": False, "expectation_stale": any_es, "binding_stale": False, "all_required_pass": all_ok, "binding_details": {}}
            return {"uid": uid, "c": min(c_val, 0.3), "strong_verified": False, "expectation_stale": False, "binding_stale": False, "all_required_pass": False, "binding_details": {}}
        return {"uid": uid, "c": 0.0, "strong_verified": False, "expectation_stale": False, "binding_stale": False, "all_required_pass": False, "binding_details": {}}

    raw_res = (ledger_item or {}).get("binding_results", {})
    details: Dict[str, Any] = {}
    req_cs: List[float] = []
    req_strong: List[bool] = []
    any_es = False
    any_bs = False
    all_pass = True

    for b in sorted(bindings, key=lambda x: x["binding_id"]):
        bid = b["binding_id"]
        oracle = policy["oracles"][b["oracle_ref"]]
        res = raw_res.get(bid, {"run_status": "not_run"})
        scored = score_single_binding(oracle, b, res, current_snapshot, repo_root)
        details[bid] = dict(scored, required=bool(b.get("required", True)), run_status=res.get("run_status", "not_run"))
        if b.get("required", True):
            req_cs.append(scored["c"])
            req_strong.append(scored["strong_verified"])
            any_es = any_es or scored["expectation_stale"]
            any_bs = any_bs or scored["binding_stale"]
            if res.get("run_status") != "pass" or not scored["snapshot_match"] or scored["expectation_stale"] or scored["binding_stale"]:
                all_pass = False

    return {
        "uid": uid,
        "c": min(req_cs) if req_cs else 0.0,
        "strong_verified": bool(req_strong) and all(req_strong),
        "expectation_stale": any_es,
        "binding_stale": any_bs,
        "all_required_pass": all_pass,
        "binding_details": details,
    }


def compute_scope(
    repo_root: Path,
    base_ref: str,
    index_data: Dict[str, Any],
    policy: Dict[str, Any],
    universe: Dict[str, Any],
) -> Dict[str, Any]:
    diff_out = subprocess.check_output(["git", "diff", "--name-only", base_ref], cwd=str(repo_root), text=True)
    untracked_out = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard"], cwd=str(repo_root), text=True)
    changed = sorted({l.strip() for chunk in (diff_out, untracked_out) for l in chunk.splitlines() if l.strip()})

    qgate = policy.get("gates", {}).get("quick", {})
    non_test_globs = qgate.get("non_test_globs", [])
    modules = index_data.get("modules", [])

    mapped, known_non_test, unmapped = [], [], []
    touched_mods, scoped_cmds = set(), set()

    for rel in changed:
        hit = False
        for mod in modules:
            if any(fnmatch.fnmatch(rel, g) for g in mod.get("globs", [])):
                hit = True
                touched_mods.add(mod["id"])
                for cid in mod.get("commands", []):
                    scoped_cmds.add(cid)
        if hit:
            mapped.append(rel)
        elif any(fnmatch.fnmatch(rel, g) for g in non_test_globs):
            known_non_test.append(rel)
        else:
            unmapped.append(rel)

    risks = policy.get("risks", {})
    scoped_items, scoped_p0, scoped_dims = [], [], set()
    for it in universe.get("items", []):
        if it.get("exempt"):
            continue
        if (set(it.get("module_refs", [])) & touched_mods) or (set(it.get("deps_files", [])) & set(mapped)):
            uid = it["uid"]
            scoped_items.append(uid)
            scoped_dims.add(it["dim"])
            if any(risks.get(r, {}).get("tier") == "P0" for r in it.get("risk_refs", [])):
                scoped_p0.append(uid)

    if unmapped:
        for fc in qgate.get("fallback_commands", []):
            scoped_cmds.add(fc)

    return {
        "base_ref": base_ref, "changed_files": changed, "mapped_files": mapped,
        "known_non_test_files": known_non_test, "unmapped_files": unmapped,
        "touched_modules": sorted(touched_mods), "scoped_commands": sorted(scoped_cmds),
        "scoped_items": sorted(scoped_items), "scoped_p0_items": sorted(scoped_p0),
        "scoped_dims": sorted(scoped_dims),
    }


def evaluate_gate(mode: str, policy: Dict[str, Any], universe: Dict[str, Any], bindings: Dict[str, List[Dict[str, Any]]], ledger: Dict[str, Any], command_runs: Dict[str, Dict[str, Any]], current_snapshot: Dict[str, Any], repo_root: Path, scope: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    gate_cfg = policy.get("gates", {}).get(mode, {})
    risks = policy.get("risks", {})
    items = [it for it in universe.get("items", []) if not it.get("exempt")]
    items_by_uid = {it["uid"]: it for it in items}
    exempt_items = [it for it in universe.get("items", []) if it.get("exempt")]

    l_items = ledger.get("items", {})
    evaluated = {
        it["uid"]: evaluate_uid(it["uid"], bindings.get(it["uid"], []), l_items.get(it["uid"]), policy, current_snapshot, repo_root)
        for it in items
    }

    policy_violations: List[str] = []
    unmapped: List[str] = []

    if mode == "quick":
        if scope is None:
            raise ValueError("scope required for quick mode")
        unmapped = list(scope.get("unmapped_files", []))
        mapped = list(scope.get("mapped_files", []))
        if not mapped and not unmapped:
            return {
                "mode": "quick", "verdict": "PASS", "reason": "no_test_impact",
                "unmapped_files": [], "policy_violations": [], "failed_commands": [],
                "failed_p0": [], "failed_dims": [], "dim_metrics": {}, "residual_risk": None,
                "exempt_count": len(exempt_items), "evaluated_items": evaluated,
            }
        if unmapped and not gate_cfg.get("fallback_commands"):
            return {
                "mode": "quick", "verdict": "PENDING_VERIFICATION", "reason": "unmapped_files_without_fallback",
                "unmapped_files": unmapped, "policy_violations": [], "failed_commands": [],
                "failed_p0": [], "failed_dims": [], "dim_metrics": {}, "residual_risk": None,
                "exempt_count": len(exempt_items), "evaluated_items": evaluated,
            }
        req_cmds = list(scope.get("scoped_commands", []))
        active_items = [items_by_uid[u] for u in scope.get("scoped_items", []) if u in items_by_uid]
        p0_uids = list(scope.get("scoped_p0_items", []))
        active_dims = set(scope.get("scoped_dims", []))
        enforce_p0 = bool(gate_cfg.get("require_all_p0_verified", True))
    else:
        if gate_cfg.get("require_all_p0_verified") is not True:
            policy_violations.append("gates.release.require_all_p0_verified must be true")
        req_cmds = list(gate_cfg.get("commands", []))
        active_items = items
        p0_uids = [it["uid"] for it in items if any(risks.get(r, {}).get("tier") == "P0" for r in it.get("risk_refs", []))]
        active_dims = set(gate_cfg.get("min_cov", {}).keys()) | {it["dim"] for it in items}
        enforce_p0 = True

    failed_cmds = [
        cid for cid in req_cmds
        if cid not in command_runs
        or command_runs[cid].get("exit") != 0
        or not snapshots_equal(command_runs[cid].get("source_snapshot"), current_snapshot)
    ]

    failed_p0: List[Dict[str, Any]] = []
    if enforce_p0:
        for uid in p0_uids:
            it = items_by_uid[uid]
            ev = evaluated[uid]
            req_c = max(1.0, float(it.get("required_c", 1.0))) if mode == "release" else float(it.get("required_c", 1.0))
            if ev["c"] < req_c or (mode == "release" and not ev["strong_verified"]) or ev["expectation_stale"] or ev["binding_stale"] or not ev["all_required_pass"]:
                failed_p0.append({
                    "uid": uid, "c": ev["c"], "required_c": req_c,
                    "strong_verified": ev["strong_verified"],
                    "expectation_stale": ev["expectation_stale"],
                    "binding_stale": ev["binding_stale"],
                })

    dim_metrics: Dict[str, Any] = {}
    failed_dims: List[str] = []
    min_cov_map = gate_cfg.get("min_cov", {})
    for d in sorted(active_dims):
        ditems = [it for it in active_items if it["dim"] == d]
        if not ditems:
            continue
        num = sum(it["weight"] * min(evaluated[it["uid"]]["c"], it["required_c"]) for it in ditems)
        den = sum(it["weight"] * it["required_c"] for it in ditems)
        wsum = sum(it["weight"] for it in ditems)
        cov_d = (num / den) if den > 0 else 1.0
        ex_p = sum(it["weight"] for it in ditems if evaluated[it["uid"]]["c"] >= 0.3) / wsum if wsum else 0.0
        ve_p = sum(it["weight"] for it in ditems if evaluated[it["uid"]]["c"] >= 0.7) / wsum if wsum else 0.0
        st_p = sum(it["weight"] for it in ditems if evaluated[it["uid"]]["strong_verified"]) / wsum if wsum else 0.0
        rmin = min_cov_map.get(d)
        ok_d = True if rmin is None else (cov_d >= rmin)
        if not ok_d:
            failed_dims.append(d)
        dim_metrics[d] = {
            "cov_d": round(cov_d, 6), "min_cov": rmin, "pass": ok_d,
            "exercised": round(ex_p, 6), "verified": round(ve_p, 6), "strong_verified": round(st_p, 6),
        }

    res_risk: Optional[float] = None
    res_ok = True
    max_res = gate_cfg.get("max_residual_risk")
    if mode == "release":
        tot = 0.0
        for rid, rinfo in risks.items():
            ritems = [it for it in items if rid in it.get("risk_refs", [])]
            if ritems:
                rw = sum(it["weight"] for it in ritems)
                avg_c = sum(it["weight"] * evaluated[it["uid"]]["c"] for it in ritems) / rw if rw else 0.0
            else:
                avg_c = 0.0
            tot += rinfo["L"] * rinfo["I"] * (1.0 - avg_c)
        res_risk = round(tot, 4)
        if max_res is not None and res_risk > max_res:
            res_ok = False

    ok = not (policy_violations or failed_cmds or failed_p0 or failed_dims) and res_ok
    verdict = "FAIL" if not ok else ("PASS_WITH_FALLBACK" if (mode == "quick" and unmapped) else "PASS")
    return {
        "mode": mode, "verdict": verdict, "unmapped_files": unmapped,
        "policy_violations": policy_violations, "failed_commands": failed_cmds,
        "failed_p0": failed_p0, "failed_dims": failed_dims, "dim_metrics": dim_metrics,
        "residual_risk": res_risk, "max_residual_risk": max_res,
        "exempt_count": len(exempt_items), "evaluated_items": evaluated,
    }


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _load_bundle(skill_dir: Path) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    manifest = read_json(skill_dir / "manifest.json", {}) or {}
    policy = read_json(skill_dir / "assets" / "policy.json", {"schema": "qsf/policy@1", "oracles": {}, "risks": {}, "gates": {"quick": {"commands": [], "min_cov": {}}, "release": {"commands": [], "require_all_p0_verified": True, "min_cov": {}, "max_residual_risk": 60}}, "exclusions": {}})
    universe = read_json(skill_dir / "assets" / "universe.json", {"schema": "qsf/universe@1", "items": []})
    index_data = read_json(skill_dir / "assets" / "index.json", {"schema": "qsf/index@1", "modules": []})
    tb_raw = read_json(skill_dir / "assets" / "test-bindings.json", {"schema": "qsf/test-bindings@1", "bindings": {}})
    return manifest, policy, universe, index_data, tb_raw.get("bindings", {})


def _load_ledger(repo_root: Path, manifest: Dict[str, Any]) -> Dict[str, Any]:
    lpath = repo_root / ".qsf" / "ledger.json"
    if lpath.is_file():
        return read_json(lpath)
    ver = manifest.get("generator", "qsf/0.1.0") + "+" + manifest.get("source_snapshot", {}).get("commit", "0000000")[:7]
    return {"schema": "qsf/ledger@1", "skill_version": ver, "items": {}}


def _load_latest_cmd_runs(repo_root: Path) -> Dict[str, Dict[str, Any]]:
    runs_dir = repo_root / ".qsf" / "runs"
    latest: Dict[str, Dict[str, Any]] = {}
    if not runs_dir.is_dir():
        return latest
    for rf in sorted(runs_dir.glob("*/run.json")):
        rec = read_json(rf)
        if isinstance(rec, dict) and rec.get("cmd_id"):
            latest[rec["cmd_id"]] = rec
    return latest


def _unittest_qual_to_file_and_case(qual: str, method_name: str) -> Tuple[str, str]:
    """Return `(test_file, full_case_id)` preserving `Class::method` from unittest qualified names."""
    parts = [p for p in qual.split(".") if p]
    cls_name: Optional[str] = None
    if len(parts) >= 3 and parts[-1] == method_name:
        mod_parts = parts[:-2]
        cls_name = parts[-2]
    elif len(parts) >= 2:
        mod_parts = parts[:-1]
        cls_name = parts[-1] if parts[-1] != method_name else None
    else:
        mod_parts = []
        cls_name = parts[0] if (parts and parts[0] != method_name) else None

    if not mod_parts:
        tf = "tests/unknown.py"
    elif mod_parts[0] == "tests":
        tf = "/".join(mod_parts) + ".py"
    else:
        tf = "tests/" + "/".join(mod_parts) + ".py"

    full_case = f"{cls_name}::{method_name}" if cls_name else method_name
    return tf, full_case


def _unittest_status(raw: str) -> str:
    if raw == "ok":
        return "pass"
    if raw.startswith("skipped"):
        return "skip"
    if raw == "ERROR":
        return "error"
    return "fail"


def _parse_runner_cases(output: str) -> List[Dict[str, Any]]:
    """Parse test cases preserving full framework identifiers (`Class::method`) with explicit case-qualified receipt attribution ONLY.

    Unqualified receipts (lacking `@<test_file>::<case_id>`) or ambiguous bare-method receipts matching
    multiple cases in the same file are NEVER attached and cleanly downgrade `assertion_trace` evidence.
    """
    cases: List[Dict[str, Any]] = []
    explicit_receipts: List[Tuple[str, str, str]] = []
    rcpt_re = re.compile(r"(QSF_ASSERT_PASS:[^\s@]+)(?:@([^\s:]+)::([^\s]+))?")
    u_full_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s+\.\.\.\s+(ok|FAIL|ERROR|skipped.*)$")
    u_start_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s+\.\.\.(?:\s+(.*))?$")
    u_doc_head_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s*$")
    u_status_re = re.compile(r"^(?:.*\s+\.\.\.\s+)?(ok|FAIL|ERROR|skipped.*)$")
    p_full_re = re.compile(r"^([^\s:]+\.py)::([^\s]+)\s+(PASSED|FAILED|SKIPPED|ERROR)\b")
    p_start_re = re.compile(r"^([^\s:]+\.py)::([^\s]+)\s*$")
    p_status_re = re.compile(r"^(PASSED|FAILED|SKIPPED|ERROR)\b")
    v_re = re.compile(r"^\s*([✓✔×✕])\s+([^\s]+\.(?:test|spec)\.[tj]sx?)\s*[>›]\s*(.+?)(?:\s+\d+ms)?$")
    sep_re = re.compile(r"^(?:-{5,}|={5,}|Ran\s+\d+\s+tests?\s+in\b)")
    p_st_map = {"PASSED": "pass", "FAILED": "fail", "SKIPPED": "skip", "ERROR": "error"}

    open_u: Optional[Tuple[str, str]] = None
    open_p: Optional[Tuple[str, str]] = None

    for line in output.splitlines():
        # Always collect explicit case-qualified receipts preserving full qualifier (e.g. Class::method)
        for base_r, qf, qn in rcpt_re.findall(line):
            if qf and qn:
                norm_qf = qf[2:] if qf.startswith("./") else qf
                explicit_receipts.append((norm_qf, qn, base_r))

        cleaned = rcpt_re.sub("", line)
        stripped = cleaned.strip()

        if sep_re.match(stripped):
            open_u = None
            open_p = None
            continue

        # 1. Complete single-line unittest -v
        mu = u_full_re.match(cleaned.rstrip())
        if mu:
            open_u = None
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mu.group(2), mu.group(1))
            cases.append({"test_file": tf, "test_name": case_id, "status": _unittest_status(mu.group(3))})
            continue

        # 2. Split-line unittest -v header (e.g., stdout/receipt printed before `ok` on next line)
        mus = u_start_re.match(cleaned.rstrip())
        if mus:
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mus.group(2), mus.group(1))
            open_u = (tf, case_id)
            continue

        # 3. Complete single-line pytest -v (keep full Class::method node id)
        mp = p_full_re.match(cleaned.rstrip())
        if mp:
            open_u = None
            open_p = None
            tf = mp.group(1)[2:] if mp.group(1).startswith("./") else mp.group(1)
            cases.append({"test_file": tf, "test_name": mp.group(2), "status": p_st_map[mp.group(3)]})
            continue

        # 4. Split-line pytest -v -s header
        mps = p_start_re.match(cleaned.rstrip())
        if mps:
            open_u = None
            tf = mps.group(1)[2:] if mps.group(1).startswith("./") else mps.group(1)
            open_p = (tf, mps.group(2))
            continue

        # 5. Closing status for open split-line unittest / pytest case
        if open_u is not None:
            mst = u_status_re.match(stripped)
            if mst:
                cases.append({"test_file": open_u[0], "test_name": open_u[1], "status": _unittest_status(mst.group(1))})
                open_u = None
                continue
        if open_p is not None:
            mpst = p_status_re.match(stripped)
            if mpst:
                cases.append({"test_file": open_p[0], "test_name": open_p[1], "status": p_st_map[mpst.group(1)]})
                open_p = None
                continue

        # 6. Docstring-style unittest -v header (test_name (mod.Cls.test_name)\nDoc ... ok)
        mud = u_doc_head_re.match(cleaned.rstrip())
        if mud:
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mud.group(2), mud.group(1))
            open_u = (tf, case_id)
            continue

        # 7. Vitest / Jest verbose line
        mv = v_re.match(cleaned)
        if mv:
            open_u = None
            open_p = None
            tf = mv.group(2)[2:] if mv.group(2).startswith("./") else mv.group(2)
            cases.append({"test_file": tf, "test_name": mv.group(3).strip(), "status": "pass" if mv.group(1) in ("✓", "✔") else "fail"})

    for norm_qf, qn, base_r in explicit_receipts:
        exact = [c for c in cases if c["test_file"] == norm_qf and c["test_name"] == qn]
        if len(exact) == 1:
            exact[0].setdefault("assertion_receipts", []).append(base_r)
            continue
        if len(exact) > 1:
            continue
        if "::" not in qn:
            if "." in qn and "[" not in qn:
                dot_norm = qn.replace(".", "::")
                dot_exact = [c for c in cases if c["test_file"] == norm_qf and c["test_name"] == dot_norm]
                if len(dot_exact) == 1:
                    dot_exact[0].setdefault("assertion_receipts", []).append(base_r)
                    continue
            # Legacy bare method receipt: attach ONLY if uniquely matched in that file
            suffix = f"::{qn}"
            legacy = [c for c in cases if c["test_file"] == norm_qf and c["test_name"].endswith(suffix)]
            if len(legacy) == 1:
                legacy[0].setdefault("assertion_receipts", []).append(base_r)
    return cases


def cmd_freshness(skill_dir: Path, repo_root: Path, as_json: bool) -> int:
    hint = "需要 qa-skill-forge 元技能（`npx skills add QiuInCode/qa-skill-forge`），然后让 Agent 执行 refresh"
    if os.environ.get("QSF_BENCH_FROZEN") == "1":
        payload = {"exit_code": 0, "mode": "frozen_bench", "status": "frozen_bench", "drifted_groups": [], "affected_files": [], "regen_hint": hint}
        print(json.dumps(payload, indent=2, ensure_ascii=False) if as_json else "freshness: frozen_bench (exit 0)")
        return 0

    skill_md = skill_dir / "SKILL.md"
    manifest_file = skill_dir / "manifest.json"
    if not skill_md.is_file() or not manifest_file.is_file():
        payload = {"exit_code": 30, "status": "corrupted", "reason": "SKILL.md or manifest.json missing", "regen_hint": hint}
        print(json.dumps(payload, indent=2, ensure_ascii=False) if as_json else "freshness: CORRUPTED (exit 30)")
        return 30

    raw_skill = skill_md.read_text(encoding="utf-8", errors="replace")
    if not raw_skill.startswith("---\n") or "## Red lines" not in raw_skill:
        payload = {"exit_code": 30, "status": "corrupted", "reason": "SKILL.md structure broken", "regen_hint": hint}
        print(json.dumps(payload, indent=2, ensure_ascii=False) if as_json else "freshness: CORRUPTED (exit 30)")
        return 30

    manifest = read_json(manifest_file, {})
    fps = manifest.get("fingerprints", {})
    drifted_groups: List[str] = []
    for gname, ginfo in sorted(fps.items()):
        pats = ginfo.get("files", [])
        live_sha = compute_files_sha256(repo_root, expand_repo_globs(repo_root, pats))
        if live_sha != ginfo.get("sha256"):
            drifted_groups.append(gname)

    affected: List[str] = []
    for artifact, dep_groups in sorted(manifest.get("deps", {}).items()):
        if set(dep_groups) & set(drifted_groups):
            affected.append(artifact)

    major_targets = {"assets/universe.json", "assets/policy.json", "references/commands.md"}
    if set(affected) & major_targets:
        code, status = 20, "major_drift"
    elif affected or drifted_groups:
        code, status = 10, "minor_drift"
    else:
        code, status = 0, "fresh"

    payload = {
        "exit_code": code,
        "status": status,
        "drifted_groups": drifted_groups,
        "affected_files": affected,
        "regen_hint": hint,
    }
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"freshness: {status} (exit {code}) drifted={drifted_groups} affected={affected}")
    return code


def cmd_env(repo_root: Path, as_json: bool) -> int:
    tools = {}
    for name in ("python3", "node", "npm", "npx", "swift", "godot", "git"):
        tools[name] = shutil.which(name) is not None
    snap = capture_source_snapshot(repo_root)
    payload = {"python": sys.version.split()[0], "tools": tools, "source_snapshot": snap}
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        avail = ", ".join(k for k, v in tools.items() if v)
        print(f"env: Python {payload['python']} | tools=[{avail}] | commit={snap['commit'][:8]} dirty={snap['dirty']}")
    return 0


def _execute_command_record(repo_root: Path, cmd_id: str, raw_cmd: str, cwd: str, env_vars: Dict[str, str], timeout_s: int, *, authorize: bool = False, allow_side_effect: bool = False, isolate: str = "auto") -> Tuple[int, Dict[str, Any], str]:
    analysis = analyze_command_rt(raw_cmd, repo_root, cwd=cwd, extra_env=env_vars)
    level = analysis["level"]
    if level == "destructive":
        return 2, {"error": f"refused destructive command: {raw_cmd}", "level": level, "expanded": analysis["expanded"]}, ""
    if level in ("side_effect", "unknown") and not allow_side_effect:
        return 2, {"error": f"command classified as '{level}' requires --allow-side-effect (runs in isolated worktree)", "level": level, "expanded": analysis["expanded"]}, ""
    if authorize:
        _grant_trust_rt(repo_root, analysis)
    if not _is_trusted_rt(repo_root, analysis):
        return 3, {
            "status": "awaiting_trust_authorization", "cmd_id": cmd_id, "cmd": analysis["raw_cmd"], "cwd": cwd,
            "env_vars": analysis["env_vars"], "level": level, "expanded": analysis["expanded_text"],
            "cmd_signature_sha256": analysis["cmd_signature_sha256"],
            "expanded_script_sha256": analysis["expanded_script_sha256"],
            "hint": "Re-run with --authorize after reviewing expanded script (persists host trust in ~/.config/qsf/trust.json).",
        }, ""

    ensure_qsf_dir(repo_root)
    snap = capture_source_snapshot(repo_root)
    use_wt = (isolate == "worktree") or (isolate == "auto" and level in ("side_effect", "unknown"))
    wt_dir: Optional[Path] = None
    exec_root = repo_root
    if use_wt:
        wt_dir, wt_err = _prepare_worktree_rt(repo_root, snap)
        if wt_err or wt_dir is None:
            return 2, {"error": f"worktree isolation failed: {wt_err}"}, ""
        exec_root = wt_dir

    try:
        env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        env.update({str(k): str(v) for k, v in analysis["env_vars"].items()})
        work, t0, started = (exec_root / cwd).resolve(), time.monotonic(), now_iso()
        try:
            proc = subprocess.run(analysis["raw_cmd"], shell=True, cwd=str(work), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout_s)
            rc, out = int(proc.returncode), proc.stdout or ""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            raw = exc.stdout or b""
            out = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        dur = round(time.monotonic() - t0, 3)
        run_id = f"runs/{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S')}-{cmd_id}-{int((time.time() % 1) * 1000):03d}"
        rdir = repo_root / ".qsf" / run_id
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "output.log").write_text(out, encoding="utf-8")
        tail = "\n".join(out.splitlines()[-200:])
        rec: Dict[str, Any] = {
            "schema": "qsf/run@1", "run_id": run_id, "cmd_id": cmd_id, "cmd": analysis["raw_cmd"], "cwd": cwd,
            "env_vars": analysis["env_vars"], "source_snapshot": snap, "exit": rc, "duration_s": dur,
            "started_at": started, "output_sha": sha256_text(tail), "cases": _parse_runner_cases(out),
        }
        write_json(rdir / "run.json", rec)
        return 0, rec, tail
    finally:
        if wt_dir is not None:
            _cleanup_worktree_rt(repo_root, wt_dir)


def _update_ledger_from_run(repo_root: Path, policy: Dict[str, Any], universe: Dict[str, Any], bindings: Dict[str, List[Dict[str, Any]]], ledger: Dict[str, Any], run_rec: Dict[str, Any]) -> None:
    snap, cmd_id = run_rec["source_snapshot"], run_rec["cmd_id"]
    run_case_list = run_rec.get("cases", [])
    items_map = ledger.setdefault("items", {})
    for uid, blist in bindings.items():
        for b in blist:
            if b.get("cmd_id") != cmd_id:
                continue
            matched, match_reason = _match_run_case_rt(run_case_list, b["test_file"], b["test_name_pattern"])
            if matched is None:
                if match_reason == "ambiguous_target_case":
                    oracle = policy["oracles"][b["oracle_ref"]]
                    bres = {
                        "required": bool(b.get("required", True)), "mode": b.get("mode", "dedicated_case"),
                        "test_case": f"{b['test_file']}::{b['test_name_pattern']}", "assertion_ref": b["assertion_ref"],
                        "run_status": "pass", "c": 0.3, "binding_stale": False, "stale_reason": "ambiguous_target_case",
                        "has_assertion_receipt": False, "run_id": run_rec["run_id"], "env_vars": run_rec.get("env_vars", {}),
                        "source_snapshot": snap, "evidence": [run_rec["run_id"], b["assertion_ref"]],
                    }
                    entry = items_map.setdefault(uid, {
                        "c": 0.0, "exercised": False, "verified": False, "oracle_ref": b["oracle_ref"],
                        "oracle": oracle["level"], "oracle_source": oracle["oracle_source"],
                        "expectation_stale": False, "binding_stale": False, "binding_results": {}, "last_run": run_rec["run_id"],
                    })
                    entry["binding_results"][b["binding_id"]] = bres
                    entry["last_run"] = run_rec["run_id"]
                    agg = evaluate_uid(uid, blist, entry, policy, snap, repo_root)
                    entry.update(c=agg["c"], exercised=agg["c"] >= 0.3, verified=agg["c"] >= 0.7, expectation_stale=agg["expectation_stale"], binding_stale=agg["binding_stale"])
                continue
            oracle = policy["oracles"][b["oracle_ref"]]
            has_rcpt = f"QSF_ASSERT_PASS:{uid}:{b['assertion_ref']}" in matched.get("assertion_receipts", [])
            bres = {
                "required": bool(b.get("required", True)), "mode": b.get("mode", "dedicated_case"),
                "test_case": f"{b['test_file']}::{matched['test_name']}", "assertion_ref": b["assertion_ref"],
                "run_status": matched["status"], "c": 0.0, "binding_stale": False, "stale_reason": None,
                "has_assertion_receipt": has_rcpt, "run_id": run_rec["run_id"], "env_vars": run_rec.get("env_vars", {}),
                "source_snapshot": snap, "evidence": [run_rec["run_id"], b["assertion_ref"]],
            }
            scored = score_single_binding(oracle, b, bres, snap, repo_root)
            bres.update(c=scored["c"], binding_stale=scored["binding_stale"], stale_reason=scored["stale_reason"])
            entry = items_map.setdefault(uid, {
                "c": 0.0, "exercised": False, "verified": False, "oracle_ref": b["oracle_ref"],
                "oracle": oracle["level"], "oracle_source": oracle["oracle_source"],
                "expectation_stale": False, "binding_stale": False, "binding_results": {}, "last_run": run_rec["run_id"],
            })
            entry["binding_results"][b["binding_id"]] = bres
            entry["last_run"] = run_rec["run_id"]
            agg = evaluate_uid(uid, blist, entry, policy, snap, repo_root)
            entry.update(c=agg["c"], exercised=agg["c"] >= 0.3, verified=agg["c"] >= 0.7, expectation_stale=agg["expectation_stale"], binding_stale=agg["binding_stale"])

    # Suite-only touch for unbound items when command passed
    if run_rec.get("exit") == 0:
        for it in universe.get("items", []):
            uid = it["uid"]
            if uid in bindings and bindings[uid]:
                continue
            if uid not in items_map and policy.get("oracles"):
                first_or = next(iter(policy["oracles"]))
                o = policy["oracles"][first_or]
                items_map[uid] = {
                    "c": 0.3, "exercised": True, "verified": False,
                    "oracle_ref": first_or, "oracle": o["level"],
                    "oracle_source": o["oracle_source"],
                    "expectation_stale": False, "binding_stale": False,
                    "suite_only_pass": True, "binding_results": {},
                    "last_run": run_rec["run_id"],
                }

    ensure_qsf_dir(repo_root)
    write_json(repo_root / ".qsf" / "ledger.json", ledger)


def cmd_quick(skill_dir: Path, repo_root: Path, base_ref: str, timeout_s: int, as_json: bool, *, authorize: bool = False, allow_side_effect: bool = False, isolate: str = "auto") -> int:
    manifest, policy, universe, index_data, bindings = _load_bundle(skill_dir)
    ledger = _load_ledger(repo_root, manifest)
    snap = capture_source_snapshot(repo_root)
    scope = compute_scope(repo_root, base_ref, index_data, policy, universe)

    cmd_map = {c["id"]: c for c in manifest.get("commands", [])}
    cmd_runs = _load_latest_cmd_runs(repo_root)
    executed_summary: List[Dict[str, Any]] = []
    untrusted_cmds: List[Dict[str, Any]] = []

    for cid in scope.get("scoped_commands", []):
        centry = cmd_map.get(cid)
        if not centry:
            continue
        code, rec, tail = _execute_command_record(
            repo_root, cid, centry["cmd"], centry.get("cwd", "."), centry.get("env_vars", {}), timeout_s,
            authorize=authorize, allow_side_effect=allow_side_effect, isolate=isolate,
        )
        if code == 3:
            untrusted_cmds.append(rec)
        elif code == 0:
            cmd_runs[cid] = rec
            _update_ledger_from_run(repo_root, policy, universe, bindings, ledger, rec)
            item_sum: Dict[str, Any] = {"cmd_id": cid, "run_id": rec["run_id"], "exit": rec["exit"], "duration_s": rec["duration_s"]}
            if rec["exit"] != 0:
                item_sum["failure_tail"] = "\n".join(tail.splitlines()[-40:])
            executed_summary.append(item_sum)
        else:
            executed_summary.append({"cmd_id": cid, "blocked": True, "detail": rec})

    if untrusted_cmds:
        payload = {"mode": "quick", "verdict": "AWAITING_AUTHORIZATION", "untrusted_commands": untrusted_cmds, "hint": "Review expanded commands and re-run with --authorize."}
        print(json.dumps(payload, indent=2, ensure_ascii=False) if as_json else f"qsf_rt quick: AWAITING_AUTHORIZATION ({len(untrusted_cmds)} untrusted command(s))")
        return 3

    gate = evaluate_gate("quick", policy, universe, bindings, ledger, cmd_runs, snap, repo_root, scope=scope)
    payload = {
        "mode": "quick", "verdict": gate["verdict"], "reason": gate.get("reason"), "source_snapshot": snap,
        "scope": {"mapped_files": scope["mapped_files"], "known_non_test_files": scope["known_non_test_files"], "unmapped_files": scope["unmapped_files"], "scoped_commands": scope["scoped_commands"]},
        "executed": executed_summary, "failed_commands": gate["failed_commands"],
        "failed_p0": gate["failed_p0"], "failed_dims": gate["failed_dims"], "dim_metrics": gate["dim_metrics"],
    }
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"qsf_rt quick: {gate['verdict']} | cmds={len(executed_summary)} failed_cmds={gate['failed_commands']} failed_p0={len(gate['failed_p0'])} unmapped={len(scope['unmapped_files'])}")
    return 0 if gate["verdict"] in ("PASS", "PASS_WITH_FALLBACK") else 2


def cmd_ledger_mark(skill_dir: Path, repo_root: Path, args: argparse.Namespace) -> int:
    manifest, policy, _, _, bindings = _load_bundle(skill_dir)
    oracle = policy.get("oracles", {}).get(args.oracle_ref)
    if oracle is None:
        print(json.dumps({"ok": False, "error": f"unknown oracle_ref '{args.oracle_ref}'"}))
        return 2
    snap = capture_source_snapshot(repo_root)
    ledger = _load_ledger(repo_root, manifest)
    bid = args.binding_id or "B-01"

    # Strong O2-O5 pass marks MUST be backed by a real passing run.json record on disk!
    uid_bindings = bindings.get(args.uid, [])
    matched_b = next((b for b in uid_bindings if b["binding_id"] == bid), None)
    if args.status == "pass" and args.mode != "suite_only" and oracle["level"] in _STRONG_LEVELS:
        if matched_b is not None:
            tf, tn, cid, env_v = matched_b["test_file"], matched_b["test_name_pattern"], matched_b.get("cmd_id"), (matched_b.get("env_vars") or {})
            exp_rcpt = f"QSF_ASSERT_PASS:{args.uid}:{matched_b['assertion_ref']}" if matched_b.get("mode") == "assertion_trace" else None
            ev_ok, ev_reason = _verify_run_evidence(repo_root, args.run_id, snap, test_file=tf, test_name=tn, cmd_id=cid, env_vars=env_v, mode=matched_b.get("mode", args.mode), expected_receipt=exp_rcpt)
        else:
            tc = args.test_case or ""
            tf, tn = tc.split("::", 1) if "::" in tc else ("", "")
            exp_rcpt = f"QSF_ASSERT_PASS:{args.uid}:{args.evidence[0]}" if (args.mode == "assertion_trace" and args.evidence) else None
            ev_ok, ev_reason = _verify_run_evidence(repo_root, args.run_id, snap, test_file=tf, test_name=tn, mode=args.mode, expected_receipt=exp_rcpt)
        if not ev_ok:
            print(json.dumps({"ok": False, "error": f"refused unverified strong mark for {args.uid}: {ev_reason} (provide real --run-id with passing target case)"}))
            return 2

    exp_deps = oracle.get("expectation_deps", [])
    exp_stale = bool(exp_deps) and compute_files_sha256(repo_root, exp_deps) != oracle.get("expectation_deps_sha")
    run_id = args.run_id or f"runs/manual-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S')}"
    bres = {
        "required": True, "mode": args.mode, "test_case": args.test_case or (f"{matched_b['test_file']}::{matched_b['test_name_pattern']}" if matched_b else f"manual::{args.uid}"),
        "assertion_ref": matched_b["assertion_ref"] if matched_b else (args.evidence[0] if args.evidence else f"manual:{args.uid}"),
        "run_status": args.status, "c": 0.0, "binding_stale": False,
        "stale_reason": "expectation_deps_drifted" if exp_stale else None,
        "has_assertion_receipt": bool(args.receipt), "run_id": run_id,
        "env_vars": dict(matched_b.get("env_vars") or {}) if matched_b else {},
        "source_snapshot": snap, "evidence": list(args.evidence),
    }
    entry = ledger["items"].setdefault(args.uid, {
        "c": 0.0, "exercised": False, "verified": False, "oracle_ref": args.oracle_ref,
        "oracle": oracle["level"], "oracle_source": oracle["oracle_source"],
        "expectation_stale": exp_stale, "binding_stale": False, "binding_results": {}, "last_run": run_id,
    })
    entry["binding_results"][bid] = bres
    agg = evaluate_uid(args.uid, uid_bindings, entry, policy, snap, repo_root)
    bres["c"] = agg["c"]
    entry.update(c=agg["c"], exercised=agg["c"] >= 0.3, verified=agg["c"] >= 0.7, expectation_stale=agg["expectation_stale"], binding_stale=agg["binding_stale"], last_run=run_id)

    ensure_qsf_dir(repo_root)
    write_json(repo_root / ".qsf" / "ledger.json", ledger)
    out = {"ok": True, "uid": args.uid, "c": agg["c"], "strong_verified": agg["strong_verified"], "oracle": oracle["level"], "oracle_source": oracle["oracle_source"], "expectation_stale": agg["expectation_stale"]}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_finding(skill_dir: Path, repo_root: Path, args: argparse.Namespace) -> int:
    qdir = ensure_qsf_dir(repo_root)
    fdir = qdir / "findings"
    fdir.mkdir(parents=True, exist_ok=True)
    if args.f_action == "list":
        rows = [read_json(p) for p in sorted(fdir.glob("FD-*.json"))]
        print(json.dumps({"findings": rows}, indent=2, ensure_ascii=False))
        return 0
    if args.f_action == "update":
        fp = fdir / f"{args.id}.json"
        if not fp.is_file():
            print(json.dumps({"ok": False, "error": f"finding not found: {args.id}"}))
            return 1
        rec = read_json(fp)
        rec["status"] = args.status
        write_json(fp, rec)
        print(json.dumps({"ok": True, "finding": rec}, indent=2, ensure_ascii=False))
        return 0
    # new
    _, policy, _, _, _ = _load_bundle(skill_dir)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    existing = sorted(fdir.glob(f"FD-{today}-*.json"))
    seq = len(existing) + 1
    fid = f"FD-{today}-{seq:03d}"
    or_info = policy.get("oracles", {}).get(args.oracle_ref or "", {})
    rec = {
        "id": fid, "title": args.title, "category": args.category, "severity": args.severity,
        "confidence": float(args.confidence),
        "oracle": {"level": args.oracle_level or or_info.get("level", "O2"), "oracle_source": or_info.get("oracle_source", "intent"), "expected": args.expected, "actual": args.actual},
        "files": list(args.files), "symptom": args.symptom or args.title, "repro": list(args.repro),
        "evidence": [{"kind": "run", "ref": e} for e in args.evidence], "status": "new",
    }
    if args.oracle_ref:
        rec["oracle"]["ref"] = args.oracle_ref
    write_json(fdir / f"{fid}.json", rec)
    print(json.dumps({"ok": True, "finding": rec}, indent=2, ensure_ascii=False))
    return 0


def cmd_report(skill_dir: Path, repo_root: Path, mode: str, base_ref: str, as_json: bool) -> int:
    manifest, policy, universe, index_data, bindings = _load_bundle(skill_dir)
    ledger = _load_ledger(repo_root, manifest)
    snap = capture_source_snapshot(repo_root)
    cmd_runs = _load_latest_cmd_runs(repo_root)
    scope = compute_scope(repo_root, base_ref, index_data, policy, universe) if mode == "quick" else None
    gate = evaluate_gate(mode, policy, universe, bindings, ledger, cmd_runs, snap, repo_root, scope=scope)

    fdir = repo_root / ".qsf" / "findings"
    findings = [read_json(p) for p in sorted(fdir.glob("FD-*.json"))] if fdir.is_dir() else []

    if as_json:
        out = dict(gate)
        out["findings"] = findings
        out["source_snapshot"] = snap
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if gate["verdict"] in ("PASS", "PASS_WITH_FALLBACK") else 2

    lines = [
        f"# QSF Test Report ({mode})",
        f"- Snapshot: `{snap['commit'][:12]}` dirty=`{snap['dirty']}` tree=`{snap['tree_sha'][:12]}`",
        f"- Verdict: **{gate['verdict']}**",
        f"- Failed commands: {gate['failed_commands'] or 'none'}",
        f"- Failed P0 items: {len(gate['failed_p0'])}",
        "",
        "| 维度 | Cov_d | 门禁(Cov_d) | 状态 | Exercised | Verified | StrongVerified |",
        "|---|---:|---:|---|---:|---:|---:|",
    ]
    for dim, m in sorted(gate["dim_metrics"].items()):
        thr = f">={m['min_cov']*100:.0f}%" if m["min_cov"] is not None else "-"
        st = "PASS" if m["pass"] else "FAIL"
        lines.append(f"| {dim} | {m['cov_d']*100:.1f}% | {thr} | {st} | {m['exercised']*100:.1f}% | {m['verified']*100:.1f}% | {m['strong_verified']*100:.1f}% |")
    if gate["residual_risk"] is not None:
        lines.append(f"\n- Residual Risk: {gate['residual_risk']} (max: {gate.get('max_residual_risk')})")
    lines.append(f"- Exempt (P2) items: {gate['exempt_count']}")
    lines.append(f"- Findings: {len(findings)}")
    print("\n".join(lines))
    return 0 if gate["verdict"] in ("PASS", "PASS_WITH_FALLBACK") else 2


def cmd_judge_log(repo_root: Path, args: argparse.Namespace) -> int:
    qdir = ensure_qsf_dir(repo_root)
    final_verdict = args.verdict
    needs_second = args.verdict in ("no", "uncertain")
    if needs_second:
        if not args.second_verdict:
            final_verdict = "pending_second_review"
        elif args.second_verdict != args.verdict:
            final_verdict = "uncertain"
    rec = {
        "at": now_iso(),
        "check_id": args.check_id,
        "verdict_1": args.verdict,
        "verdict_2": args.second_verdict,
        "final_verdict": final_verdict,
        "evidence": list(args.evidence),
        "notes": args.notes or "",
    }
    with open(qdir / "judge-log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps({"ok": True, "record": rec}, indent=2, ensure_ascii=False))
    return 0


def _dispatch_gtp(gtp_args: Sequence[str]) -> int:
    gtp_file = Path(__file__).resolve().parent / "qsf_gtp.py"
    if not gtp_file.is_file():
        print(json.dumps({"ok": False, "error": "optional qsf_gtp.py not bundled in this SKILL"}))
        return 1
    spec = importlib.util.spec_from_file_location("qsf_gtp", str(gtp_file))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return int(mod.main(gtp_args))


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qsf_rt.py", description="qa-skill-forge clean-clone runtime")
    p.add_argument("--skill-dir", default=None, help="Override SKILL directory")
    p.add_argument("--repo-root", default=None, help="Override target repository root")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_q = sub.add_parser("quick", help="Single-call quick verification (freshness + scope + run + gate)")
    p_q.add_argument("--diff", default="HEAD", help="Git diff base ref (default: HEAD)")
    p_q.add_argument("--timeout", type=int, default=600)
    p_q.add_argument("--authorize", action="store_true", help="Grant host-side trust for scoped commands")
    p_q.add_argument("--allow-side-effect", action="store_true", help="Allow side_effect/unknown commands in worktree")
    p_q.add_argument("--isolate", choices=["auto", "worktree", "none"], default="auto")
    p_q.add_argument("--json", action="store_true")

    p_f = sub.add_parser("freshness", help="Check SKILL manifest fingerprints against repo")
    p_f.add_argument("--json", action="store_true")

    p_e = sub.add_parser("env", help="Check local tools and git snapshot")
    p_e.add_argument("--json", action="store_true")

    p_s = sub.add_parser("scope", help="Compute changed+untracked files and scoped items/commands")
    p_s.add_argument("--diff", default="HEAD")
    p_s.add_argument("--json", action="store_true")

    p_r = sub.add_parser("run", help="Run a manifest command by cmd-id or --raw with host trust & isolation")
    p_r.add_argument("cmd_id", nargs="?", default=None)
    p_r.add_argument("--raw", default=None)
    p_r.add_argument("--cwd", default=".")
    p_r.add_argument("--timeout", type=int, default=600)
    p_r.add_argument("--authorize", action="store_true", help="Grant host-side trust for this command")
    p_r.add_argument("--allow-side-effect", action="store_true", help="Allow side_effect/unknown command in worktree")
    p_r.add_argument("--isolate", choices=["auto", "worktree", "none"], default="auto")
    p_r.add_argument("--json", action="store_true")

    p_l = sub.add_parser("ledger", help="Read or mark coverage ledger")
    lsub = p_l.add_subparsers(dest="l_action", required=True)
    p_lm = lsub.add_parser("mark")
    p_lm.add_argument("uid")
    p_lm.add_argument("--oracle-ref", required=True)
    p_lm.add_argument("--status", choices=["pass", "fail", "skip", "error"], required=True)
    p_lm.add_argument("--evidence", nargs="+", required=True)
    p_lm.add_argument("--binding-id", default="B-01")
    p_lm.add_argument("--mode", choices=["dedicated_case", "assertion_trace", "suite_only"], default="dedicated_case")
    p_lm.add_argument("--test-case", default=None)
    p_lm.add_argument("--run-id", default=None)
    p_lm.add_argument("--receipt", action="store_true")
    p_ls = lsub.add_parser("show")
    p_ls.add_argument("--gaps", action="store_true")
    p_ls.add_argument("--json", action="store_true")

    p_fn = sub.add_parser("finding", help="Manage findings in .qsf/findings/")
    fsub = p_fn.add_subparsers(dest="f_action", required=True)
    p_fnew = fsub.add_parser("new")
    p_fnew.add_argument("--title", required=True)
    p_fnew.add_argument("--category", required=True)
    p_fnew.add_argument("--severity", choices=["S1", "S2", "S3", "S4"], required=True)
    p_fnew.add_argument("--expected", required=True)
    p_fnew.add_argument("--actual", required=True)
    p_fnew.add_argument("--files", nargs="+", required=True)
    p_fnew.add_argument("--repro", nargs="+", required=True)
    p_fnew.add_argument("--evidence", nargs="+", required=True)
    p_fnew.add_argument("--symptom", default=None)
    p_fnew.add_argument("--oracle-ref", default=None)
    p_fnew.add_argument("--oracle-level", default=None)
    p_fnew.add_argument("--confidence", type=float, default=0.8)
    fsub.add_parser("list")
    p_fupd = fsub.add_parser("update")
    p_fupd.add_argument("id")
    p_fupd.add_argument("--status", choices=["new", "confirmed", "false_positive", "wontfix"], required=True)

    p_rep = sub.add_parser("report", help="Generate unified GatePass report")
    p_rep.add_argument("--mode", choices=["quick", "release"], default="release")
    p_rep.add_argument("--diff", default="HEAD")
    p_rep.add_argument("--json", action="store_true")

    p_jl = sub.add_parser("judge-log", help="Record O7 LLM/VLM judge decision")
    p_jl.add_argument("--check-id", required=True)
    p_jl.add_argument("--verdict", choices=["yes", "no", "uncertain"], required=True)
    p_jl.add_argument("--second-verdict", choices=["yes", "no", "uncertain"], default=None)
    p_jl.add_argument("--evidence", nargs="+", required=True)
    p_jl.add_argument("--notes", default="")

    p_gtp = sub.add_parser("gtp", help="Game Test Port tools (delegates to sibling qsf_gtp.py)")
    p_gtp.add_argument("gtp_args", nargs=argparse.REMAINDER)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    skill_dir = locate_skill_dir(args.skill_dir)
    repo_root = locate_repo_root(skill_dir, args.repo_root)

    if args.cmd == "freshness":
        return cmd_freshness(skill_dir, repo_root, args.json)
    if args.cmd == "env":
        return cmd_env(repo_root, args.json)
    if args.cmd == "scope":
        _, policy, universe, index_data, _ = _load_bundle(skill_dir)
        sc = compute_scope(repo_root, args.diff, index_data, policy, universe)
        print(json.dumps(sc, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "quick":
        return cmd_quick(skill_dir, repo_root, args.diff, args.timeout, args.json, authorize=args.authorize, allow_side_effect=args.allow_side_effect, isolate=args.isolate)
    if args.cmd == "run":
        manifest, policy, universe, _, bindings = _load_bundle(skill_dir)
        if args.raw:
            env_vars, raw_c = _split_env(args.raw)
            cid, cwd = "cmd-99", args.cwd
        else:
            centry = next((c for c in manifest.get("commands", []) if c["id"] == args.cmd_id), None)
            if not centry:
                print(json.dumps({"ok": False, "error": f"unknown cmd_id: {args.cmd_id}"}))
                return 1
            cid, raw_c, cwd, env_vars = centry["id"], centry["cmd"], centry.get("cwd", "."), centry.get("env_vars", {})
        code, rec, tail = _execute_command_record(repo_root, cid, raw_c, cwd, env_vars, args.timeout, authorize=args.authorize, allow_side_effect=args.allow_side_effect, isolate=args.isolate)
        if code != 0:
            print(json.dumps({"ok": False, **rec}, indent=2, ensure_ascii=False))
            return code
        ledger = _load_ledger(repo_root, manifest)
        _update_ledger_from_run(repo_root, policy, universe, bindings, ledger, rec)
        out = {"ok": rec["exit"] == 0, "run_id": rec["run_id"], "cmd_id": cid, "exit": rec["exit"], "duration_s": rec["duration_s"], "cases_count": len(rec["cases"])}
        if rec["exit"] != 0:
            out["failure_tail"] = "\n".join(tail.splitlines()[-50:])
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if rec["exit"] == 0 else 2
    if args.cmd == "ledger":
        if args.l_action == "mark":
            return cmd_ledger_mark(skill_dir, repo_root, args)
        manifest, policy, universe, _, bindings = _load_bundle(skill_dir)
        ledger = _load_ledger(repo_root, manifest)
        snap = capture_source_snapshot(repo_root)
        items = [it for it in universe.get("items", []) if not it.get("exempt")]
        rows = []
        for it in items:
            ev = evaluate_uid(it["uid"], bindings.get(it["uid"], []), ledger.get("items", {}).get(it["uid"]), policy, snap, repo_root)
            if args.gaps and ev["c"] >= it["required_c"]:
                continue
            rows.append({"uid": it["uid"], "dim": it["dim"], "c": ev["c"], "required_c": it["required_c"], "strong_verified": ev["strong_verified"], "risk_refs": it.get("risk_refs", [])})
        print(json.dumps({"items": rows}, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "finding":
        return cmd_finding(skill_dir, repo_root, args)
    if args.cmd == "report":
        return cmd_report(skill_dir, repo_root, args.mode, args.diff, args.json)
    if args.cmd == "judge-log":
        return cmd_judge_log(repo_root, args)
    if args.cmd == "gtp":
        return _dispatch_gtp(args.gtp_args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
