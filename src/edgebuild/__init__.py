"""EdgeBuild as a library.

    from edgebuild import Builder

    builder = Builder()  # add venv=Path(...) to point at a deploy env
    result = builder.build("path/to/project", output="build/")
    print(result.output_root, result.module_count)

    project = builder.analyze_only("path/to/project")
    print(project.modules)
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Union

from edgebuild.core.builder import Builder, BuildError, BuildResult
from edgebuild.core.constants import DEFAULT_COMPILER_BACKEND
from edgebuild.core.project import ModuleInfo, Project, UnresolvedImport

__all__ = [
    "Builder",
    "BuildResult",
    "BuildError",
    "Project",
    "ModuleInfo",
    "UnresolvedImport",
    "build",
    "inspect_project",
]

__version__ = "0.1.0"


def build(
    source: Union[str, Path],
    output: Optional[Union[str, Path]] = None,
    backend: str = DEFAULT_COMPILER_BACKEND,
    venv: Optional[Union[str, Path]] = None,
    entry_point: Optional[str] = None,
    nuitka_options: Optional[List[str]] = None,
) -> BuildResult:
    builder = Builder(venv=Path(venv) if venv else None)
    return builder.build(
        Path(source),
        Path(output) if output else None,
        backend=backend,
        nuitka_options=nuitka_options,
        entry_point=entry_point,
    )


def inspect_project(
    source: Union[str, Path],
    venv: Optional[Union[str, Path]] = None,
    entry_point: Optional[str] = None,
) -> Project:
    builder = Builder(venv=Path(venv) if venv else None)
    return builder.analyze_only(Path(source), entry_point=entry_point)