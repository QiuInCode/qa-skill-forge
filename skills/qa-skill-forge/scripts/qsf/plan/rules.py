"""Declarative TOML predicate rule engine (DESIGN.md §8.2, <= 200 lines, no eval)."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def resolve_path(obj: Any, path: str) -> Tuple[bool, Any]:
    """Resolve dot-separated path on nested dicts. Returns (found, value)."""
    if not path:
        return True, obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def eval_predicate(obj: Any, pred: Dict[str, Any]) -> bool:
    """Evaluate a single declarative predicate: exists, eq, in, len_gte, gte, lte, contains, any, all."""
    op = pred.get("op")
    path = pred.get("path", "")
    expected = pred.get("value")
    found, val = resolve_path(obj, path)

    if op == "exists":
        is_present = found and val is not None and (not isinstance(val, (list, dict, str)) or len(val) > 0)
        return is_present if expected is not False else (not is_present)
    if not found:
        return False
    if op == "eq":
        return bool(val == expected)
    if op == "in":
        return isinstance(expected, (list, tuple, set)) and val in expected
    if op == "len_gte":
        return isinstance(val, (list, tuple, dict, str)) and len(val) >= int(expected)
    if op == "gte":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and val >= expected
    if op == "lte":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and val <= expected
    if op == "contains":
        if isinstance(val, (list, tuple, set, str)):
            return expected in val
        if isinstance(val, dict):
            return expected in val
        return False
    if op == "any":
        if not isinstance(val, list) or not isinstance(expected, dict):
            return False
        return any(eval_predicate(elem, expected) for elem in val)
    if op == "all":
        if not isinstance(val, list) or not isinstance(expected, dict):
            return False
        return bool(val) and all(eval_predicate(elem, expected) for elem in val)
    raise ValueError(f"unsupported rule predicate operator: {op!r}")


def matches_all(obj: Any, predicates: Sequence[Dict[str, Any]]) -> bool:
    return all(eval_predicate(obj, p) for p in predicates)


def load_rules_toml(path: Path) -> List[Dict[str, Any]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    rules = data.get("rule", [])
    return [r for r in rules if isinstance(r, dict)]


def evaluate_technique_rules(
    profile: Dict[str, Any],
    rules: Sequence[Dict[str, Any]],
    *,
    exempt_entity_ids: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    """Evaluate KB technique rules against a Profile and return raw match records."""
    exempt = exempt_entity_ids or set()
    matches: List[Dict[str, Any]] = []
    for rule in rules:
        when = rule.get("when", [])
        for_each = rule.get("for_each")
        if for_each:
            found, items = resolve_path(profile, for_each)
            if not found or not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                tid = item.get("id", "")
                if tid and tid in exempt:
                    continue
                if matches_all(item, when):
                    matches.append({
                        "rule_id": rule["id"],
                        "technique": rule["technique"],
                        "target": tid or for_each,
                        "oracle_level": rule.get("oracle", "O2"),
                        "produces": rule.get("produces", "requirement"),
                        "depth_by_risk": dict(rule.get("depth_by_risk", {})),
                        "rationale": rule.get("rationale", ""),
                    })
        else:
            if matches_all(profile, when):
                target = rule.get("prefer") or rule.get("produces") or "project"
                matches.append({
                    "rule_id": rule["id"],
                    "technique": rule["technique"],
                    "target": str(target),
                    "oracle_level": rule.get("oracle", "O2"),
                    "produces": rule.get("produces", "requirement"),
                    "depth_by_risk": dict(rule.get("depth_by_risk", {})),
                    "rationale": rule.get("rationale", ""),
                })
    return matches
