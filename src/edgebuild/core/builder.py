"""Builder: coordinates Load -> Analyze -> Rewrite -> Compile -> Bundle ->
Output Generation.

This is the only place that sequences the pipeline; every stage above is
independently testable and doesn't know about its neighbors.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from edgebuild.core.analyzer import ProjectAnalyzer
from edgebuild.core.bundler import AssetBundler
from edgebuild.core.compiler import Compiler, CompilerError, get_backend
from edgebuild.core.constants import DEFAULT_COMPILER_BACKEND, DEFAULT_OUTPUT_DIR
from edgebuild.core.loader import Loader
from edgebuild.core.project import Project
from edgebuild.core.rewriter import ImportRewriter
from edgebuild.utils.filesystem import ensure_clean_dir, write_text
from edgebuild.utils.logging import get_logger


class BuildError(Exception):
    pass


@dataclass
class BuildResult:
    project: Project
    output_root: Path
    module_count: int
    asset_count: int
    backend: str


class Builder:
    def __init__(self, venv: Optional[Path] = None):
        self._loader = Loader()
        self._analyzer = ProjectAnalyzer(venv=venv)

    def analyze_only(self, source: Path, entry_point: Optional[str] = None) -> Project:
        """Used by `edgebuild inspect` -- runs Load + Analyze only."""
        workspace = self._loader.load(source, entry_point)
        return self._analyzer.analyze(workspace, entry_point)

    def build(
        self,
        source: Path,
        output: Optional[Path] = None,
        backend: str = DEFAULT_COMPILER_BACKEND,
        nuitka_options: Optional[List[str]] = None,
        entry_point: Optional[str] = None,
    ) -> BuildResult:
        log = get_logger()
        output_root = Path(output) if output else Path.cwd() / DEFAULT_OUTPUT_DIR

        if backend == "copy":
            log.warning(
                "Building with the 'copy' backend: company_core/ will "
                "contain plain, readable .py source with no compilation "
                "or protection. Use --backend nuitka for a real build."
            )

        log.info("Loading project from %s", source)
        workspace = self._loader.load(source, entry_point)

        log.info("Analyzing project structure")
        project = self._analyzer.analyze(workspace, entry_point)

        if not project.is_buildable():
            lines = [
                f"  {u.module} (line {u.line}): {u.detail}"
                for u in project.unresolved_imports
            ]
            raise BuildError(
                "Build blocked by unresolved imports:\n" + "\n".join(lines)
            )

        log.info(
            "Found %d internal modules, %d assets, %d configs, %d models",
            len(project.modules), len(project.assets), len(project.configs), len(project.models),
        )

        log.info("Rewriting internal imports")
        rewriter = ImportRewriter(project)
        rewritten_sources = rewriter.rewrite_all()

        log.info("Preparing output directory: %s", output_root)
        ensure_clean_dir(output_root)

        # The entry point stays at output root, rewritten, under its
        # original filename -- whatever that was (main.py, app.py, ...).
        entry_dotted = next(
            dotted for dotted, info in project.modules.items() if info.is_entry_point
        )
        write_text(output_root / project.main_file.name, rewritten_sources[entry_dotted])

        log.info("Compiling internal modules into company_core/ (backend: %s)", backend)
        try:
            compiler = Compiler(backend=get_backend(backend, nuitka_options=nuitka_options))
            compiler.compile(project, rewritten_sources, output_root)
        except CompilerError as e:
            raise BuildError(str(e)) from e

        log.info("Bundling assets")
        bundler = AssetBundler()
        bundler.bundle(project, output_root)

        log.info("Build complete: %s", output_root)

        return BuildResult(
            project=project,
            output_root=output_root,
            module_count=len(project.modules),
            asset_count=len(project.assets) + len(project.configs) + len(project.models),
            backend=backend,
        )