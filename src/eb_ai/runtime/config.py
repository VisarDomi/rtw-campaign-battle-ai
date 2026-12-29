"""Portable path and environment configuration for the AI harness.

Resolves repository roots, game installation paths, runtime artifact directories,
MinGW cross-compiler binaries, and optional host launcher hooks without relying on
hardcoded machine-specific paths.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil


def package_root() -> Path:
    """Return the root directory of the rtw-campaign-battle-ai repository/checkout."""
    here = Path(__file__).resolve()
    src_parent = here.parents[3]
    if (src_parent / "pyproject.toml").is_file() or (src_parent / "native").is_dir():
        return src_parent
    return here.parents[2]


def bound_project_root() -> Path:
    """Resolve the active workspace root.

    Priority:
    1. Frozen harness runtime binding (`runtime-binding.json`) verified against `source-manifest.json`.
    2. Explicit `EB_PROJECT_ROOT` environment variable.
    3. Parent workspace when mounted as a submodule (e.g. `<workspace>/battle-ai`) if it owns `runtime/` or `config/`.
    4. The repository root itself.
    """
    pkg = package_root()
    for base in (pkg, pkg / "src"):
        binding = base / "runtime-binding.json"
        if binding.exists():
            pins = json.loads((base / "source-manifest.json").read_text())
            if hashlib.sha256(binding.read_bytes()).hexdigest() != pins.get("runtime-binding.json"):
                raise RuntimeError("Frozen runtime binding changed")
            record = json.loads(binding.read_text())
            root = Path(record["project_root"])
            if (
                record.get("v") != 1
                or record.get("harness_source") != str(base)
                or not root.is_absolute()
                or root.resolve() != root
            ):
                raise RuntimeError("Invalid frozen runtime binding")
            return root
    env_root = os.environ.get("EB_PROJECT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    parent = pkg.parent
    if pkg.name == "battle-ai" and ((parent / "runtime").is_dir() or (parent / "config").is_dir()):
        return parent
    return pkg


def game_dir() -> Path:
    """Return the local Rome: Total War / Europa Barbarorum installation directory."""
    env = os.environ.get("EB_GAME_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Documents" / "Games" / "EB"


def game_data_dir() -> Path:
    """Return the mod data directory (typically `<EB_GAME_DIR>/EB`)."""
    env = os.environ.get("EB_GAME_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return game_dir() / "EB"


def runtime_dir() -> Path:
    """Return the local untracked runtime directory for sessions, builds, and caches."""
    env = os.environ.get("EB_RUNTIME_DIR")
    if env:
        return Path(env).expanduser()
    return bound_project_root() / "runtime" / "battle-ai"


def production_prefix_dir() -> Path:
    """Return the Proton/Wine prefix directory for normal gameplay."""
    env = os.environ.get("EB_WINEPREFIX")
    if env:
        return Path(env).expanduser()
    return bound_project_root() / "runtime" / "proton-prefix"


def mingw_compiler() -> Path:
    """Locate the 32-bit Win32 MinGW GCC cross-compiler."""
    env = os.environ.get("EB_MINGW_CC")
    if env:
        return Path(env).expanduser()
    local = bound_project_root() / "tools" / "system" / "usr" / "bin" / "i686-w64-mingw32-gcc-win32"
    if local.is_file():
        return local
    for candidate in ("i686-w64-mingw32-gcc-win32", "i686-w64-mingw32-gcc"):
        found = shutil.which(candidate)
        if found:
            return Path(found)
    return local


def host_script(name: str, env_var: str | None = None) -> Path:
    """Resolve an optional host integration script (e.g. UMU launcher or idle lease helper)."""
    if env_var and os.environ.get(env_var):
        return Path(os.environ[env_var]).expanduser()
    return bound_project_root() / "scripts" / name


def docs_dir() -> Path:
    """Return the repository documentation directory."""
    return package_root() / "docs"
