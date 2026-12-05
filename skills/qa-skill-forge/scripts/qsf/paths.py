"""Resource path resolver supporting both repo checkout and synced self-contained meta-skill."""

from __future__ import annotations

import os
from pathlib import Path


def package_data_root() -> Path:
    """Return directory containing `schemas/`, `kb/`, and `templates/`."""
    pkg_dir = Path(__file__).resolve().parent
    embedded = pkg_dir / "_data"
    if (embedded / "schemas").is_dir():
        return embedded
    return pkg_dir.parents[1]


def schemas_dir() -> Path:
    return package_data_root() / "schemas"


def kb_dir() -> Path:
    return package_data_root() / "kb"


def templates_dir() -> Path:
    return package_data_root() / "templates"


def host_config_dir() -> Path:
    """Host-controlled config dir (~/.config/qsf), NEVER inside target repository."""
    if os.environ.get("QSF_HOME"):
        return Path(os.environ["QSF_HOME"]).expanduser().resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return (Path(xdg).expanduser() / "qsf").resolve()
    return (Path.home() / ".config" / "qsf").resolve()
