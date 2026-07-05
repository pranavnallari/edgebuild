"""The Project model.

Everything after the analyzer operates only on this model. It is treated
as immutable once produced: later stages (rewriter, compiler, bundler)
read from it but never mutate it in place. If a stage needs derived data,
it computes and returns a new value rather than patching the Project.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set


@dataclass(frozen=True)
class ModuleInfo:
    """A single internal Python module discovered in the project."""

    # Dotted module name relative to the project root, e.g. "sensors.camera"
    # for sensors/camera.py, or "detector" for detector.py, or "main" for
    # main.py. This is the key used everywhere else (dependency_graph,
    # rewriter lookups, compiler output paths).
    dotted_name: str

    # Path relative to project root, e.g. Path("sensors/camera.py").
    relative_path: Path

    # Absolute path on disk (inside the loaded workspace).
    absolute_path: Path

    # True if this file is a package's __init__.py.
    is_package_init: bool = False

    # True only for the project's single entry point (main.py at root).
    is_entry_point: bool = False

    content_hash: str = ""


@dataclass(frozen=True)
class UnresolvedImport:
    """A build-blocking import EdgeBuild could not safely classify or
    rewrite. Surfacing these as data (rather than raising immediately from
    deep inside the analyzer) lets `edgebuild inspect` show all of them at
    once instead of stopping at the first one.
    """

    module: str          # dotted_name of the module containing the import
    line: int
    detail: str          # human-readable explanation


@dataclass(frozen=True)
class Project:
    root: Path
    main_file: Path  # absolute path to main.py

    # dotted_name -> ModuleInfo, for every internal Python module including
    # main.py itself.
    modules: Dict[str, ModuleInfo]

    # dotted names of packages (directories with __init__.py).
    packages: Set[str]

    # Non-Python resource files, as paths relative to project root.
    assets: List[Path]
    configs: List[Path]
    models: List[Path]

    # dotted_name -> set of dotted names of internal modules it imports.
    dependency_graph: Dict[str, Set[str]]

    # Anything the analyzer couldn't classify or safely rewrite later.
    # A non-empty list here should block compilation.
    unresolved_imports: List[UnresolvedImport] = field(default_factory=list)

    metadata: Dict[str, str] = field(default_factory=dict)

    def is_buildable(self) -> bool:
        return len(self.unresolved_imports) == 0
