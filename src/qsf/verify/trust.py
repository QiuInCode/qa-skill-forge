"""Host-controlled execution authorization store (DESIGN.md §7.2 & §16.1).

Stored strictly in host config (~/.config/qsf/trust.json or $QSF_HOME/trust.json),
NEVER inside the target repository, so untrusted repos cannot forge approval.
Each entry binds (repo_realpath, cmd_signature_sha256, expanded_script_sha256).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from qsf.paths import host_config_dir
from qsf.safety import CommandAnalysis


def trust_file_path(config_dir: Optional[Path] = None) -> Path:
    base = config_dir if config_dir is not None else host_config_dir()
    return base / "trust.json"


def _load_trust(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {"schema": "qsf/trust@1", "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data
    except Exception:
        pass
    return {"schema": "qsf/trust@1", "entries": []}


def _save_trust(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def is_command_trusted(
    repo_root: Path,
    analysis: CommandAnalysis,
    *,
    config_dir: Optional[Path] = None,
) -> bool:
    """Return True iff exact (repo_realpath, cmd_signature_sha256, expanded_script_sha256) is approved."""
    real_repo = str(repo_root.resolve())
    sig_sha = analysis.cmd_signature_sha256
    exp_sha = analysis.expanded_script_sha256
    data = _load_trust(trust_file_path(config_dir))
    for entry in data.get("entries", []):
        if (
            entry.get("repo_realpath") == real_repo
            and entry.get("cmd_signature_sha256") == sig_sha
            and entry.get("expanded_script_sha256") == exp_sha
        ):
            return True
    return False


def grant_command_trust(
    repo_root: Path,
    analyses: Iterable[CommandAnalysis],
    *,
    granted_by: str = "user",
    config_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Persist host-side trust entries for the given analyzed commands (never grants destructive)."""
    path = trust_file_path(config_dir)
    data = _load_trust(path)
    entries: List[Dict[str, Any]] = data.setdefault("entries", [])
    real_repo = str(repo_root.resolve())
    now = datetime.now(timezone.utc).isoformat()

    existing_keys = {
        (e.get("repo_realpath"), e.get("cmd_signature_sha256"), e.get("expanded_script_sha256"))
        for e in entries
    }
    added: List[Dict[str, Any]] = []
    for a in analyses:
        if a.level == "destructive":
            continue
        key = (real_repo, a.cmd_signature_sha256, a.expanded_script_sha256)
        if key in existing_keys:
            continue
        rec = {
            "repo_realpath": real_repo,
            "cmd": a.raw_cmd,
            "cwd": a.cwd,
            "env_vars": a.env_vars,
            "level": a.level,
            "cmd_signature_sha256": a.cmd_signature_sha256,
            "expanded_script_sha256": a.expanded_script_sha256,
            "granted_by": granted_by,
            "granted_at": now,
        }
        entries.append(rec)
        existing_keys.add(key)
        added.append(rec)
    _save_trust(path, data)
    return added
