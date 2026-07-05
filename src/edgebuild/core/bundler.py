"""Asset Bundler.

Copies models, configs, and general assets into the output directory,
preserving their original relative paths. No transformation of any kind --
if the compiler is the "logic" half of the pipeline, this is the "leave it
alone" half.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from edgebuild.core.project import Project
from edgebuild.utils.filesystem import copy_file
from edgebuild.utils.logging import get_logger


class AssetBundler:
    def bundle(self, project: Project, output_root: Path) -> None:
        log = get_logger()
        all_assets: List[Path] = [*project.assets, *project.configs, *project.models]
        for rel_path in all_assets:
            src = project.root / rel_path
            dst = output_root / rel_path
            copy_file(src, dst)
            log.debug("Bundler: copied %s", rel_path)
