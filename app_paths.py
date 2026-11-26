"""Stable filesystem locations for source and PyInstaller builds."""

from __future__ import annotations

import sys
from pathlib import Path


def application_root() -> Path:
    """Return the directory that owns writable configuration and data."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_root() -> Path:
    """Return the directory containing bundled read-only application files."""
    bundled_root = getattr(sys, "_MEIPASS", None)
    if bundled_root:
        return Path(bundled_root).resolve()
    return Path(__file__).resolve().parent


APP_ROOT = application_root()
RESOURCE_ROOT = resource_root()


def resolve_app_path(value: str | None, default: Path) -> Path:
    """Resolve an env-configured path relative to the app/executable directory."""
    configured = Path(value.strip()).expanduser() if value and value.strip() else default
    if not configured.is_absolute():
        configured = APP_ROOT / configured
    return configured.resolve()
