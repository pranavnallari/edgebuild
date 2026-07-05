"""Loader: the first pipeline stage.

Responsibility is narrow and literal: given a folder or a zip archive,
produce a workspace directory that the Analyzer can walk. The loader never
writes into the caller's source folder — if a folder is given directly, we
read from it in place (nothing to copy); if a zip is given, we extract to
a fresh temp directory that's safe to leave untouched afterwards.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from edgebuild.core.constants import DEFAULT_ENTRY_POINT_NAME
from edgebuild.utils.filesystem import extract_zip, is_zip
from edgebuild.utils.logging import get_logger


class LoaderError(Exception):
    pass


class Loader:
    def load(self, source: Path, entry_point: Optional[str] = None) -> Path:
        source = Path(source).resolve()
        log = get_logger()
        entry_point = entry_point or DEFAULT_ENTRY_POINT_NAME

        if not source.exists():
            raise LoaderError(f"Input path does not exist: {source}")

        if is_zip(source):
            log.debug("Loader: extracting zip %s", source)
            workspace = extract_zip(source)
        elif source.is_dir():
            workspace = source
        else:
            raise LoaderError(
                f"Input must be a directory or a .zip archive, got: {source}"
            )

        self._validate(workspace, entry_point)
        return workspace

    def _validate(self, workspace: Path, entry_point: str) -> None:
        entry_file = workspace / entry_point
        if not entry_file.exists():
            raise LoaderError(
                f"No {entry_point} found at project root ({workspace}). "
                f"EdgeBuild requires the entry point to live at the top "
                f"level of the project, not nested in a subdirectory."
            )