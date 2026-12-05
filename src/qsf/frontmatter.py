"""Strict SKILL.md frontmatter parser and serializer (stdlib only).

Supports ONLY the cross-agent strictest-intersection subset defined in DESIGN.md:
- Allowed top-level keys: name, description, license, metadata
- Values: JSON-quoted strings ("..."), single-line plain scalars (without unquoted ": "),
  and one-level `metadata:` mapping whose values are strings.
Any unsupported YAML syntax (block scalars, lists, nested maps, anchors, etc.)
raises FrontmatterError.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

ALLOWED_KEYS = frozenset({"name", "description", "license", "metadata"})
_KEY_RE = re.compile(r"^([a-z][a-z0-9_-]*):(?:\s*(.*))?$")
_META_KEY_RE = re.compile(r"^[ ]{2}([a-zA-Z0-9_.-]+):(?:\s+(.*))?$")


class FrontmatterError(ValueError):
    """Raised when SKILL.md frontmatter violates the strict subset grammar."""


@dataclass(frozen=True)
class ParsedSkillDoc:
    frontmatter: dict[str, Any]
    body: str
    frontmatter_line_count: int
    body_line_count: int


def _parse_scalar(raw: str, line_no: int) -> str:
    s = raw.strip()
    if not s:
        raise FrontmatterError(f"line {line_no}: empty scalar value")
    if s in ("|", ">", "|-", ">-", "|+", ">+"):
        raise FrontmatterError(
            f"line {line_no}: block scalar '{s}' is forbidden; use a single-line JSON-quoted string"
        )
    if s.startswith(("[", "{", "*", "&", "!")):
        raise FrontmatterError(
            f"line {line_no}: unsupported YAML syntax starting with '{s[0]}'"
        )
    if s.startswith('"'):
        try:
            val = json.loads(s)
        except json.JSONDecodeError as exc:
            raise FrontmatterError(f"line {line_no}: invalid double-quoted string: {exc}") from exc
        if not isinstance(val, str):
            raise FrontmatterError(f"line {line_no}: expected string value")
        return val
    if s.startswith("'"):
        if len(s) >= 2 and s.endswith("'"):
            return s[1:-1].replace("''", "'")
        raise FrontmatterError(f"line {line_no}: unterminated single-quoted string")
    if ": " in s or s.endswith(":"):
        raise FrontmatterError(
            f"line {line_no}: unquoted scalar contains ': ' or trailing ':'; wrap value in double quotes"
        )
    if s.lower() in ("null", "~", "true", "false"):
        raise FrontmatterError(
            f"line {line_no}: unquoted boolean/null literal '{s}'; wrap string values in double quotes"
        )
    return s


def parse_skill_markdown(text: str) -> ParsedSkillDoc:
    """Parse a SKILL.md file into validated frontmatter dict and body string."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    if not lines or lines[0].strip() != "---":
        raise FrontmatterError("line 1: SKILL.md must start with '---' frontmatter fence")

    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        raise FrontmatterError("missing closing '---' frontmatter fence")

    fm_lines = lines[1:end_idx]
    body_lines = lines[end_idx + 1 :]
    # Strip a single leading empty line after closing fence when counting body lines?
    # Keep exact body lines for line-limit checks (leading blank lines are part of body).
    data: dict[str, Any] = {}
    in_metadata = False

    for offset, line in enumerate(fm_lines, start=2):
        if not line.strip():
            continue
        if line.lstrip().startswith("#"):
            raise FrontmatterError(f"line {offset}: comments are not allowed in generated frontmatter")
        if line.startswith("\t"):
            raise FrontmatterError(f"line {offset}: tab indentation is forbidden in frontmatter")

        if line.startswith("  "):
            if not in_metadata:
                raise FrontmatterError(f"line {offset}: unexpected indentation outside 'metadata'")
            if line.startswith("    "):
                raise FrontmatterError(f"line {offset}: metadata must be a flat single-level string map")
            m = _META_KEY_RE.match(line)
            if not m:
                raise FrontmatterError(f"line {offset}: invalid metadata entry '{line}'")
            mk, mv = m.group(1), m.group(2)
            if mv is None or not mv.strip():
                raise FrontmatterError(f"line {offset}: metadata key '{mk}' must have a string value")
            meta = data["metadata"]
            if mk in meta:
                raise FrontmatterError(f"line {offset}: duplicate metadata key '{mk}'")
            meta[mk] = _parse_scalar(mv, offset)
            continue

        if line.startswith(" "):
            raise FrontmatterError(f"line {offset}: invalid single-space indentation")

        in_metadata = False
        m = _KEY_RE.match(line)
        if not m:
            raise FrontmatterError(f"line {offset}: invalid frontmatter line '{line}'")
        key, raw_val = m.group(1), (m.group(2) or "").strip()
        if key not in ALLOWED_KEYS:
            raise FrontmatterError(
                f"line {offset}: unsupported frontmatter key '{key}' (allowed: {sorted(ALLOWED_KEYS)})"
            )
        if key in data:
            raise FrontmatterError(f"line {offset}: duplicate frontmatter key '{key}'")

        if key == "metadata":
            if raw_val:
                raise FrontmatterError(
                    f"line {offset}: 'metadata' must be a multi-line indented map, not inline '{raw_val}'"
                )
            data["metadata"] = {}
            in_metadata = True
        else:
            data[key] = _parse_scalar(raw_val, offset)

    body = "\n".join(body_lines)
    return ParsedSkillDoc(
        frontmatter=data,
        body=body,
        frontmatter_line_count=end_idx + 1,
        body_line_count=len(body_lines),
    )


def dump_frontmatter(fm: dict[str, Any]) -> str:
    """Serialize frontmatter dict into canonical JSON-double-quoted strict YAML."""
    unknown = set(fm.keys()) - ALLOWED_KEYS
    if unknown:
        raise FrontmatterError(f"unsupported frontmatter keys: {sorted(unknown)}")
    for req in ("name", "description"):
        if req not in fm or not isinstance(fm[req], str) or not fm[req].strip():
            raise FrontmatterError(f"missing or empty required key '{req}'")

    out = ["---"]
    for key in ("name", "description", "license"):
        if key in fm and fm[key] is not None:
            val = fm[key]
            if not isinstance(val, str):
                raise FrontmatterError(f"frontmatter key '{key}' must be a string")
            out.append(f"{key}: {json.dumps(val, ensure_ascii=False)}")
    if "metadata" in fm and fm["metadata"] is not None:
        meta = fm["metadata"]
        if not isinstance(meta, dict):
            raise FrontmatterError("frontmatter 'metadata' must be a dict")
        if meta:
            out.append("metadata:")
            for mk, mv in meta.items():
                if not isinstance(mk, str) or not isinstance(mv, str):
                    raise FrontmatterError(
                        f"metadata entries must be string->string (got {mk!r}: {type(mv).__name__})"
                    )
                out.append(f"  {mk}: {json.dumps(mv, ensure_ascii=False)}")
    out.append("---")
    return "\n".join(out)
