"""SKILL directory linter implementing DESIGN.md §9.4 (stdlib only)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from qsf.anchors import verify_evidence
from qsf.frontmatter import ALLOWED_KEYS, FrontmatterError, parse_skill_markdown
from qsf.paths import kb_dir
from qsf.runtime_eval import (
    compute_cmd_deps_sha,
    compute_expectation_sha256,
    compute_files_sha256,
    sha256_text,
)

_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_REF_PATH_RE = re.compile(r"(?<![A-Za-z0-9_./-])(references/[A-Za-z0-9_./-]+\.md)")
_MD_LINK_REF_RE = re.compile(r"\]\((references/[^)#\s]+)\)")
_ENV_PREFIX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)\s+(.*)$")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_ENTITY_ID_RE = re.compile(r"\b((?:F|BR|DD|SM|INV|SC|J|BT|R|EX|OR|Q)-[0-9]{3})\b")
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GCP API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("Stripe Live Key", re.compile(r"\bsk_live_[0-9a-zA-Z]{16,}\b")),
    ("Private Key PEM", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("JWT Token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
)
_HIDDEN_UNICODE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_LARGE_BASE64_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{120,}={0,2}(?![A-Za-z0-9+/=])")
_HOME_ABS_PATH_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|[A-Za-z]:\\Users\\)")
_UDID_RE = re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}\b")
_TEAM_ID_RE = re.compile(r"\bDEVELOPMENT_TEAM\s*=\s*[A-Z0-9]{10}\b")


@dataclass(frozen=True)
class LintIssue:
    severity: str  # "error" | "warn"
    rule: str
    file: str
    message: str


@dataclass
class LintReport:
    skill_dir: str
    spec_only: bool
    issues: list[LintIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warn_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warn")

    @property
    def ok(self) -> bool:
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_dir": self.skill_dir,
            "spec_only": self.spec_only,
            "ok": self.ok,
            "errors": self.error_count,
            "warnings": self.warn_count,
            "issues": [
                {
                    "severity": i.severity,
                    "rule": i.rule,
                    "file": i.file,
                    "message": i.message,
                }
                for i in self.issues
            ],
        }


def slugify_skill_name(repo_name: str, suffix: str = "-testing") -> str:
    """Convert any repo name into a spec-compliant skill slug (DESIGN.md §7.2)."""
    lowered = repo_name.lower()
    replaced = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    max_prefix = 64 - len(suffix)
    prefix = replaced[:max_prefix].rstrip("-")
    if not prefix:
        prefix = "project"
    return f"{prefix}{suffix}"


def _extract_env_and_cmd(raw_cmd: str) -> tuple[dict[str, str], str]:
    env_vars: dict[str, str] = {}
    rest = raw_cmd.strip()
    while True:
        m = _ENV_PREFIX_RE.match(rest)
        if not m:
            break
        env_vars[m.group(1)] = m.group(2)
        rest = m.group(3).strip()
    return env_vars, rest


def _extract_section(body: str, heading_pattern: str) -> str:
    lines = body.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if re.match(rf"^##\s+{heading_pattern}\b", line, flags=re.IGNORECASE):
            start = idx + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for idx in range(start, len(lines)):
        if lines[idx].startswith("## "):
            end = idx
            break
    return "\n".join(lines[start:end])


def _extract_table_commands(section_text: str) -> list[tuple[str, bool]]:
    """Extract inline code commands from Markdown tables along with (unverified) marker."""
    results: list[tuple[str, bool]] = []
    for line in section_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or re.match(r"^\|\s*[-:]+\s*\|", stripped):
            continue
        unverified = "(unverified)" in stripped.lower()
        for code in _INLINE_CODE_RE.findall(stripped):
            c = code.strip()
            if not c or "qsf_rt" in c or re.fullmatch(r"cmd-[0-9]{2,3}", c):
                continue
            results.append((c, unverified))
    return results


def _scan_security(rel_file: str, text: str, report: LintReport, env_secrets: list[str]) -> None:
    if _HIDDEN_UNICODE_RE.search(text):
        report.issues.append(
            LintIssue("error", "security.hidden-unicode", rel_file, "hidden or bidirectional Unicode character found")
        )
    for label, pat in _SECRET_PATTERNS:
        if pat.search(text):
            report.issues.append(
                LintIssue("error", "security.secret", rel_file, f"possible secret detected: {label}")
            )
    for secret_val in env_secrets:
        if len(secret_val) >= 8 and secret_val in text:
            report.issues.append(
                LintIssue("error", "security.env-leak", rel_file, "value from .env file leaked into SKILL content")
            )
    if _LARGE_BASE64_RE.search(text):
        report.issues.append(
            LintIssue("error", "security.base64", rel_file, "large base64 payload detected")
        )
    if _HOME_ABS_PATH_RE.search(text):
        report.issues.append(
            LintIssue("warn", "security.abs-path", rel_file, "hardcoded user home absolute path found; use repo-relative path")
        )
    if _UDID_RE.search(text) or _TEAM_ID_RE.search(text):
        report.issues.append(
            LintIssue("warn", "security.device-or-team", rel_file, "hardcoded UDID or DEVELOPMENT_TEAM found; pass via env")
        )


def _load_env_secrets(repo_root: Path | None) -> list[str]:
    if repo_root is None:
        return []
    secrets: list[str] = []
    for env_file in (repo_root / ".env", repo_root / ".env.local"):
        if not env_file.is_file():
            continue
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            _, val = s.split("=", 1)
            val = val.strip().strip('"').strip("'")
            if len(val) >= 8:
                secrets.append(val)
    return secrets


def lint_skill(
    skill_dir: str | Path,
    *,
    spec_only: bool = False,
    repo_root: str | Path | None = None,
    profile_path: str | Path | None = None,
) -> LintReport:
    """Run all DESIGN.md §9.4 lint checks on a skill directory."""
    sdir = Path(skill_dir).resolve()
    if repo_root:
        rroot: Path | None = Path(repo_root).resolve()
    elif sdir.parent.name == "skills" and sdir.parent.parent.name in (".agents", ".claude", ".github", ".opencode"):
        rroot = sdir.parent.parent.parent
    elif sdir.parent.name == "staging" and sdir.parent.parent.name == ".qsf":
        rroot = sdir.parent.parent.parent
    else:
        rroot = None
    report = LintReport(skill_dir=str(sdir), spec_only=spec_only)

    skill_md = sdir / "SKILL.md"
    if not skill_md.is_file():
        report.issues.append(LintIssue("error", "spec.missing-skill-md", "SKILL.md", "SKILL.md not found"))
        return report

    raw_text = skill_md.read_text(encoding="utf-8")
    env_secrets = _load_env_secrets(rroot)
    _scan_security("SKILL.md", raw_text, report, env_secrets)

    try:
        parsed = parse_skill_markdown(raw_text)
    except FrontmatterError as exc:
        report.issues.append(LintIssue("error", "spec.frontmatter-parse", "SKILL.md", str(exc)))
        return report

    fm = parsed.frontmatter

    # 1. Frontmatter keys & metadata types
    unknown = set(fm.keys()) - ALLOWED_KEYS
    if unknown:
        report.issues.append(
            LintIssue("error", "spec.frontmatter-keys", "SKILL.md", f"disallowed frontmatter keys: {sorted(unknown)}")
        )
    meta = fm.get("metadata")
    if meta is not None:
        if not isinstance(meta, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in meta.items()):
            report.issues.append(
                LintIssue("error", "spec.metadata-types", "SKILL.md", "metadata must be a string->string map")
            )

    # 2. Name validation & directory match
    name = fm.get("name", "")
    if not isinstance(name, str) or not _NAME_RE.match(name) or "--" in name:
        report.issues.append(
            LintIssue(
                "error",
                "spec.name",
                "SKILL.md",
                f"invalid skill name {name!r}: must be 1-64 lowercase alphanumeric/hyphen with no '--'",
            )
        )
    elif name != sdir.name:
        report.issues.append(
            LintIssue(
                "error",
                "spec.name-dir-match",
                "SKILL.md",
                f"frontmatter name {name!r} does not match directory name {sdir.name!r}",
            )
        )

    # 3. Description validation & budget
    desc = fm.get("description", "")
    if not isinstance(desc, str) or not (1 <= len(desc) <= 1024):
        report.issues.append(
            LintIssue("error", "spec.description-len", "SKILL.md", "description must be 1..1024 characters")
        )
    else:
        if "<" in desc or ">" in desc:
            report.issues.append(
                LintIssue("error", "spec.description-chars", "SKILL.md", "description must not contain '<' or '>'")
            )
        if "[TODO:" in desc or "TODO:" in desc:
            report.issues.append(
                LintIssue("error", "spec.description-todo", "SKILL.md", "description must not contain TODO placeholders")
            )
        if "\n" in desc:
            report.issues.append(
                LintIssue("error", "spec.description-newline", "SKILL.md", "description must be single-line")
            )
        first_sentence = re.split(r"[.。!?]", desc, maxsplit=1)[0].lower()
        proj_token = name.removesuffix("-testing") if isinstance(name, str) else ""
        if ("test" not in first_sentence and "测试" not in first_sentence) or (
            proj_token and proj_token not in first_sentence
        ):
            report.issues.append(
                LintIssue(
                    "warn",
                    "budget.description-frontload",
                    "SKILL.md",
                    "first sentence of description should include project name and 'test'/'测试'",
                )
            )

    # 4. Body line budget
    if parsed.body_line_count > 500:
        report.issues.append(
            LintIssue(
                "error",
                "spec.body-lines",
                "SKILL.md",
                f"SKILL.md body has {parsed.body_line_count} lines (hard max 500)",
            )
        )
    elif parsed.body_line_count > 300:
        report.issues.append(
            LintIssue(
                "warn",
                "spec.body-lines",
                "SKILL.md",
                f"SKILL.md body has {parsed.body_line_count} lines (target <= 300)",
            )
        )

    # 5. Red lines section must exist and be non-empty
    red_lines = _extract_section(parsed.body, r"(?:Red\s+lines|安全红线)")
    cleaned_red = re.sub(r"<!--.*?-->", "", red_lines, flags=re.S).strip()
    if not cleaned_red:
        report.issues.append(
            LintIssue("error", "security.red-lines", "SKILL.md", "SKILL.md must have a non-empty '## Red lines' section")
        )

    # 6. References: one-hop check, existence check, orphan check, TOC warn, security scan
    referenced = set(_REF_PATH_RE.findall(parsed.body)) | set(_MD_LINK_REF_RE.findall(parsed.body))
    for rel_ref in sorted(referenced):
        target = sdir / rel_ref
        if not target.is_file():
            report.issues.append(
                LintIssue("error", "spec.ref-missing", "SKILL.md", f"referenced file does not exist: {rel_ref}")
            )

    refs_dir = sdir / "references"
    if refs_dir.is_dir():
        for ref_file in sorted(refs_dir.rglob("*.md")):
            rel = ref_file.relative_to(sdir).as_posix()
            if rel not in referenced:
                report.issues.append(
                    LintIssue("error", "spec.ref-orphan", rel, f"orphan reference file not indexed in SKILL.md: {rel}")
                )
            ref_text = ref_file.read_text(encoding="utf-8", errors="replace")
            _scan_security(rel, ref_text, report, env_secrets)
            # Enforce one-hop: reference files should not chain-link to other references/*.md
            nested = set(_REF_PATH_RE.findall(ref_text)) | set(_MD_LINK_REF_RE.findall(ref_text))
            nested.discard(rel)
            if nested:
                report.issues.append(
                    LintIssue(
                        "error",
                        "spec.ref-nested",
                        rel,
                        f"multi-hop reference chain disallowed (references {sorted(nested)})",
                    )
                )
            ref_lines = ref_text.splitlines()
            if len(ref_lines) > 100:
                head = "\n".join(ref_lines[:35]).lower()
                if "目录" not in head and "contents" not in head and "toc" not in head and "- [" not in head:
                    report.issues.append(
                        LintIssue(
                            "warn",
                            "spec.ref-toc",
                            rel,
                            f"{rel} has {len(ref_lines)} lines (>100) without a leading table of contents",
                        )
                    )

    # Scan scripts/ and assets/ for security issues (allowlisted from orphan check)
    for sub_name in ("scripts", "assets"):
        sub_dir = sdir / sub_name
        if sub_dir.is_dir():
            for f in sorted(sub_dir.rglob("*")):
                if f.is_file() and f.suffix in (".py", ".sh", ".md", ".json", ".toml", ".txt", ".yaml", ".yml"):
                    rel = f.relative_to(sdir).as_posix()
                    _scan_security(rel, f.read_text(encoding="utf-8", errors="replace"), report, env_secrets)

    if spec_only:
        return report

    # 7. Full-mode consistency checks (manifest commands + profile entity IDs)
    manifest_file = sdir / "manifest.json"
    if not manifest_file.is_file():
        report.issues.append(
            LintIssue("error", "consistency.missing-manifest", "manifest.json", "manifest.json missing in full lint mode")
        )
    else:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        if "staging_sha256" in manifest:
            report.issues.append(
                LintIssue(
                    "error",
                    "consistency.self-ref-hash",
                    "manifest.json",
                    "manifest.json must not contain 'staging_sha256' (prevents self-referential hash)",
                )
            )
        verified_sigs: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
        stale_sigs: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
        fingerprints = manifest.get("fingerprints", {})
        for entry in manifest.get("commands", []):
            res = entry.get("result")
            if res not in ("pass", "fail"):
                continue
            cwd = entry.get("cwd", ".")
            env_items = tuple(sorted((entry.get("env_vars") or {}).items()))
            sig = (cwd, env_items, entry.get("cmd", "").strip())
            if rroot is not None and entry.get("cmd_deps"):
                live_sha = compute_cmd_deps_sha(rroot, fingerprints, entry["cmd_deps"])
                if live_sha != entry.get("cmd_deps_sha"):
                    stale_sigs.add(sig)
                    continue
            verified_sigs.add(sig)

        quick_sec = _extract_section(parsed.body, r"Quick\s+commands")
        cmd_sources: list[tuple[str, list[tuple[str, bool]]]] = [
            ("SKILL.md", _extract_table_commands(quick_sec)),
        ]
        commands_ref = sdir / "references" / "commands.md"
        if commands_ref.is_file():
            cmd_sources.append(
                ("references/commands.md", _extract_table_commands(commands_ref.read_text(encoding="utf-8")))
            )

        for src_file, cmds in cmd_sources:
            for raw_cmd, marked_unverified in cmds:
                env_vars, cmd_only = _extract_env_and_cmd(raw_cmd)
                sig = (".", tuple(sorted(env_vars.items())), cmd_only)
                if sig in verified_sigs:
                    continue
                if sig in stale_sigs and not marked_unverified:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.stale-cmd-deps",
                            src_file,
                            f"command `{raw_cmd}` verification record in manifest.commands has stale cmd_deps_sha (re-verify required)",
                        )
                    )
                elif not marked_unverified:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.unverified-cmd",
                            src_file,
                            f"command `{raw_cmd}` has no exact verified entry in manifest.commands and is not marked (unverified)",
                        )
                    )

    # 8. Full-mode binding integrity: every test binding MUST reference an active universe UID, policy oracle, and manifest command
    tb_file = sdir / "assets" / "test-bindings.json"
    if tb_file.is_file():
        tb_data = json.loads(tb_file.read_text(encoding="utf-8"))
        uni_file = sdir / "assets" / "universe.json"
        pol_file = sdir / "assets" / "policy.json"
        active_uids: set[str] | None = None
        if uni_file.is_file():
            uni = json.loads(uni_file.read_text(encoding="utf-8"))
            active_uids = {it["uid"] for it in uni.get("items", []) if isinstance(it, dict) and not it.get("exempt")}
        valid_oracles: set[str] | None = None
        if pol_file.is_file():
            pol = json.loads(pol_file.read_text(encoding="utf-8"))
            valid_oracles = set((pol.get("oracles") or {}).keys())
        valid_cmds: set[str] | None = None
        if manifest_file.is_file():
            mdata = json.loads(manifest_file.read_text(encoding="utf-8"))
            valid_cmds = {c.get("id") for c in mdata.get("commands", []) if isinstance(c, dict) and c.get("id")}

        for uid_key, blist in sorted((tb_data.get("bindings") or {}).items()):
            if active_uids is not None and uid_key not in active_uids:
                report.issues.append(
                    LintIssue(
                        "error",
                        "consistency.orphan-binding-uid",
                        "assets/test-bindings.json",
                        f"orphaned test binding for UID '{uid_key}' which does not exist as an active item in assets/universe.json",
                    )
                )
            for b in blist if isinstance(blist, list) else []:
                bid = b.get("binding_id", "?")
                if b.get("uid") != uid_key:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.binding-uid-mismatch",
                            "assets/test-bindings.json",
                            f"binding '{bid}' has uid '{b.get('uid')}' != map key '{uid_key}'",
                        )
                    )
                if valid_oracles is not None and b.get("oracle_ref") not in valid_oracles:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.orphan-binding-oracle",
                            "assets/test-bindings.json",
                            f"binding '{bid}' references unknown oracle_ref '{b.get('oracle_ref')}' not in assets/policy.json",
                        )
                    )
                if valid_cmds is not None and b.get("cmd_id") not in valid_cmds:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.orphan-binding-cmd",
                            "assets/test-bindings.json",
                            f"binding '{bid}' references unknown cmd_id '{b.get('cmd_id')}' not in manifest.json",
                        )
                    )

    if profile_path is not None:
        ppath = Path(profile_path)
        if ppath.is_file():
            profile = json.loads(ppath.read_text(encoding="utf-8"))
            known_ids = _collect_profile_ids(profile)
            for md_file in [skill_md, *(refs_dir.rglob("*.md") if refs_dir.is_dir() else [])]:
                rel = md_file.relative_to(sdir).as_posix()
                txt = md_file.read_text(encoding="utf-8", errors="replace")
                for eid in sorted(set(_ENTITY_ID_RE.findall(txt))):
                    if eid not in known_ids:
                        report.issues.append(
                            LintIssue(
                                "error",
                                "consistency.unknown-entity",
                                rel,
                                f"referenced entity ID '{eid}' does not exist in profile",
                            )
                        )
            # Cross-check bundled policy.json oracles & manifest profile_sha against current profile.json
            pol_file = sdir / "assets" / "policy.json"
            if pol_file.is_file():
                pol = json.loads(pol_file.read_text(encoding="utf-8"))
                pol_oracles = pol.get("oracles") or {}
                for po in profile.get("oracles", []):
                    oid = po.get("id")
                    if not oid:
                        continue
                    exp_sha = compute_expectation_sha256(po.get("definition", ""))
                    if oid not in pol_oracles:
                        report.issues.append(
                            LintIssue(
                                "error",
                                "consistency.policy-oracle-missing",
                                "assets/policy.json",
                                f"profile oracle '{oid}' missing from assets/policy.json (re-run `qsf plan` and `qsf emit`)",
                            )
                        )
                    elif pol_oracles[oid].get("expectation_sha256") != exp_sha:
                        report.issues.append(
                            LintIssue(
                                "error",
                                "consistency.policy-oracle-drift",
                                "assets/policy.json",
                                f"oracle '{oid}' expectation_sha256 in assets/policy.json does not match current profile.json (re-run `qsf plan` and `qsf emit`)",
                            )
                        )
                    elif rroot is not None:
                        ed = pol_oracles[oid].get("expectation_deps") or []
                        if ed and compute_files_sha256(rroot, ed) != pol_oracles[oid].get("expectation_deps_sha"):
                            report.issues.append(
                                LintIssue(
                                    "error",
                                    "consistency.policy-spec-deps-drift",
                                    "assets/policy.json",
                                    f"oracle '{oid}' expectation_deps files drifted since policy.json was built",
                                )
                            )
            # Re-verify profile expectation_evidence anchors against live repo_root (catches spec edits after H1)
            if rroot is not None:
                kroot = kb_dir()
                for part in ("features", "business_rules", "oracles", "invariants"):
                    for item in profile.get(part, []) or []:
                        if not isinstance(item, dict):
                            continue
                        eid = item.get("id", part)
                        for ev in item.get("expectation_evidence", []) or []:
                            if isinstance(ev, dict) and ev.get("kind") in ("doc", "config", "code"):
                                vres = verify_evidence(ev, rroot, kb_root=kroot)
                                if not vres.ok:
                                    report.issues.append(
                                        LintIssue(
                                            "error",
                                            "consistency.spec-evidence-drift",
                                            "assets/policy.json",
                                            f"{eid}: expectation_evidence no longer matches live source ({vres.message})",
                                        )
                                    )
                        for sub_key in ("acceptance_criteria", "actions"):
                            for sub in item.get(sub_key, []) or []:
                                if not isinstance(sub, dict):
                                    continue
                                for ev in sub.get("expectation_evidence", []) or []:
                                    if isinstance(ev, dict) and ev.get("kind") in ("doc", "config", "code"):
                                        vres = verify_evidence(ev, rroot, kb_root=kroot)
                                        if not vres.ok:
                                            report.issues.append(
                                                LintIssue(
                                                    "error",
                                                    "consistency.spec-evidence-drift",
                                                    "assets/policy.json",
                                                    f"{eid}/{sub_key}: expectation_evidence no longer matches live source ({vres.message})",
                                                )
                                            )
            if manifest_file.is_file():
                mdata = json.loads(manifest_file.read_text(encoding="utf-8"))
                live_profile_sha = sha256_text(json.dumps(profile, sort_keys=True, ensure_ascii=False))
                if mdata.get("profile_sha") and mdata.get("profile_sha") != live_profile_sha:
                    report.issues.append(
                        LintIssue(
                            "error",
                            "consistency.manifest-profile-drift",
                            "manifest.json",
                            "manifest.json profile_sha does not match current .qsf/profile.json (re-run `qsf plan` and `qsf emit`)",
                        )
                    )

    return report


def _collect_profile_ids(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        val = obj.get("id")
        if isinstance(val, str) and _ENTITY_ID_RE.fullmatch(val):
            found.add(val)
        for v in obj.values():
            found.update(_collect_profile_ids(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_collect_profile_ids(item))
    return found
