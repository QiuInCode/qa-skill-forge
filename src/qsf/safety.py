"""Command expansion, safety classification, and env allowlist (DESIGN.md §16.1).

Shared by `qsf verify` and mirrored into single-file `qsf_rt.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

MAX_EXPANSION_DEPTH = 3

# Ordered from most dangerous to least dangerous
SEVERITY_ORDER = {"safe": 0, "side_effect": 1, "unknown": 2, "destructive": 3}

# Canonical rule specs: (label, regex_pattern, ignore_case) — mirrored identically in `qsf_rt.py`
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


def _compile_rule_specs(specs: Tuple[Tuple[str, str, bool], ...]) -> Tuple[Tuple[str, re.Pattern[str]], ...]:
    return tuple((label, re.compile(pat, re.I if icase else 0)) for label, pat, icase in specs)


_DESTRUCTIVE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = _compile_rule_specs(DESTRUCTIVE_RULE_SPECS)
_SIDE_EFFECT_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = _compile_rule_specs(SIDE_EFFECT_RULE_SPECS)
_SAFE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = _compile_rule_specs(SAFE_RULE_SPECS)

_ENV_PREFIX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)\s+(.*)$")
_NPM_RUN_RE = re.compile(r"^(?:npm|pnpm|yarn)\s+(?:run\s+)?([A-Za-z0-9_:-]+)(?:\s+--\s+(.*))?$")
_MAKE_RE = re.compile(r"^make\s+([A-Za-z0-9_.-]+)$")

# Safe host environment allowlist passed to child commands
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


@dataclass(frozen=True)
class CommandAnalysis:
    raw_cmd: str
    cwd: str
    env_vars: Dict[str, str]
    expanded_segments: List[str]
    expanded_text: str
    level: str  # "safe" | "side_effect" | "destructive" | "unknown"
    reasons: List[str] = field(default_factory=list)
    depth_exceeded: bool = False

    @property
    def cmd_signature_sha256(self) -> str:
        payload = json.dumps(
            {"cwd": self.cwd, "env_vars": dict(sorted(self.env_vars.items())), "cmd": self.raw_cmd.strip()},
            sort_keys=True,
            ensure_ascii=False,
        )
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def expanded_script_sha256(self) -> str:
        return "sha256:" + hashlib.sha256(self.expanded_text.encode("utf-8")).hexdigest()


def split_env_prefix(raw_cmd: str) -> Tuple[Dict[str, str], str]:
    env_vars: Dict[str, str] = {}
    rest = raw_cmd.strip()
    while True:
        m = _ENV_PREFIX_RE.match(rest)
        if not m:
            break
        env_vars[m.group(1)] = m.group(2)
        rest = m.group(3).strip()
    return env_vars, rest


def split_shell_segments(cmd: str) -> List[str]:
    """Split a shell command by &&, ||, ;, | outside quotes."""
    segments: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == quote and (i == 0 or cmd[i - 1] != "\\"):
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 2
            continue
        if ch in (";", "|"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _load_package_scripts(work_dir: Path) -> Dict[str, str]:
    pkg = work_dir / "package.json"
    if not pkg.is_file():
        return {}
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
        scripts = data.get("scripts", {})
        return {str(k): str(v) for k, v in scripts.items()} if isinstance(scripts, dict) else {}
    except Exception:
        return {}


def _load_makefile_targets(work_dir: Path) -> Dict[str, List[str]]:
    mf = work_dir / "Makefile"
    if not mf.is_file():
        return {}
    targets: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in mf.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("\t") and current:
            recipe = line.strip().lstrip("@-")
            if recipe:
                targets[current].append(recipe)
        elif ":" in line and not line.startswith("#") and not line.startswith(" "):
            name = line.split(":", 1)[0].strip()
            if name and " " not in name and not name.startswith("."):
                current = name
                targets.setdefault(current, [])
            else:
                current = None
        elif line.strip() == "":
            current = None
    return targets


def _expand_segment(
    seg: str,
    pkg_scripts: Dict[str, str],
    make_targets: Dict[str, List[str]],
    depth: int,
) -> Tuple[List[str], bool]:
    """Recursively expand npm/yarn/pnpm scripts (with pre/post hooks) and Makefile recipes."""
    if depth > MAX_EXPANSION_DEPTH:
        return [seg], True
    _, core = split_env_prefix(seg)
    m_npm = _NPM_RUN_RE.match(core)
    if m_npm:
        script_name = m_npm.group(1)
        # Skip built-in lifecycle verbs that are not scripts unless defined
        if script_name in pkg_scripts:
            expanded: List[str] = []
            exceeded = False
            for hook in (f"pre{script_name}", script_name, f"post{script_name}"):
                if hook not in pkg_scripts:
                    continue
                body = pkg_scripts[hook]
                for sub in split_shell_segments(body):
                    sub_exp, sub_exc = _expand_segment(sub, pkg_scripts, make_targets, depth + 1)
                    expanded.extend(sub_exp)
                    exceeded = exceeded or sub_exc
            return expanded, exceeded
    m_make = _MAKE_RE.match(core)
    if m_make:
        target = m_make.group(1)
        if target in make_targets:
            expanded = []
            exceeded = False
            for recipe in make_targets[target]:
                for sub in split_shell_segments(recipe):
                    sub_exp, sub_exc = _expand_segment(sub, pkg_scripts, make_targets, depth + 1)
                    expanded.extend(sub_exp)
                    exceeded = exceeded or sub_exc
            return expanded, exceeded
    return [seg], False


def _classify_leaf(seg: str) -> Tuple[str, str]:
    _, core = split_env_prefix(seg)
    if "$(" in core or "`" in core:
        return "unknown", "shell command substitution detected"
    for label, pat in _DESTRUCTIVE_PATTERNS:
        if pat.search(core):
            return "destructive", f"matched destructive pattern: {label}"
    for label, pat in _SIDE_EFFECT_PATTERNS:
        if pat.search(core):
            return "side_effect", f"matched side_effect pattern: {label}"
    for label, pat in _SAFE_PATTERNS:
        if pat.search(core):
            return "safe", f"matched safe pattern: {label}"
    return "unknown", f"unrecognized command: {core[:60]}"


def analyze_command(
    raw_cmd: str,
    repo_root: Path,
    cwd: str = ".",
    extra_env: Optional[Dict[str, str]] = None,
) -> CommandAnalysis:
    """Expand and classify a command against DESIGN.md §16.1 rules."""
    pref_env, core_cmd = split_env_prefix(raw_cmd)
    merged_env = dict(pref_env)
    if extra_env:
        merged_env.update(extra_env)

    work_dir = (repo_root / cwd).resolve()
    pkg_scripts = _load_package_scripts(work_dir)
    make_targets = _load_makefile_targets(work_dir)

    raw_segments = split_shell_segments(core_cmd)
    expanded: List[str] = []
    depth_exceeded = False
    for seg in raw_segments:
        exp, exc = _expand_segment(seg, pkg_scripts, make_targets, depth=0)
        expanded.extend(exp)
        depth_exceeded = depth_exceeded or exc

    worst = "safe" if expanded else "unknown"
    reasons: List[str] = []
    if depth_exceeded:
        worst = "unknown"
        reasons.append(f"expansion depth exceeded {MAX_EXPANSION_DEPTH}")

    for seg in expanded:
        lvl, reason = _classify_leaf(seg)
        reasons.append(f"{seg} -> {lvl} ({reason})")
        if SEVERITY_ORDER[lvl] > SEVERITY_ORDER[worst]:
            worst = lvl

    expanded_text = " && ".join(expanded) if expanded else core_cmd
    return CommandAnalysis(
        raw_cmd=core_cmd,
        cwd=cwd,
        env_vars=merged_env,
        expanded_segments=expanded,
        expanded_text=expanded_text,
        level=worst,
        reasons=reasons,
        depth_exceeded=depth_exceeded,
    )


def build_sanitized_env(extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Strip non-allowlisted host environment variables to prevent secret leakage."""
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_ALLOWLIST}
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if extra_env:
        for k, v in extra_env.items():
            env[str(k)] = str(v)
    return env


DEFAULT_FORBIDDEN_ACTIONS: Sequence[str] = (
    "禁止卸载 App；禁止清空模拟器、真机或浏览器的用户数据与存档。",
    "禁止强杀与本项目无关的进程；禁止占用他人正在使用的端口或设备。",
    "禁止发起真实支付；IAP 仅限沙盒或 StoreKit 测试环境。",
    "禁止向生产环境写数据；禁止发布、推送或打 tag。",
    "禁止提交 .env、密钥、keystore、个人目录或设备数据。",
    "禁止硬编码 UDID、签名团队（DEVELOPMENT_TEAM）或本机绝对路径。",
)
