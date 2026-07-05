"""Filesystem helpers used by the Loader and Output Generator.

These are intentionally dumb: no project-awareness lives here. Anything
that needs to know what a "module" or "asset" is belongs in the analyzer,
not here.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path


def is_zip(path: Path) -> bool:
    return path.is_file() and zipfile.is_zipfile(path)


def extract_zip(zip_path: Path) -> Path:
    """Extract a zip archive into a fresh temp directory and return it.

    If the zip contains a single top-level directory (the common case for
    "project.zip" containing "project/"), that inner directory is treated
    as the workspace root so paths line up with the folder-input case.
    """
    workspace = Path(tempfile.mkdtemp(prefix="edgebuild-ws-"))
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(workspace)

    entries = [p for p in workspace.iterdir() if not p.name.startswith("__MACOSX")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return workspace


def ensure_clean_dir(path: Path) -> None:
    """Create `path`, wiping it first if it already exists."""
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
