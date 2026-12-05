"""Static repository recon detectors (DESIGN.md §6.2 & §7.3, stdlib only)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from qsf.paths import kb_dir
from qsf.runtime_eval import capture_source_snapshot

_EXCLUDED_DIRS = frozenset({
    ".git",
    ".qsf",
    ".worktrees",
    "node_modules",
    "build",
    "dist",
    "out",
    "Pods",
    "DerivedData",
    "artifacts",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".gradle",
    ".godot",
    "target",
    "coverage",
    ".next",
    ".nuxt",
})

_MAX_SCAN_BYTES = 1_000_000  # 1 MB content scan ceiling (DESIGN.md §6.2)

_EXT_TO_LANG: Dict[str, str] = {
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".py": "Python",
    ".swift": "Swift",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".java": "Java",
    ".gd": "GDScript",
    ".cs": "C#",
    ".go": "Go",
    ".rs": "Rust",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "CSS",
    ".sh": "Shell",
}

_BRANCH_RE = re.compile(r"\b(?:if|else|elif|case|switch|guard|catch|except|while|for)\b|&&|\|\||\?\:")
_EXTERNAL_DEP_RE = re.compile(
    r"\b(?:fetch\(|axios|http\.client|urllib|requests\.|URLSession|OkHttp|Retrofit|"
    r"StoreKit|BillingClient|stripe|RevenueCat|firebase|supabase|CloudKit|AdMob|GADMobileAds|IndexedDB|localStorage)\b"
)
_HARDCODED_PATH_RE = re.compile(r"(?:/opt/[a-zA-Z0-9._-]+/|/workspace/[a-zA-Z0-9._-]+/|/Users/[a-zA-Z0-9._-]+/|/home/[a-zA-Z0-9._-]+/)")
_FIX_COMMIT_RE = re.compile(r"\b(?:fix|bug|hotfix|patch|revert|crash|broken|regression)\b|修复|修补|回滚|崩溃|缺陷", re.I)

_NODE_FRAMEWORKS = (
    "vite",
    "next",
    "react",
    "vue",
    "svelte",
    "pixi.js",
    "phaser",
    "three",
    "@capacitor/core",
    "capacitor",
    "vitest",
    "jest",
    "playwright",
    "playwright-core",
    "cypress",
    "express",
    "fastify",
    "hono",
    "tailwindcss",
    "electron",
)


def _list_repo_files(repo_root: Path) -> List[str]:
    """List repository files respecting .gitignore when inside git, falling back to os.walk."""
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(repo_root),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        files = []
        for line in out.splitlines():
            rel = line.strip()
            if not rel:
                continue
            parts = Path(rel).parts
            if any(p in _EXCLUDED_DIRS for p in parts):
                continue
            if (repo_root / rel).is_file():
                files.append(rel)
        return sorted(set(files))
    except Exception:
        files = []
        for dirpath, dirnames, filenames in os.walk(repo_root):
            dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_DIRS)
            for fn in sorted(filenames):
                full = Path(dirpath) / fn
                rel = full.relative_to(repo_root).as_posix()
                files.append(rel)
        return files


def _read_text_limited(path: Path) -> Optional[str]:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_SCAN_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _percentile_ranks(values: Dict[str, float]) -> Dict[str, float]:
    if not values:
        return {}
    if len(values) == 1:
        k = next(iter(values))
        return {k: 1.0 if values[k] > 0 else 0.0}
    sorted_vals = sorted(values.values())
    n = len(sorted_vals)
    result: Dict[str, float] = {}
    for k, v in values.items():
        if v <= 0:
            result[k] = 0.0
            continue
        less_or_eq = sum(1 for x in sorted_vals if x <= v)
        result[k] = less_or_eq / n
    return result


def _load_risk_weights() -> Dict[str, float]:
    defaults = {
        "churn_pct": 0.30,
        "fix_hotspot_pct": 0.25,
        "complexity_pct": 0.15,
        "no_tests": 0.15,
        "external_dep": 0.10,
        "new_code_pct": 0.05,
    }
    rf = kb_dir() / "rules" / "risk.toml"
    if rf.is_file():
        try:
            data = tomllib.loads(rf.read_text(encoding="utf-8"))
            w = data.get("likelihood", {}).get("weights", {})
            if isinstance(w, dict):
                for k in defaults:
                    if k in w:
                        defaults[k] = float(w[k])
        except Exception:
            pass
    return defaults


def _detect_git_metrics(repo_root: Path, window_days: int = 90) -> Tuple[Dict[str, Any], Dict[str, int], Dict[str, int], Set[str]]:
    churn_commits: Dict[str, int] = defaultdict(int)
    churn_lines: Dict[str, int] = defaultdict(int)
    fix_commits: Dict[str, int] = defaultdict(int)
    new_files: Set[str] = set()
    try:
        log_out = subprocess.check_output(
            [
                "git",
                "log",
                f"--since={window_days}.days",
                "--numstat",
                "--format=COMMIT|%H|%s",
            ],
            cwd=str(repo_root),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        is_fix = False
        for line in log_out.splitlines():
            if line.startswith("COMMIT|"):
                parts = line.split("|", 2)
                subj = parts[2] if len(parts) >= 3 else ""
                is_fix = bool(_FIX_COMMIT_RE.search(subj))
                continue
            if "\t" in line:
                parts = line.split("\t")
                if len(parts) >= 3:
                    add_s, del_s, rel = parts[0], parts[1], parts[2]
                    if " => " in rel:
                        continue
                    churn_commits[rel] += 1
                    try:
                        churn_lines[rel] += (0 if add_s == "-" else int(add_s)) + (0 if del_s == "-" else int(del_s))
                    except ValueError:
                        pass
                    if is_fix:
                        fix_commits[rel] += 1
        added_out = subprocess.check_output(
            [
                "git",
                "log",
                f"--since={window_days}.days",
                "--diff-filter=A",
                "--name-only",
                "--format=",
            ],
            cwd=str(repo_root),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        for line in added_out.splitlines():
            p = line.strip()
            if p:
                new_files.add(p)
    except Exception:
        pass

    top_churn = [
        {"path": p, "commits": c, "lines": churn_lines.get(p, 0)}
        for p, c in sorted(churn_commits.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
    ]
    top_fix = [
        {"path": p, "fix_commits": c}
        for p, c in sorted(fix_commits.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
    ]
    git_summary = {
        "window_days": window_days,
        "churn": top_churn,
        "fix_hotspots": top_fix,
    }
    return git_summary, dict(churn_commits), dict(fix_commits), new_files


def _detect_ecosystems(
    repo_root: Path,
    files: Sequence[str],
    warnings: List[str],
) -> Tuple[List[Dict[str, Any]], Set[str], Set[str], Dict[str, List[str]]]:
    ecosystems: List[Dict[str, Any]] = []
    platforms: Set[str] = set()
    test_frameworks: Set[str] = set()
    entry_points: Dict[str, List[str]] = {"routes": [], "scenes": [], "screens": [], "cli": [], "api": []}
    file_set = set(files)

    # 1. Node
    if "package.json" in file_set:
        raw = _read_text_limited(repo_root / "package.json")
        if raw:
            try:
                pkg = json.loads(raw)
                scripts = pkg.get("scripts", {}) if isinstance(pkg.get("scripts"), dict) else {}
                deps = {}
                deps.update(pkg.get("dependencies", {}) if isinstance(pkg.get("dependencies"), dict) else {})
                deps.update(pkg.get("devDependencies", {}) if isinstance(pkg.get("devDependencies"), dict) else {})
                found_fw = sorted({fw.replace("@capacitor/core", "capacitor") for fw in _NODE_FRAMEWORKS if fw in deps})
                ecosystems.append({
                    "kind": "node",
                    "manifest": "package.json",
                    "scripts": {str(k): str(v) for k, v in scripts.items()},
                    "frameworks": found_fw,
                })
                for sname, sbody in scripts.items():
                    m = _HARDCODED_PATH_RE.search(str(sbody))
                    if m:
                        warnings.append(f"scripts.{sname} 含硬编码路径 {m.group(0).rstrip('/')}")
                if any(fw in found_fw for fw in ("vite", "next", "react", "vue", "svelte", "pixi.js", "phaser", "three")) or "index.html" in file_set:
                    platforms.add("web")
                if "capacitor" in found_fw or any(f.startswith("android/") for f in files):
                    platforms.add("android")
                if "capacitor" in found_fw or any(f.startswith("ios/") for f in files):
                    platforms.add("ios")
                if "vitest" in found_fw:
                    test_frameworks.add("vitest")
                if "jest" in found_fw:
                    test_frameworks.add("jest")
                if "playwright" in found_fw or "playwright-core" in found_fw:
                    test_frameworks.add("playwright")
                if "cypress" in found_fw:
                    test_frameworks.add("cypress")
                if isinstance(pkg.get("bin"), (str, dict)):
                    entry_points["cli"].append("package.json#bin")
            except Exception as exc:
                warnings.append(f"package.json 解析失败: {exc}")

    # 2. Python
    py_manifest = next((m for m in ("pyproject.toml", "setup.py", "requirements.txt") if m in file_set), None)
    if py_manifest:
        fws: List[str] = []
        scripts_py: Dict[str, str] = {}
        if py_manifest == "pyproject.toml":
            raw = _read_text_limited(repo_root / "pyproject.toml")
            if raw:
                try:
                    pyp = tomllib.loads(raw)
                    proj = pyp.get("project", {})
                    for k, v in (proj.get("scripts") or {}).items():
                        entry_points["cli"].append(f"{k}={v}")
                    all_deps = " ".join(proj.get("dependencies", [])).lower()
                    for fw in ("pytest", "fastapi", "django", "flask", "typer", "click", "hypothesis"):
                        if fw in all_deps or fw in raw.lower():
                            fws.append(fw)
                    if "pytest" in fws or "[tool.pytest" in raw:
                        test_frameworks.add("pytest")
                        scripts_py["test"] = "pytest"
                    elif any(f.startswith("tests/") and f.endswith(".py") for f in files):
                        test_frameworks.add("unittest")
                        scripts_py["test"] = "python3 -m unittest discover -s tests -v"
                except Exception as exc:
                    warnings.append(f"pyproject.toml 解析失败: {exc}")
        elif any(f.startswith("tests/") and f.endswith(".py") for f in files):
            test_frameworks.add("unittest")
            scripts_py["test"] = "python3 -m unittest discover -s tests -v"
        ecosystems.append({
            "kind": "python",
            "manifest": py_manifest,
            "scripts": scripts_py,
            "frameworks": sorted(set(fws)),
        })
        if entry_points["cli"] or not platforms:
            platforms.add("cli")

    # 3. Swift
    swift_manifests = [f for f in files if f == "Package.swift" or f.endswith("/Package.swift")]
    xcodeproj_files = [f for f in files if ".xcodeproj/project.pbxproj" in f]
    if swift_manifests or xcodeproj_files:
        manifest_path = swift_manifests[0] if swift_manifests else xcodeproj_files[0]
        fws_swift: List[str] = []
        scripts_swift: Dict[str, str] = {}
        if swift_manifests:
            raw = _read_text_limited(repo_root / swift_manifests[0]) or ""
            if "testTarget" in raw:
                test_frameworks.add("swift-testing" if "import Testing" in raw else "xctest")
                scripts_swift["test"] = "swift test"
            for m in re.finditer(r'executableTarget\s*\(\s*name:\s*"([^"]+)"', raw):
                entry_points["cli"].append(f"swift-exec:{m.group(1)}")
        if xcodeproj_files:
            platforms.add("ios")
            fws_swift.append("xcode")
        else:
            platforms.add("macos")
        ecosystems.append({
            "kind": "swift",
            "manifest": manifest_path,
            "scripts": scripts_swift,
            "frameworks": sorted(set(fws_swift)),
        })

    # 4. Android (native Gradle)
    gradle_manifests = [f for f in files if f in ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts")]
    if gradle_manifests:
        raw_g = _read_text_limited(repo_root / gradle_manifests[0]) or ""
        fws_and = ["gradle"]
        if "compose" in raw_g.lower():
            fws_and.append("jetpack-compose")
        if any("androidTest" in f for f in files):
            test_frameworks.add("androidTest")
        if any("/src/test/" in f for f in files):
            test_frameworks.add("junit")
        ecosystems.append({
            "kind": "android",
            "manifest": gradle_manifests[0],
            "scripts": {"test": "./gradlew test"},
            "frameworks": fws_and,
        })
        platforms.add("android")

    # 5. Godot
    if "project.godot" in file_set:
        raw_gd = _read_text_limited(repo_root / "project.godot") or ""
        scenes = [f for f in files if f.endswith(".tscn")]
        entry_points["scenes"].extend(scenes[:30])
        fws_gd = ["godot"]
        if any("gut" in f.lower() for f in files):
            test_frameworks.add("gut")
            fws_gd.append("gut")
        if any("gdunit" in f.lower() for f in files):
            test_frameworks.add("gdUnit4")
            fws_gd.append("gdUnit4")
        scripts_gd: Dict[str, str] = {}
        if "--smoke" in raw_gd or any("--smoke" in (_read_text_limited(repo_root / f) or "") for f in files if f.endswith((".gd", ".md"))):
            scripts_gd["smoke"] = "godot --headless --smoke"
        ecosystems.append({
            "kind": "godot",
            "manifest": "project.godot",
            "scripts": scripts_gd,
            "frameworks": fws_gd,
        })
        platforms.add("godot")

    # 6. Web static fallback
    if "index.html" in file_set and not any(e["kind"] == "node" for e in ecosystems):
        ecosystems.append({"kind": "web", "manifest": "index.html", "scripts": {}, "frameworks": ["static-html"]})
        platforms.add("web")

    # UI screen entry points
    for f in files:
        fl = f.lower()
        if any(seg in fl for seg in ("/screens/", "/pages/", "/views/", "src/ui/")):
            if Path(f).suffix in (".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte", ".swift", ".kt"):
                entry_points["screens"].append(f)
        if any(seg in fl for seg in ("/routes/", "/api/", "/controllers/")):
            if Path(f).suffix in (".ts", ".js", ".py", ".go", ".rs"):
                entry_points["routes"].append(f)
    entry_points["screens"] = entry_points["screens"][:40]
    entry_points["routes"] = entry_points["routes"][:40]

    return ecosystems, platforms, test_frameworks, entry_points


def _detect_docs(repo_root: Path, files: Sequence[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    docs: List[Dict[str, Any]] = []
    agent_docs: List[str] = []
    for rel in files:
        if not rel.endswith(".md"):
            continue
        base = Path(rel).name.lower()
        if base in ("agents.md", "claude.md", "now.md", "readme.md"):
            agent_docs.append(rel)
        text = _read_text_limited(repo_root / rel) or ""
        headings = [m.group(1).strip() for m in re.finditer(r"^#{1,3}\s+(.+)$", text, re.M)][:15]
        low = rel.lower()
        if "prd" in low:
            kind = "prd"
        elif "design" in low or "arch" in low:
            kind = "design"
        elif "handoff" in low or "now.md" == base or "进度" in rel:
            kind = "handoff"
        elif "spec" in low or "format" in low or "rule" in low:
            kind = "spec"
        elif "readme" in base:
            kind = "readme"
        else:
            kind = "doc"
        docs.append({"path": rel, "kind": kind, "headings": headings})
    return docs[:60], sorted(set(agent_docs))


def _detect_ci(repo_root: Path, files: Sequence[str]) -> List[Dict[str, Any]]:
    ci_list: List[Dict[str, Any]] = []
    for rel in files:
        if not (rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml"))):
            continue
        text = _read_text_limited(repo_root / rel) or ""
        cmds: List[str] = []
        for m in re.finditer(r"^\s*-?\s*run:\s*(.+)$", text, re.M):
            c = m.group(1).strip().strip('"').strip("'")
            if c and c != "|":
                cmds.append(c)
        ci_list.append({"file": rel, "commands": cmds[:20]})
    return ci_list


def _detect_content_and_i18n(repo_root: Path, files: Sequence[str]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    content_data: List[Dict[str, Any]] = []
    i18n_dirs: Set[str] = set()
    locales: Set[str] = set()
    i18n_keys = 0
    for rel in files:
        low = rel.lower()
        if rel.endswith(".json") and any(part in low for part in ("content/", "data/", "config/", "assets/data/")):
            raw = _read_text_limited(repo_root / rel)
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if "i18n" in low or "locale" in low:
                i18n_dirs.add(Path(rel).parent.as_posix())
                locales.add(Path(rel).stem)
                if isinstance(obj, dict):
                    i18n_keys = max(i18n_keys, len(obj))
                continue
            recs = len(obj) if isinstance(obj, (list, dict)) else 1
            kind = "threshold" if "threshold" in low else "config"
            content_data.append({"path": rel, "kind": kind, "records": recs})
    return content_data[:40], {"dirs": sorted(i18n_dirs), "locales": sorted(locales), "keys": i18n_keys}


def _detect_test_hooks(repo_root: Path, files: Sequence[str], warnings: List[str]) -> List[Dict[str, Any]]:
    hooks: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str]] = set()
    threshold_file = next((f for f in files if "sim-threshold" in f.lower() or "thresholds.json" in f.lower()), None)
    for rel in files:
        low = rel.lower()
        if Path(rel).suffix not in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".py", ".swift", ".gd", ".kt", ".json"):
            continue
        if "rng" in low or "seed" in low:
            key = ("seedable_rng", rel)
            if key not in seen:
                seen.add(key)
                hooks.append({"kind": "seedable_rng", "evidence": rel})
        if ("sim/" in low or "simulate" in low or "sim-quick" in low) and not low.endswith(".json"):
            key = ("existing_sim", rel)
            if key not in seen:
                seen.add(key)
                rec: Dict[str, Any] = {"kind": "existing_sim", "evidence": rel}
                if threshold_file:
                    rec["thresholds"] = threshold_file
                hooks.append(rec)
        text = _read_text_limited(repo_root / rel)
        if not text:
            continue
        if rel.startswith("scripts/"):
            m = _HARDCODED_PATH_RE.search(text)
            if m:
                warnings.append(f"{rel} 含硬编码本机路径 {m.group(0).rstrip('/')}")
        if "__QSF__" in text and ("qsf_hook", rel) not in seen:
            seen.add(("qsf_hook", rel))
            hooks.append({"kind": "qsf_state_hook", "evidence": rel})
        for dm in re.finditer(r"\b(VITE_PLAYTEST|QSF_DEBUG|DEBUG_MODE|PLAYTEST_MODE)\b", text):
            key = ("debug_flag", f"env:{dm.group(1)}")
            if key not in seen:
                seen.add(key)
                hooks.append({"kind": "debug_flag", "evidence": f"env:{dm.group(1)}"})
        if "data-testid" in text and ("testid", "data-testid") not in seen:
            seen.add(("testid", "data-testid"))
            hooks.append({"kind": "ui_locator", "evidence": f"{rel} (data-testid)"})
        if "accessibilityIdentifier" in text and ("a11y_id", "accessibilityIdentifier") not in seen:
            seen.add(("a11y_id", "accessibilityIdentifier"))
            hooks.append({"kind": "ui_locator", "evidence": f"{rel} (accessibilityIdentifier)"})
    return hooks[:30]


def _module_key_for_path(rel: str) -> Optional[Tuple[str, str]]:
    """Group source files into logical module (id, dir_path)."""
    parts = Path(rel).parts
    if not parts:
        return None
    top = parts[0]
    if top in ("tests", "test", "__tests__", "docs", ".github", ".agents", ".claude", "bench"):
        return None
    if len(parts) >= 3 and top in ("src", "lib", "app", "Sources", "Packages", "Apps"):
        mod_path = f"{parts[0]}/{parts[1]}"
        mod_id = re.sub(r"[^a-z0-9]+", "-", parts[1].lower()).strip("-") or "core"
        return mod_id, mod_path
    if len(parts) >= 2 and Path(rel).suffix in _EXT_TO_LANG:
        mod_id = re.sub(r"[^a-z0-9]+", "-", top.lower()).strip("-") or "root"
        return mod_id, top
    if Path(rel).suffix in _EXT_TO_LANG:
        return "root", "."
    return None


def _compute_modules(
    repo_root: Path,
    files: Sequence[str],
    test_files: Sequence[str],
    churn_commits: Dict[str, int],
    fix_commits: Dict[str, int],
    new_files: Set[str],
) -> List[Dict[str, Any]]:
    mod_files: Dict[str, List[str]] = defaultdict(list)
    mod_paths: Dict[str, str] = {}
    for rel in files:
        if Path(rel).suffix not in _EXT_TO_LANG:
            continue
        mk = _module_key_for_path(rel)
        if mk is None:
            continue
        mid, mpath = mk
        mod_files[mid].append(rel)
        mod_paths[mid] = mpath

    test_blob = " ".join(test_files).lower()
    raw_stats: Dict[str, Dict[str, Any]] = {}
    for mid, mfiles in sorted(mod_files.items()):
        loc = 0
        complexity = 0
        ext_dep = False
        churn = 0
        fixes = 0
        new_cnt = 0
        for rel in mfiles:
            txt = _read_text_limited(repo_root / rel)
            if txt is not None:
                loc += len(txt.splitlines())
                complexity += len(_BRANCH_RE.findall(txt))
                if not ext_dep and _EXTERNAL_DEP_RE.search(txt):
                    ext_dep = True
            churn += churn_commits.get(rel, 0)
            fixes += fix_commits.get(rel, 0)
            if rel in new_files:
                new_cnt += 1
        stems = [Path(f).stem.lower() for f in mfiles]
        has_tests = (mid.lower() in test_blob) or any(len(s) >= 3 and s in test_blob for s in stems)
        raw_stats[mid] = {
            "id": mid,
            "path": mod_paths[mid],
            "loc": loc,
            "files": len(mfiles),
            "has_tests": has_tests,
            "complexity": complexity,
            "new_code_ratio": round(new_cnt / max(1, len(mfiles)), 4),
            "external_dep": ext_dep,
            "_churn": float(churn),
            "_fixes": float(fixes),
            "_complexity": float(complexity),
        }

    churn_pct = _percentile_ranks({m: s["_churn"] for m, s in raw_stats.items()})
    fix_pct = _percentile_ranks({m: s["_fixes"] for m, s in raw_stats.items()})
    comp_pct = _percentile_ranks({m: s["_complexity"] for m, s in raw_stats.items()})
    new_pct = _percentile_ranks({m: float(s["new_code_ratio"]) for m, s in raw_stats.items()})
    weights = _load_risk_weights()

    modules: List[Dict[str, Any]] = []
    for mid, s in sorted(raw_stats.items()):
        score01 = (
            weights["churn_pct"] * churn_pct.get(mid, 0.0)
            + weights["fix_hotspot_pct"] * fix_pct.get(mid, 0.0)
            + weights["complexity_pct"] * comp_pct.get(mid, 0.0)
            + weights["no_tests"] * (0.0 if s["has_tests"] else 1.0)
            + weights["external_dep"] * (1.0 if s["external_dep"] else 0.0)
            + weights["new_code_pct"] * new_pct.get(mid, 0.0)
        )
        clamped = max(0.0, min(1.0, score01))
        likelihood = 1 + round(4.0 * clamped)
        modules.append({
            "id": s["id"],
            "path": s["path"],
            "loc": s["loc"],
            "files": s["files"],
            "has_tests": s["has_tests"],
            "complexity": s["complexity"],
            "new_code_ratio": s["new_code_ratio"],
            "external_dep": s["external_dep"],
            "likelihood": int(max(1, min(5, likelihood))),
        })
    return modules


def _detect_app_kind_signals(
    ecosystems: Sequence[Dict[str, Any]],
    files: Sequence[str],
    test_hooks: Sequence[Dict[str, Any]],
    entry_points: Dict[str, List[str]],
) -> List[Dict[str, Any]]:
    signals: List[Dict[str, Any]] = []
    all_fws = {fw for e in ecosystems for fw in e.get("frameworks", [])}
    game_ev: List[str] = []
    for gfw in ("pixi.js", "phaser", "three", "godot"):
        if gfw in all_fws:
            game_ev.append(f"dep:{gfw}")
    if any(h["kind"] == "existing_sim" for h in test_hooks):
        game_ev.append("hook:existing_sim")
    if any("sim-threshold" in f.lower() for f in files):
        game_ev.append("file:sim-thresholds")
    if game_ev:
        signals.append({"kind": "game", "score": min(1.0, round(0.4 + 0.25 * len(game_ev), 2)), "evidence": game_ev})

    web_ev = [f"dep:{fw}" for fw in ("vite", "next", "react", "vue", "svelte") if fw in all_fws]
    if any(f == "index.html" for f in files):
        web_ev.append("file:index.html")
    if web_ev:
        signals.append({"kind": "web_app", "score": min(1.0, round(0.5 + 0.2 * len(web_ev), 2)), "evidence": web_ev})

    mob_ev = [f"dep:{fw}" for fw in ("capacitor", "xcode", "jetpack-compose") if fw in all_fws]
    if mob_ev:
        signals.append({"kind": "mobile_app", "score": min(1.0, round(0.6 + 0.2 * len(mob_ev), 2)), "evidence": mob_ev})

    if entry_points.get("cli"):
        signals.append({"kind": "cli", "score": 0.85, "evidence": entry_points["cli"][:5]})
    if entry_points.get("routes"):
        signals.append({"kind": "backend_api", "score": 0.75, "evidence": entry_points["routes"][:5]})
    if not signals:
        signals.append({"kind": "library", "score": 0.6, "evidence": ["default:codebase"]})
    return signals


def run_recon(repo_root: str | Path) -> Dict[str, Any]:
    """Execute full static recon on repo_root and return `qsf/recon@1` compliant dict."""
    root = Path(repo_root).resolve()
    warnings: List[str] = []
    snapshot = capture_source_snapshot(root)
    files = _list_repo_files(root)

    # Languages
    lang_files: Dict[str, int] = defaultdict(int)
    lang_loc: Dict[str, int] = defaultdict(int)
    for rel in files:
        lang = _EXT_TO_LANG.get(Path(rel).suffix)
        if not lang:
            continue
        lang_files[lang] += 1
        txt = _read_text_limited(root / rel)
        if txt is not None:
            lang_loc[lang] += len(txt.splitlines())
    languages = [
        {"name": name, "files": lang_files[name], "loc": lang_loc[name]}
        for name in sorted(lang_files, key=lambda n: (-lang_loc[n], n))
    ]

    ecosystems, platforms, test_fws, entry_points = _detect_ecosystems(root, files, warnings)
    docs, agent_docs = _detect_docs(root, files)
    ci = _detect_ci(root, files)
    content_data, i18n = _detect_content_and_i18n(root, files)
    test_hooks = _detect_test_hooks(root, files, warnings)
    git_summary, churn_commits, fix_commits, new_files = _detect_git_metrics(root)

    # Tests summary
    test_files = [
        f
        for f in files
        if any(
            pat in f.lower()
            for pat in ("tests/", "test/", "__tests__/", ".test.", ".spec.", "_test.py", "test_")
        )
        and Path(f).suffix in _EXT_TO_LANG
    ]
    test_dirs = sorted({Path(f).parts[0] for f in test_files if len(Path(f).parts) > 1})
    e2e_scripts = [f for f in files if ("e2e" in f.lower() or "playwright" in f.lower()) and Path(f).suffix in (".js", ".mjs", ".ts", ".py")]
    tests_info = {
        "dirs": test_dirs,
        "files": len(test_files),
        "frameworks": sorted(test_fws),
        "e2e_scripts": e2e_scripts[:20],
        "coverage_reports": [f for f in files if f.endswith(("lcov.info", "coverage.xml", "coverage-final.json"))][:10],
    }

    modules = _compute_modules(root, files, test_files, churn_commits, fix_commits, new_files)
    app_kind_signals = _detect_app_kind_signals(ecosystems, files, test_hooks, entry_points)

    return {
        "schema": "qsf/recon@1",
        "target": {
            "path": root.name,
            "source_snapshot": snapshot,
        },
        "languages": languages,
        "ecosystems": ecosystems,
        "platforms": sorted(platforms) or ["generic"],
        "app_kind_signals": app_kind_signals,
        "tests": tests_info,
        "ci": ci,
        "docs": docs,
        "entry_points": entry_points,
        "content_data": content_data,
        "i18n": i18n,
        "test_hooks": test_hooks,
        "git": git_summary,
        "modules": modules,
        "agent_docs": agent_docs,
        "warnings": sorted(set(warnings)),
    }
