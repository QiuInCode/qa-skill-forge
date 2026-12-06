"""Clean-clone runtime evaluation engine (Python >= 3.8 compatible, stdlib only).

Handles:
- Deterministic source_snapshot (commit, dirty, tree_sha via temporary git index) & full equality
- Deterministic file & command-dependency fingerprinting (compute_cmd_deps_sha)
- Scope classification (git diff UNION git ls-files --others --exclude-standard)
- Strict AST control-flow proof for dedicated_case & AST semantic check for mechanical expectations
- Binding scoring & per-binding full-snapshot decay (dedicated_case / assertion_trace / suite_only)
- Order-independent multi-binding UID aggregation with StrongVerified tracking
- Schema-clean `bindings:verify` candidate verification
- Unified GatePass(mode, scope) with mandatory P0 StrongVerified enforcement on release
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_LINE_RANGE_RE = re.compile(r"^(.+)#L(\d+)(?:-L(\d+))?$")
_STRONG_LEVELS = frozenset({"O2", "O3", "O4", "O5"})
_IGNORED_WALK_PARTS = frozenset({".git", "node_modules", ".qsf", "__pycache__", ".venv"})
_BINDING_SCHEMA_KEYS = (
    "binding_id",
    "uid",
    "required",
    "cmd_id",
    "env_vars",
    "test_file",
    "test_name_pattern",
    "assertion_ref",
    "test_body_ref",
    "oracle_ref",
    "verified_expectation_sha256",
    "verified_test_sha256",
    "mode",
)
_CMP_OP_MAP = {
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.GtE: ">=",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.Lt: "<",
}
_INVERT_OP = {
    "==": "==",
    "!=": "!=",
    ">=": "<=",
    "<=": ">=",
    ">": "<",
    "<": ">",
}
_UNITTEST_CMP_METHODS = {
    "assertEqual": "==",
    "assertNotEqual": "!=",
    "assertGreaterEqual": ">=",
    "assertLessEqual": "<=",
    "assertGreater": ">",
    "assertLess": "<",
}


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def normalize_expectation_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def compute_expectation_sha256(text: str) -> str:
    return sha256_text(normalize_expectation_text(text))


def snapshots_equal(a: Any, b: Any) -> bool:
    """Compare two source_snapshot dicts strictly on (commit, dirty, tree_sha)."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    c1, d1, t1 = a.get("commit"), a.get("dirty"), a.get("tree_sha")
    c2, d2, t2 = b.get("commit"), b.get("dirty"), b.get("tree_sha")
    if not (isinstance(c1, str) and c1 and isinstance(t1, str) and t1 and isinstance(d1, bool)):
        return False
    if not (isinstance(c2, str) and c2 and isinstance(t2, str) and t2 and isinstance(d2, bool)):
        return False
    return c1 == c2 and d1 is d2 and t1 == t2


def compute_files_sha256(repo_root: Path, rel_paths: Sequence[str]) -> str:
    """Deterministic SHA-256 over sorted (relpath, raw bytes) pairs."""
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
    """Expand file/glob patterns relative to repo_root deterministically."""
    expanded: set[str] = set()
    for pat in patterns:
        eff_pat = f"{pat}/*" if pat.endswith("/**") else pat
        if any(ch in eff_pat for ch in ("*", "?", "[")):
            for match in repo_root.glob(eff_pat):
                if not match.is_file():
                    continue
                rel = match.relative_to(repo_root)
                if any(part in _IGNORED_WALK_PARTS for part in rel.parts):
                    continue
                expanded.add(rel.as_posix())
        else:
            expanded.add(Path(pat).as_posix())
    return sorted(expanded)


def compute_cmd_deps_sha(
    repo_root: Path,
    fingerprints: Dict[str, Any],
    cmd_deps: Sequence[str],
) -> str:
    """Compute canonical command-dependency fingerprint from manifest fingerprint groups."""
    patterns: List[str] = []
    for grp in sorted(set(cmd_deps)):
        ginfo = fingerprints.get(grp)
        if not isinstance(ginfo, dict):
            return f"sha256:MISSING_GROUP:{grp}"
        patterns.extend(ginfo.get("files", []))
    files = expand_repo_globs(repo_root, patterns)
    return compute_files_sha256(repo_root, files)


def compute_staging_sha256(staging_dir: Path) -> str:
    """Non-self-referential SHA-256 over all files inside staging_dir."""
    rel_paths = [
        p.relative_to(staging_dir).as_posix()
        for p in sorted(staging_dir.rglob("*"))
        if p.is_file()
    ]
    return compute_files_sha256(staging_dir, rel_paths)


def parse_line_ref(ref: str) -> Tuple[str, int, int]:
    m = _LINE_RANGE_RE.match(ref)
    if not m:
        raise ValueError(f"invalid line reference '{ref}' (expected path#Lstart[-Lend])")
    rel = m.group(1)
    start = int(m.group(2))
    end = int(m.group(3)) if m.group(3) else start
    return rel, start, end


def compute_test_block_sha256(repo_root: Path, test_ref: str) -> str:
    """Compute normalized content hash of the bound test/assertion lines."""
    rel, start, end = parse_line_ref(test_ref)
    full = repo_root / rel
    if not full.is_file():
        return "sha256:MISSING"
    lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
    if start < 1 or end > len(lines) or end < start:
        return "sha256:OUT_OF_RANGE"
    snippet = "\n".join(line.strip() for line in lines[start - 1 : end])
    return sha256_text(snippet)


def capture_source_snapshot(repo_root: Path) -> Dict[str, Any]:
    """Capture exact (commit, dirty, tree_sha) without mutating .git/index."""
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=str(repo_root), text=True
    ).strip()
    porcelain = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=str(repo_root), text=True
    )
    dirty = bool(porcelain.strip())
    if not dirty:
        tree_sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=str(repo_root), text=True
        ).strip()
        return {"commit": commit, "dirty": False, "tree_sha": tree_sha}

    fd, tmp_index = tempfile.mkstemp(prefix="qsf-index-")
    os.close(fd)
    try:
        os.unlink(tmp_index)
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = tmp_index
        subprocess.check_call(["git", "read-tree", "HEAD"], cwd=str(repo_root), env=env)
        subprocess.check_call(["git", "add", "-A"], cwd=str(repo_root), env=env)
        tree_sha = subprocess.check_output(
            ["git", "write-tree"], cwd=str(repo_root), env=env, text=True
        ).strip()
    finally:
        if os.path.exists(tmp_index):
            os.unlink(tmp_index)
    return {"commit": commit, "dirty": True, "tree_sha": tree_sha}


def collect_changed_files(repo_root: Path, base_ref: str = "HEAD") -> List[str]:
    """Return sorted union of tracked diff against base_ref and untracked non-ignored files."""
    diff_out = subprocess.check_output(
        ["git", "diff", "--name-only", base_ref], cwd=str(repo_root), text=True
    )
    untracked_out = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=str(repo_root), text=True
    )
    files = set()
    for chunk in (diff_out, untracked_out):
        for line in chunk.splitlines():
            p = line.strip()
            if p:
                files.add(p)
    return sorted(files)


def compute_scope(
    repo_root: Path,
    base_ref: str,
    index_data: Dict[str, Any],
    policy_data: Dict[str, Any],
    universe_data: Dict[str, Any],
) -> Dict[str, Any]:
    """Classify changed+untracked files into mapped / known_non_test / unmapped and derive quick scope."""
    changed = collect_changed_files(repo_root, base_ref=base_ref)
    quick_gate = policy_data.get("gates", {}).get("quick", {})
    non_test_globs = quick_gate.get("non_test_globs", [])
    modules = index_data.get("modules", [])

    mapped_files: List[str] = []
    known_non_test_files: List[str] = []
    unmapped_files: List[str] = []
    touched_modules: set[str] = set()
    scoped_commands: set[str] = set()

    for rel in changed:
        matched_mod = False
        for mod in modules:
            globs = mod.get("globs", [])
            if any(fnmatch.fnmatch(rel, g) for g in globs):
                matched_mod = True
                touched_modules.add(mod["id"])
                for cmd_id in mod.get("commands", []):
                    scoped_commands.add(cmd_id)
        if matched_mod:
            mapped_files.append(rel)
        elif any(fnmatch.fnmatch(rel, g) for g in non_test_globs):
            known_non_test_files.append(rel)
        else:
            unmapped_files.append(rel)

    risks = policy_data.get("risks", {})
    scoped_items: List[str] = []
    scoped_p0_items: List[str] = []
    scoped_dims: set[str] = set()

    for item in universe_data.get("items", []):
        if item.get("exempt"):
            continue
        item_mods = set(item.get("module_refs", []))
        item_deps = set(item.get("deps_files", []))
        if (item_mods & touched_modules) or (item_deps & set(mapped_files)):
            uid = item["uid"]
            scoped_items.append(uid)
            scoped_dims.add(item["dim"])
            if any(risks.get(rid, {}).get("tier") == "P0" for rid in item.get("risk_refs", [])):
                scoped_p0_items.append(uid)

    if unmapped_files:
        for fc in quick_gate.get("fallback_commands", []):
            scoped_commands.add(fc)

    return {
        "changed_files": changed,
        "mapped_files": mapped_files,
        "known_non_test_files": known_non_test_files,
        "unmapped_files": unmapped_files,
        "touched_modules": sorted(touched_modules),
        "scoped_commands": sorted(scoped_commands),
        "scoped_items": sorted(scoped_items),
        "scoped_p0_items": sorted(scoped_p0_items),
        "scoped_dims": sorted(scoped_dims),
    }


def base_c_for_oracle(level: str, oracle_source: str, calibrated: bool = False) -> float:
    """Unified DESIGN.md §11.1 + §11.3 scoring rule."""
    if oracle_source == "disputed":
        return 0.0
    if level == "O1":
        return 0.3
    if level in _STRONG_LEVELS:
        c = 1.0
    elif level == "O6":
        c = 0.7
    elif level == "O7":
        c = 0.7 if calibrated else 0.5
    elif level == "O8":
        c = 1.0
    else:
        c = 0.0
    if oracle_source == "implementation":
        c = min(c, 0.7)
    return c


def _find_python_test_function(tree: ast.Module, test_name_pattern: str) -> Optional[ast.AST]:
    """Resolve `func`, `Class.func`, or `Class::func` inside a parsed module."""
    norm = test_name_pattern.replace("::", ".")
    parts = [p for p in norm.split(".") if p]
    if not parts:
        return None
    if len(parts) >= 2:
        cls_name, fn_name = parts[-2], parts[-1]
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == fn_name:
                        return sub
        return None
    fn_name = parts[0]
    matches: List[ast.AST] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fn_name:
            matches.append(node)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == fn_name:
                    matches.append(sub)
    return matches[0] if len(matches) == 1 else None


def _stmt_has_early_exit(stmt: ast.AST) -> Optional[str]:
    """Walk stmt without entering nested def/class to detect return/yield/skip calls."""
    stack: List[ast.AST] = [stmt]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(cur, ast.Return):
            return f"early return at L{cur.lineno}"
        if isinstance(cur, (ast.Yield, ast.YieldFrom)):
            return f"yield at L{cur.lineno}"
        if isinstance(cur, ast.Call):
            fn_repr = ""
            if isinstance(cur.func, ast.Attribute):
                fn_repr = cur.func.attr
            elif isinstance(cur.func, ast.Name):
                fn_repr = cur.func.id
            if fn_repr in ("skipTest", "skip", "xfail"):
                return f"dynamic skip call '{fn_repr}' at L{cur.lineno}"
        stack.extend(ast.iter_child_nodes(cur))
    return None


def check_dedicated_python_case(
    repo_root: Path,
    test_file: str,
    test_name_pattern: str,
    assertion_start: int,
    assertion_end: Optional[int] = None,
) -> Tuple[bool, str]:
    """Strict straight-line AST proof that every normal passing path of the test executes the assertion.

    Requires:
    1. Assertion is a direct top-level statement in target_fn.body (NOT inside any
       if / for / async for / while / try / with / match / nested def / comprehension).
    2. Assertion statement contains no short-circuit BoolOp or ternary IfExp.
    3. No preceding statement in target_fn.body contains return, yield, or skip/skipTest.
    """
    a_end = assertion_end if assertion_end is not None else assertion_start
    full = repo_root / test_file
    if not full.is_file():
        return False, f"test file not found: {test_file}"
    try:
        tree = ast.parse(full.read_text(encoding="utf-8"), filename=test_file)
    except SyntaxError as exc:
        return False, f"syntax error in {test_file}: {exc}"

    target_fn = _find_python_test_function(tree, test_name_pattern)
    if target_fn is None or not isinstance(target_fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False, f"unique test function '{test_name_pattern}' not found in {test_file}"

    fn_start = target_fn.lineno
    fn_end = getattr(target_fn, "end_lineno", fn_start)
    if not (fn_start <= assertion_start <= a_end <= fn_end):
        return False, f"assertion L{assertion_start}-L{a_end} is outside function '{test_name_pattern}' (L{fn_start}-L{fn_end})"

    compound_types = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.Try,
        ast.With,
        ast.AsyncWith,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
    )
    if hasattr(ast, "Match"):
        compound_types = compound_types + (ast.Match,)  # type: ignore[attr-defined]
    if hasattr(ast, "TryStar"):
        compound_types = compound_types + (ast.TryStar,)  # type: ignore[attr-defined]

    overlapping: List[Tuple[int, ast.stmt]] = []
    for idx, stmt in enumerate(target_fn.body):
        s_start = stmt.lineno
        s_end = getattr(stmt, "end_lineno", s_start)
        if not (s_end < assertion_start or s_start > a_end):
            overlapping.append((idx, stmt))

    if len(overlapping) != 1:
        return (
            False,
            f"assertion L{assertion_start}-L{a_end} must map to exactly 1 top-level statement in '{test_name_pattern}' (found {len(overlapping)})",
        )

    target_idx, target_stmt = overlapping[0]
    t_start = target_stmt.lineno
    t_end = getattr(target_stmt, "end_lineno", t_start)
    if isinstance(target_stmt, compound_types):
        return (
            False,
            f"assertion L{assertion_start}-L{a_end} is inside compound block '{type(target_stmt).__name__}' at L{t_start}; use assertion_trace with receipt",
        )
    if t_start != assertion_start or t_end != a_end:
        return (
            False,
            f"assertion L{assertion_start}-L{a_end} does not match exact top-level statement span L{t_start}-L{t_end}",
        )
    is_assert_stmt = isinstance(target_stmt, ast.Assert) or (
        isinstance(target_stmt, ast.Expr) and isinstance(target_stmt.value, ast.Call)
    )
    if not is_assert_stmt:
        return (
            False,
            f"target statement at L{t_start} ({type(target_stmt).__name__}) is not an assertion or call",
        )
    target_exit = _stmt_has_early_exit(target_stmt)
    if target_exit is not None:
        return False, f"target statement contains {target_exit}"

    # Disallow conditional/short-circuit constructs inside the assertion statement itself
    for node in ast.walk(target_stmt):
        if isinstance(node, ast.BoolOp):
            return False, f"short-circuit boolean expression inside assertion at L{node.lineno}"
        if isinstance(node, ast.IfExp):
            return False, f"conditional expression (IfExp) inside assertion at L{node.lineno}"
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda)):
            return False, f"deferred/comprehension expression inside assertion at L{node.lineno}"

    # Verify no preceding statement can exit or skip before reaching target_stmt
    for prev_stmt in target_fn.body[:target_idx]:
        reason = _stmt_has_early_exit(prev_stmt)
        if reason is not None:
            return False, f"{reason} precedes assertion at L{assertion_start}"

    return True, "ok"


def _extract_literal(node: ast.AST) -> Tuple[bool, Any]:
    """Extract constant literal including negative numbers (e.g. -5)."""
    if isinstance(node, ast.Constant):
        return True, node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.USub, ast.UAdd))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        val = node.operand.value
        return True, (-val if isinstance(node.op, ast.USub) else val)
    return False, None


def _values_strictly_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return bool(a == b)


def _check_compare_expr(expr: ast.AST, expected_op: str, expected_val: Any, target_hint: Optional[str]) -> Tuple[str, str]:
    """Evaluate a boolean expression expected to assert `<subject> <expected_op> <expected_val>`."""
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return "mismatch", "negated assertion (`not ...`) contradicts positive expectation"
    if isinstance(expr, ast.BoolOp):
        return "mismatch", "compound boolean expression (`and`/`or`) cannot be mechanically verified"
    if not isinstance(expr, ast.Compare) or len(expr.ops) != 1 or len(expr.comparators) != 1:
        return "delegated_h2", "non-comparison expression delegated to H2 review"

    op_str = _CMP_OP_MAP.get(type(expr.ops[0]))
    if op_str is None:
        return "delegated_h2", f"unsupported comparison operator {type(expr.ops[0]).__name__}"

    lhs, rhs = expr.left, expr.comparators[0]
    l_is_lit, l_val = _extract_literal(lhs)
    r_is_lit, r_val = _extract_literal(rhs)

    if l_is_lit and r_is_lit:
        return "mismatch", "constant-vs-constant tautology does not test subject under test"
    if not l_is_lit and not r_is_lit:
        return "delegated_h2", "non-literal expected value delegated to H2 review"

    if r_is_lit:
        eff_op, actual_val, subject = op_str, r_val, lhs
    else:
        eff_op, actual_val, subject = _INVERT_OP[op_str], l_val, rhs

    if target_hint:
        subj_src = ast.unparse(subject) if hasattr(ast, "unparse") else ""
        if target_hint not in subj_src:
            return "mismatch", f"subject {subj_src!r} does not reference expected target {target_hint!r}"

    if eff_op != expected_op:
        return "mismatch", f"operator mismatch: assertion checks '{eff_op}', expectation requires '{expected_op}'"
    if not _values_strictly_equal(actual_val, expected_val):
        return "mismatch", f"value mismatch: assertion checks {actual_val!r}, expectation requires {expected_val!r}"
    return "matched", f"verified AST comparison `{eff_op} {expected_val!r}`"


def check_mechanical_assertion_ast(
    assertion_src: str,
    mech: Dict[str, Any],
    is_python: bool = True,
) -> Tuple[str, str]:
    """Parse Python assertion AST to verify semantic alignment with mechanical_check.

    Returns ("matched" | "mismatch" | "delegated_h2", message).
    """
    expected_op = mech.get("op")
    expected_val = mech.get("value")
    target_hint = mech.get("target")
    if expected_op is None:
        return "delegated_h2", "no mechanical constraint defined"
    if not is_python:
        return "delegated_h2", "non-Python assertion delegated to H2 review"

    try:
        mod = ast.parse(textwrap.dedent(assertion_src))
    except SyntaxError:
        return "delegated_h2", "assertion snippet not a standalone Python statement; delegated to H2 review"

    if len(mod.body) != 1:
        return "delegated_h2", "multi-statement snippet delegated to H2 review"

    stmt = mod.body[0]
    if isinstance(stmt, ast.Assert):
        return _check_compare_expr(stmt.test, expected_op, expected_val, target_hint)

    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
        method = call.func.attr if isinstance(call.func, ast.Attribute) else (
            call.func.id if isinstance(call.func, ast.Name) else ""
        )
        if method == "assertFalse":
            return "mismatch", "assertFalse contradicts positive expectation"
        if method == "assertTrue" and len(call.args) >= 1:
            return _check_compare_expr(call.args[0], expected_op, expected_val, target_hint)
        if method in _UNITTEST_CMP_METHODS and len(call.args) >= 2:
            m_op = _UNITTEST_CMP_METHODS[method]
            fake_cmp = ast.Compare(
                left=call.args[0],
                ops=[{v: k() for k, v in _CMP_OP_MAP.items()}[m_op]],
                comparators=[call.args[1]],
            )
            return _check_compare_expr(fake_cmp, expected_op, expected_val, target_hint)
        return "delegated_h2", f"custom assertion helper '{method}' delegated to H2 review"

    return "delegated_h2", f"unsupported assertion statement '{type(stmt).__name__}' delegated to H2 review"


def compute_binding_approval_key(
    *,
    binding_id: str,
    uid: str,
    oracle_ref: str,
    expectation_sha256: str,
    test_sha256: str,
    test_file: str,
    test_name_pattern: str,
    assertion_ref: str,
) -> str:
    """Canonical fingerprint binding an H2 semantic approval to exact expectation, assertion body, and target case."""
    payload = json.dumps(
        {
            "binding_id": binding_id,
            "uid": uid,
            "oracle_ref": oracle_ref,
            "expectation_sha256": expectation_sha256,
            "test_sha256": test_sha256,
            "test_file": test_file,
            "test_name_pattern": test_name_pattern,
            "assertion_ref": assertion_ref,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return sha256_text(payload)


def _is_binding_h2_approved(
    approval_key: str,
    h2_approved_bindings: Optional[Iterable[Any]],
) -> bool:
    """Match ONLY exact approval_key digests or full 8-field semantic approval dicts (NEVER bare binding_id strings)."""
    if not h2_approved_bindings:
        return False
    for entry in h2_approved_bindings:
        if isinstance(entry, str):
            if entry == approval_key and entry.startswith("sha256:") and len(entry) == 71:
                return True
        elif isinstance(entry, dict):
            if entry.get("approval_key") == approval_key:
                # Re-verify fields if present so tampering with fields cannot bypass key
                req_keys = (
                    "binding_id", "uid", "oracle_ref", "expectation_sha256",
                    "test_sha256", "test_file", "test_name_pattern", "assertion_ref",
                )
                if all(isinstance(entry.get(k), str) and entry.get(k) for k in req_keys):
                    recomputed = compute_binding_approval_key(**{k: entry[k] for k in req_keys})
                    if recomputed == approval_key:
                        return True
                elif set(entry.keys()) == {"approval_key"}:
                    return True
            else:
                req_keys = (
                    "binding_id", "uid", "oracle_ref", "expectation_sha256",
                    "test_sha256", "test_file", "test_name_pattern", "assertion_ref",
                )
                if all(isinstance(entry.get(k), str) and entry.get(k) for k in req_keys):
                    if compute_binding_approval_key(**{k: entry[k] for k in req_keys}) == approval_key:
                        return True
    return False


def match_run_case(
    cases: Sequence[Dict[str, Any]],
    test_file: str,
    test_name_pattern: str,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Match target case strictly: exact full ID first; bare method name ONLY when uniquely matched in `test_file`."""
    exact = [
        c for c in cases
        if c.get("test_file") == test_file and c.get("test_name") == test_name_pattern
    ]
    if len(exact) == 1:
        return exact[0], "ok"
    if len(exact) > 1:
        return None, "ambiguous_target_case"

    if "::" not in test_name_pattern:
        suffix = f"::{test_name_pattern}"
        legacy = [
            c for c in cases
            if c.get("test_file") == test_file and str(c.get("test_name", "")).endswith(suffix)
        ]
        if len(legacy) == 1:
            return legacy[0], "ok"
        if len(legacy) > 1:
            return None, "ambiguous_target_case"

    return None, "target_case_not_in_run"


def verify_binding_candidate(
    candidate: Dict[str, Any],
    policy: Dict[str, Any],
    run_record: Dict[str, Any],
    current_snapshot: Dict[str, Any],
    repo_root: Path,
    h2_approved_bindings: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    """Verify a `bindings:verify` candidate and emit a schema-clean binding (DESIGN.md v1.8)."""
    errors: List[str] = []
    bid = candidate["binding_id"]
    uid = candidate["uid"]
    oracle_ref = candidate["oracle_ref"]
    oracle = policy.get("oracles", {}).get(oracle_ref)
    if oracle is None:
        return {"ok": False, "status": "rejected", "errors": [f"unknown oracle_ref '{oracle_ref}'"]}

    # 0. Candidate run_id must match supplied run_record
    cand_run_id = candidate.get("run_id")
    if not cand_run_id or cand_run_id != run_record.get("run_id"):
        errors.append(f"candidate run_id {cand_run_id!r} does not match run_record run_id {run_record.get('run_id')!r}")

    # 1. File, same-file invariant, and assertion_ref bounds
    try:
        a_file, a_start, a_end = parse_line_ref(candidate["assertion_ref"])
    except ValueError as exc:
        return {"ok": False, "status": "rejected", "errors": [str(exc)]}

    if a_file != candidate["test_file"]:
        errors.append(
            f"assertion_ref file '{a_file}' must match candidate test_file '{candidate['test_file']}'"
        )

    test_body_ref = candidate.get("test_body_ref")
    if test_body_ref:
        try:
            tb_file, tb_start, tb_end = parse_line_ref(test_body_ref)
            if tb_file != candidate["test_file"]:
                errors.append(f"test_body_ref file '{tb_file}' must match test_file '{candidate['test_file']}'")
            elif not (tb_start <= a_start and a_end <= tb_end):
                errors.append(f"assertion_ref L{a_start}-L{a_end} must lie within test_body_ref L{tb_start}-L{tb_end}")
        except ValueError as exc:
            errors.append(str(exc))

    full_test = repo_root / a_file
    if not full_test.is_file():
        return {"ok": False, "status": "rejected", "errors": errors + [f"test file not found: {a_file}"]}
    file_lines = full_test.read_text(encoding="utf-8", errors="replace").splitlines()
    if a_start < 1 or a_end > len(file_lines):
        return {
            "ok": False,
            "status": "rejected",
            "errors": errors + [f"assertion_ref out of range: {candidate['assertion_ref']}"],
        }
    assertion_src = "\n".join(file_lines[a_start - 1 : a_end])

    # 2. Strict straight-line control-flow proof for dedicated_case
    mode = candidate.get("mode", "dedicated_case")
    inferred_body_ref: Optional[str] = None
    if mode == "dedicated_case":
        if a_file.endswith(".py"):
            cf_ok, cf_msg = check_dedicated_python_case(
                repo_root, a_file, candidate["test_name_pattern"], a_start, a_end
            )
            if not cf_ok:
                errors.append(f"dedicated_case static check failed: {cf_msg}")
            else:
                try:
                    py_tree = ast.parse(full_test.read_text(encoding="utf-8"), filename=a_file)
                    tfn = _find_python_test_function(py_tree, candidate["test_name_pattern"])
                    if tfn is not None:
                        inferred_body_ref = f"{a_file}#L{tfn.lineno}-L{getattr(tfn, 'end_lineno', tfn.lineno)}"
                except SyntaxError:
                    pass
        else:
            errors.append(
                f"cannot statically prove dedicated_case reachability for non-Python file '{a_file}'; use mode='assertion_trace' with receipt"
            )

    # 3. Full snapshot (commit, dirty, tree_sha), exact (cmd_id, env_vars), AND target case executed & passed
    if not snapshots_equal(run_record.get("source_snapshot"), current_snapshot):
        errors.append("run_id source_snapshot (commit/dirty/tree_sha) does not match current repository snapshot")
    if run_record.get("cmd_id") != candidate.get("cmd_id"):
        errors.append(f"run_id cmd_id {run_record.get('cmd_id')!r} != candidate cmd_id {candidate.get('cmd_id')!r}")
    if (run_record.get("env_vars") or {}) != (candidate.get("env_vars") or {}):
        errors.append("run_id env_vars do not match candidate env_vars")

    matched_case, match_status = match_run_case(
        run_record.get("cases", []),
        candidate["test_file"],
        candidate["test_name_pattern"],
    )
    if matched_case is None:
        if match_status == "ambiguous_target_case":
            errors.append(
                f"target test case ({candidate['test_file']}::{candidate['test_name_pattern']}) matched multiple cases in run '{run_record.get('run_id')}'; specify full Class::method identifier"
            )
        else:
            errors.append(
                f"target test case ({candidate['test_file']}::{candidate['test_name_pattern']}) was NOT executed in run '{run_record.get('run_id')}'"
            )
    elif matched_case.get("status") != "pass":
        errors.append(f"target test case did not pass (status={matched_case.get('status')!r})")
    elif mode == "assertion_trace":
        expected_receipt = f"QSF_ASSERT_PASS:{uid}:{candidate['assertion_ref']}"
        if expected_receipt not in matched_case.get("assertion_receipts", []):
            errors.append(f"assertion_trace missing required receipt '{expected_receipt}'")

    # 4. Semantic AST expectation alignment check (non-parseable delegates to H2)
    needs_h2 = False
    mech = oracle.get("mechanical_check")
    if mech:
        status_ast, msg_ast = check_mechanical_assertion_ast(
            assertion_src, mech, is_python=a_file.endswith(".py")
        )
        if status_ast == "mismatch":
            errors.append(f"expectation mismatch: {msg_ast}")
        elif status_ast == "delegated_h2":
            needs_h2 = True
    else:
        needs_h2 = True

    if errors:
        return {"ok": False, "status": "rejected", "errors": errors}

    # Compute bound test block hash & semantic H2 approval key BEFORE checking H2 approval!
    effective_body_ref = test_body_ref or inferred_body_ref
    hash_target = effective_body_ref or candidate["assertion_ref"]
    live_test_sha = compute_test_block_sha256(repo_root, hash_target)
    approval_key = compute_binding_approval_key(
        binding_id=bid,
        uid=uid,
        oracle_ref=oracle_ref,
        expectation_sha256=oracle["expectation_sha256"],
        test_sha256=live_test_sha,
        test_file=candidate["test_file"],
        test_name_pattern=candidate["test_name_pattern"],
        assertion_ref=candidate["assertion_ref"],
    )

    if needs_h2 and not _is_binding_h2_approved(approval_key, h2_approved_bindings):
        return {
            "ok": False,
            "status": "pending_h2_review",
            "errors": [],
            "review_card": {
                "approval_key": approval_key,
                "binding_id": bid,
                "uid": uid,
                "oracle_ref": oracle_ref,
                "expectation_text": oracle.get("expectation_text", ""),
                "expectation_sha256": oracle["expectation_sha256"],
                "test_file": candidate["test_file"],
                "test_name_pattern": candidate["test_name_pattern"],
                "assertion_ref": candidate["assertion_ref"],
                "test_sha256": live_test_sha,
                "assertion_snippet": assertion_src,
            },
        }

    # Build schema-clean output (NEVER copy transient candidate fields like run_id)
    signed: Dict[str, Any] = {
        "binding_id": bid,
        "uid": uid,
        "required": bool(candidate["required"]),
        "cmd_id": candidate["cmd_id"],
        "env_vars": dict(candidate.get("env_vars") or {}),
        "test_file": candidate["test_file"],
        "test_name_pattern": candidate["test_name_pattern"],
        "assertion_ref": candidate["assertion_ref"],
        "oracle_ref": oracle_ref,
        "verified_expectation_sha256": oracle["expectation_sha256"],
        "verified_test_sha256": live_test_sha,
        "mode": mode,
    }
    if effective_body_ref:
        signed["test_body_ref"] = effective_body_ref
    # Guard against accidental extra keys
    signed = {k: v for k, v in signed.items() if k in _BINDING_SCHEMA_KEYS}
    return {"ok": True, "status": "verified", "binding": signed, "errors": []}


def score_single_binding(
    oracle: Dict[str, Any],
    binding: Dict[str, Any],
    binding_result: Dict[str, Any],
    current_snapshot: Dict[str, Any],
    repo_root: Path,
) -> Dict[str, Any]:
    """Derive effective (c, strong_verified, stale flags) for one binding using full snapshot equality."""
    run_status = binding_result.get("run_status", "not_run")
    if run_status != "pass":
        return {
            "c": 0.0,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": False,
            "stale_reason": f"run_{run_status}",
            "snapshot_match": False,
        }

    snap_ok = snapshots_equal(binding_result.get("source_snapshot"), current_snapshot)
    env_ok = (binding_result.get("env_vars") or {}) == (binding.get("env_vars") or {})

    exp_deps = oracle.get("expectation_deps", [])
    cur_exp_deps_sha = compute_files_sha256(repo_root, exp_deps) if exp_deps else oracle.get("expectation_deps_sha")
    exp_stale = bool(exp_deps) and (cur_exp_deps_sha != oracle.get("expectation_deps_sha"))

    exp_changed = binding.get("verified_expectation_sha256") != oracle.get("expectation_sha256")

    test_body_ref = binding.get("test_body_ref") or binding["assertion_ref"]
    cur_test_sha = compute_test_block_sha256(repo_root, test_body_ref)
    test_modified = binding.get("verified_test_sha256") != cur_test_sha

    if exp_stale:
        return {
            "c": 0.3,
            "strong_verified": False,
            "expectation_stale": True,
            "binding_stale": exp_changed or test_modified,
            "stale_reason": "expectation_deps_drifted",
            "snapshot_match": snap_ok and env_ok,
        }
    if exp_changed:
        return {
            "c": 0.3,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": True,
            "stale_reason": "expectation_changed",
            "snapshot_match": snap_ok and env_ok,
        }
    if test_modified:
        return {
            "c": 0.3,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": True,
            "stale_reason": "test_modified",
            "snapshot_match": snap_ok and env_ok,
        }

    mode = binding.get("mode", "dedicated_case")
    if mode == "assertion_trace" and not binding_result.get("has_assertion_receipt"):
        return {
            "c": 0.3,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": False,
            "stale_reason": "unverified_assertion",
            "snapshot_match": snap_ok and env_ok,
        }
    if mode == "suite_only":
        return {
            "c": 0.3,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": False,
            "stale_reason": "suite_only",
            "snapshot_match": snap_ok and env_ok,
        }

    c = base_c_for_oracle(
        oracle["level"],
        oracle["oracle_source"],
        calibrated=bool(oracle.get("calibrated", False)),
    )
    if not (snap_ok and env_ok):
        return {
            "c": min(c, 0.3),
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": False,
            "stale_reason": "snapshot_stale",
            "snapshot_match": False,
        }
    is_strong = (
        c >= 1.0
        and oracle["level"] in _STRONG_LEVELS
        and oracle["oracle_source"] == "intent"
    )
    return {
        "c": c,
        "strong_verified": is_strong,
        "expectation_stale": False,
        "binding_stale": False,
        "stale_reason": None,
        "snapshot_match": True,
    }


def evaluate_uid_ledger(
    uid: str,
    bindings: Sequence[Dict[str, Any]],
    ledger_item: Optional[Dict[str, Any]],
    policy: Dict[str, Any],
    current_snapshot: Dict[str, Any],
    repo_root: Path,
) -> Dict[str, Any]:
    """Order-independent per-binding full-snapshot evaluation & UID aggregation."""
    if not bindings:
        if ledger_item and ledger_item.get("suite_only_pass"):
            return {
                "uid": uid,
                "c": 0.3,
                "strong_verified": False,
                "expectation_stale": False,
                "binding_stale": False,
                "all_required_pass": False,
                "binding_details": {},
            }
        return {
            "uid": uid,
            "c": 0.0,
            "strong_verified": False,
            "expectation_stale": False,
            "binding_stale": False,
            "all_required_pass": False,
            "binding_details": {},
        }

    raw_results = (ledger_item or {}).get("binding_results", {})
    details: Dict[str, Dict[str, Any]] = {}
    req_cs: List[float] = []
    req_strong: List[bool] = []
    any_exp_stale = False
    any_bind_stale = False
    all_req_pass = True

    for b in sorted(bindings, key=lambda x: x["binding_id"]):
        bid = b["binding_id"]
        oracle = policy["oracles"][b["oracle_ref"]]
        res = raw_results.get(bid, {"run_status": "not_run"})
        scored = score_single_binding(oracle, b, res, current_snapshot, repo_root)
        details[bid] = {**scored, "required": bool(b.get("required", True)), "run_status": res.get("run_status", "not_run")}
        if b.get("required", True):
            req_cs.append(scored["c"])
            req_strong.append(scored["strong_verified"])
            any_exp_stale = any_exp_stale or scored["expectation_stale"]
            any_bind_stale = any_bind_stale or scored["binding_stale"]
            if (
                res.get("run_status") != "pass"
                or not scored["snapshot_match"]
                or scored["expectation_stale"]
                or scored["binding_stale"]
            ):
                all_req_pass = False

    agg_c = min(req_cs) if req_cs else 0.0
    agg_strong = bool(req_strong) and all(req_strong)
    return {
        "uid": uid,
        "c": agg_c,
        "strong_verified": agg_strong,
        "expectation_stale": any_exp_stale,
        "binding_stale": any_bind_stale,
        "all_required_pass": all_req_pass,
        "binding_details": details,
    }


def evaluate_gate(
    mode: str,
    policy: Dict[str, Any],
    universe: Dict[str, Any],
    test_bindings: Dict[str, List[Dict[str, Any]]],
    ledger: Dict[str, Any],
    command_runs: Dict[str, Dict[str, Any]],
    current_snapshot: Dict[str, Any],
    repo_root: Path,
    scope: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Unified GatePass(mode, scope) evaluator (DESIGN.md §12.3, clean-clone self-sufficient)."""
    gate_cfg = policy.get("gates", {}).get(mode, {})
    risks = policy.get("risks", {})
    items = [it for it in universe.get("items", []) if not it.get("exempt")]
    items_by_uid = {it["uid"]: it for it in items}

    ledger_items = ledger.get("items", {})
    evaluated: Dict[str, Dict[str, Any]] = {}
    for it in items:
        uid = it["uid"]
        evaluated[uid] = evaluate_uid_ledger(
            uid=uid,
            bindings=test_bindings.get(uid, []),
            ledger_item=ledger_items.get(uid),
            policy=policy,
            current_snapshot=current_snapshot,
            repo_root=repo_root,
        )

    policy_violations: List[str] = []
    unmapped_files: List[str] = []

    if mode == "quick":
        if scope is None:
            raise ValueError("scope is required when mode == 'quick'")
        unmapped_files = list(scope.get("unmapped_files", []))
        mapped_files = list(scope.get("mapped_files", []))
        if not mapped_files and not unmapped_files:
            return {
                "mode": "quick",
                "verdict": "PASS",
                "reason": "no_test_impact",
                "unmapped_files": [],
                "policy_violations": [],
                "failed_commands": [],
                "failed_p0": [],
                "failed_dims": [],
                "dim_metrics": {},
                "residual_risk": None,
            }
        if unmapped_files and not gate_cfg.get("fallback_commands"):
            return {
                "mode": "quick",
                "verdict": "PENDING_VERIFICATION",
                "reason": "unmapped_files_without_fallback",
                "unmapped_files": unmapped_files,
                "policy_violations": [],
                "failed_commands": [],
                "failed_p0": [],
                "failed_dims": [],
                "dim_metrics": {},
                "residual_risk": None,
            }
        req_commands = list(scope.get("scoped_commands", []))
        scoped_uids = set(scope.get("scoped_items", []))
        active_items = [items_by_uid[u] for u in sorted(scoped_uids) if u in items_by_uid]
        p0_uids = list(scope.get("scoped_p0_items", []))
        active_dims = set(scope.get("scoped_dims", []))
        enforce_p0 = bool(gate_cfg.get("require_all_p0_verified", True))
    else:
        if gate_cfg.get("require_all_p0_verified") is not True:
            policy_violations.append("gates.release.require_all_p0_verified must be true")
        req_commands = list(gate_cfg.get("commands", []))
        active_items = items
        p0_uids = [
            it["uid"]
            for it in items
            if any(risks.get(rid, {}).get("tier") == "P0" for rid in it.get("risk_refs", []))
        ]
        active_dims = set(gate_cfg.get("min_cov", {}).keys()) | {it["dim"] for it in items}
        # Release ALWAYS enforces per-item P0 StrongVerified unconditionally
        enforce_p0 = True

    # 1. Required commands in scope must all pass on EXACT current snapshot (commit, dirty, tree_sha)
    failed_commands: List[str] = []
    for cmd_id in req_commands:
        run = command_runs.get(cmd_id)
        if run is None or run.get("exit") != 0 or not snapshots_equal(run.get("source_snapshot"), current_snapshot):
            failed_commands.append(cmd_id)

    # 2. Per-item P0 StrongVerified veto (mandatory on release; no O6/implementation/compensation!)
    failed_p0: List[Dict[str, Any]] = []
    if enforce_p0:
        for uid in p0_uids:
            it = items_by_uid[uid]
            ev = evaluated[uid]
            req_c = max(1.0, float(it.get("required_c", 1.0))) if mode == "release" else float(it.get("required_c", 1.0))
            if (
                ev["c"] < req_c
                or (mode == "release" and not ev["strong_verified"])
                or ev["expectation_stale"]
                or ev["binding_stale"]
                or not ev["all_required_pass"]
            ):
                failed_p0.append(
                    {
                        "uid": uid,
                        "c": ev["c"],
                        "required_c": req_c,
                        "strong_verified": ev["strong_verified"],
                        "expectation_stale": ev["expectation_stale"],
                        "binding_stale": ev["binding_stale"],
                        "all_required_pass": ev["all_required_pass"],
                    }
                )

    # 3. Unified Cov_d per active dimension (plus Exercised / Verified / StrongVerified diagnostics)
    dim_metrics: Dict[str, Dict[str, Any]] = {}
    failed_dims: List[str] = []
    min_cov_map = gate_cfg.get("min_cov", {})

    for dim in sorted(active_dims):
        dim_items = [it for it in active_items if it["dim"] == dim]
        if not dim_items:
            continue
        num = sum(it["weight"] * min(evaluated[it["uid"]]["c"], it["required_c"]) for it in dim_items)
        den = sum(it["weight"] * it["required_c"] for it in dim_items)
        w_sum = sum(it["weight"] for it in dim_items)
        cov_d = (num / den) if den > 0 else 1.0
        exercised = sum(it["weight"] for it in dim_items if evaluated[it["uid"]]["c"] >= 0.3) / w_sum if w_sum else 0.0
        verified = sum(it["weight"] for it in dim_items if evaluated[it["uid"]]["c"] >= 0.7) / w_sum if w_sum else 0.0
        strong = sum(it["weight"] for it in dim_items if evaluated[it["uid"]]["strong_verified"]) / w_sum if w_sum else 0.0
        req_min = min_cov_map.get(dim)
        passed_dim = True if req_min is None else (cov_d >= req_min)
        if not passed_dim:
            failed_dims.append(dim)
        dim_metrics[dim] = {
            "cov_d": round(cov_d, 6),
            "min_cov": req_min,
            "pass": passed_dim,
            "exercised": round(exercised, 6),
            "verified": round(verified, 6),
            "strong_verified": round(strong, 6),
        }

    # 4. Residual risk (release mode)
    residual_risk: Optional[float] = None
    residual_ok = True
    max_res = gate_cfg.get("max_residual_risk")
    if mode == "release":
        total_res = 0.0
        for rid, rinfo in risks.items():
            r_items = [it for it in items if rid in it.get("risk_refs", [])]
            if r_items:
                rw_sum = sum(it["weight"] for it in r_items)
                avg_c = sum(it["weight"] * evaluated[it["uid"]]["c"] for it in r_items) / rw_sum if rw_sum else 0.0
            else:
                avg_c = 0.0
            total_res += rinfo["L"] * rinfo["I"] * (1.0 - avg_c)
        residual_risk = round(total_res, 4)
        if max_res is not None and residual_risk > max_res:
            residual_ok = False

    all_ok = (
        (not policy_violations)
        and (not failed_commands)
        and (not failed_p0)
        and (not failed_dims)
        and residual_ok
    )
    if not all_ok:
        verdict = "FAIL"
    elif mode == "quick" and unmapped_files:
        verdict = "PASS_WITH_FALLBACK"
    else:
        verdict = "PASS"

    return {
        "mode": mode,
        "verdict": verdict,
        "unmapped_files": unmapped_files,
        "policy_violations": policy_violations,
        "failed_commands": failed_commands,
        "failed_p0": failed_p0,
        "failed_dims": failed_dims,
        "dim_metrics": dim_metrics,
        "residual_risk": residual_risk,
        "max_residual_risk": max_res,
        "evaluated_items": evaluated,
    }
