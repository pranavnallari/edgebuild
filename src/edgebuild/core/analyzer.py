"""Project Analyzer.

Discovers project structure, classifies every import in every internal
module, and produces the immutable Project model that every later stage
consumes.

Design notes (see docs/DECISIONS.md for the full rationale):

* Module discovery is resolution-based, not heuristic: a top-level import
  name is "internal" iff it resolves to a .py file or package under the
  project root, "third_party" iff it resolves under the target venv's
  site-packages, "stdlib" iff it's a known stdlib top-level name, and
  "unknown" otherwise. Unknown imports block the build rather than being
  silently guessed at.

* Dynamic imports (`importlib.import_module(...)`, `__import__(...)`) are
  only considered resolvable when the target is a string literal. Anything
  computed at runtime is recorded as an UnresolvedImport.

* Imports inside `if TYPE_CHECKING:` blocks are intentionally not
  descended into for classification purposes -- they never execute, so an
  internal reference there can't break the deployed program, and forcing
  users to satisfy the resolver for type-only imports would be needless
  friction.
"""

from __future__ import annotations

import ast
import fnmatch
from pathlib import Path
from typing import Optional

from edgebuild.core.constants import (
    ASSET_FILE_EXTENSIONS,
    DEFAULT_ENTRY_POINT_NAME,
    IGNORED_DIR_NAMES,
    IGNORED_FILE_NAMES,
)


from edgebuild.core.project import ModuleInfo, Project, UnresolvedImport
from edgebuild.utils.hashing import sha256_of_file
from edgebuild.utils.imports import (
    classify_import,
    get_site_packages_dirs,
    get_stdlib_module_names,
)
from edgebuild.utils.logging import get_logger


class AnalyzerError(Exception):
    pass


def _is_ignored_dir_name(name: str) -> bool:
    """Match a directory name against IGNORED_DIR_NAMES, which mixes exact
    names ("__pycache__", "build") with glob patterns ("*.egg-info").
    Plain `in` set membership only ever matches the exact-name entries --
    a directory literally named "mypkg.egg-info" would never match the
    literal string "*.egg-info" -- so patterns need fnmatch explicitly.
    """
    return any(
        fnmatch.fnmatch(name, pattern) if "*" in pattern else name == pattern
        for pattern in IGNORED_DIR_NAMES
    )


def _is_type_checking_test(node: ast.expr) -> bool:
    """Match `TYPE_CHECKING` or `typing.TYPE_CHECKING` as an `if` test."""
    if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING":
        return True
    return False


class _ImportVisitor(ast.NodeVisitor):
    """Walks a module's AST and records every top-level import name seen,
    skipping the bodies of `if TYPE_CHECKING:` blocks.
    """

    def __init__(self) -> None:
        self.import_names: list[tuple[str, int]] = []  # (top_level_name, lineno)
        self.dynamic_imports: list[tuple[Optional[str], int]] = []  # (literal or None, lineno)
        # Dotted `import X.Y` with no `as` clause: (full_dotted_name, lineno).
        # These can't be safely rewritten (see rewriter.py docstring) so the
        # analyzer flags them explicitly rather than letting the rewriter
        # silently break the binding.
        self.unsafe_dotted_imports: list[tuple[str, int]] = []

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking_test(node.test):
            # Don't descend into the TYPE_CHECKING branch; do still walk
            # the else branch normally.
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".")[0]
            self.import_names.append((top, node.lineno))
            if alias.asname is None and "." in alias.name:
                self.unsafe_dotted_imports.append((alias.name, node.lineno))
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level and node.level > 0:
            # Relative import (from . import x / from .sub import y).
            # These resolve within whatever package the module ends up in
            # and don't need classification against project root / venv.
            self.generic_visit(node)
            return
        if node.module:
            top = node.module.split(".")[0]
            self.import_names.append((top, node.lineno))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        target = None
        if isinstance(node.func, ast.Attribute) and node.func.attr == "import_module":
            target = node
        elif isinstance(node.func, ast.Name) and node.func.id in ("__import__", "import_module"):
            target = node

        if target is not None and target.args:
            first = target.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                self.dynamic_imports.append((first.value.split(".")[0], node.lineno))
            else:
                self.dynamic_imports.append((None, node.lineno))
        self.generic_visit(node)


class ProjectAnalyzer:
    def __init__(self, venv: Optional[Path] = None):
        self._venv = venv

    def analyze(self, workspace: Path, entry_point: Optional[str] = None) -> Project:
        log = get_logger()
        workspace = workspace.resolve()
        entry_point = entry_point or DEFAULT_ENTRY_POINT_NAME
        self._entry_point = entry_point
        main_file = workspace / entry_point
        if not main_file.exists():
            raise AnalyzerError(f"{entry_point} not found at {workspace}")

        py_files, asset_files = self._walk(workspace)
        log.debug("Analyzer: found %d python files, %d asset files", len(py_files), len(asset_files))

        modules: dict[str, ModuleInfo] = {}
        packages: set[str] = set()

        for abs_path in py_files:
            rel_path = abs_path.relative_to(workspace)
            dotted = self._dotted_name(rel_path)
            is_init = abs_path.name == "__init__.py"
            is_entry = rel_path == Path(self._entry_point)
            modules[dotted] = ModuleInfo(
                dotted_name=dotted,
                relative_path=rel_path,
                absolute_path=abs_path,
                is_package_init=is_init,
                is_entry_point=is_entry,
                content_hash=sha256_of_file(abs_path),
            )

            # Register every ancestor directory as an internal package.
            # This deliberately covers PEP 420 implicit namespace packages
            # (a directory with .py files but no __init__.py) as well as
            # regular packages -- either way, a submodule living inside
            # `some/dir` means Python treats `some` and `some.dir` as
            # packages at import time, and callers of `classify_import`
            # need that reflected regardless of whether __init__.py exists.
            parent_parts = rel_path.parent.parts
            for i in range(1, len(parent_parts) + 1):
                packages.add(".".join(parent_parts[:i]))

        stdlib_names = get_stdlib_module_names()
        site_packages_dirs = get_site_packages_dirs(self._venv)

        dependency_graph: dict[str, set[str]] = {}
        unresolved: list[UnresolvedImport] = []

        # A lookup from a bare top-level name (e.g. "detector" or "sensors")
        # to the dotted module/package name(s) it could refer to, so we can
        # map "import detector" back to the right modules-dict key even
        # when the module lives at e.g. "detector" vs a package "detector".
        top_level_index = self._build_top_level_index(modules, packages)

        for dotted, info in modules.items():
            source = info.absolute_path.read_text(encoding="utf-8")
            try:
                tree = ast.parse(source, filename=str(info.relative_path))
            except SyntaxError as e:
                raise AnalyzerError(f"Syntax error parsing {info.relative_path}: {e}") from e

            visitor = _ImportVisitor()
            visitor.visit(tree)

            deps: set[str] = set()
            for top_name, lineno in visitor.import_names:
                classification = classify_import(top_name, workspace, site_packages_dirs, stdlib_names)
                if classification == "internal":
                    target = top_level_index.get(top_name)
                    if target:
                        deps.add(target)
                elif classification == "unknown":
                    unresolved.append(UnresolvedImport(
                        module=dotted,
                        line=lineno,
                        detail=(
                            f"import '{top_name}' does not resolve to an internal module, "
                            f"a stdlib module, or a package in the target venv's "
                            f"site-packages. Point --venv at the deployment "
                            f"environment if this is a third-party dependency."
                        ),
                    ))

            for full_dotted, lineno in visitor.unsafe_dotted_imports:
                top_name = full_dotted.split(".")[0]
                classification = classify_import(top_name, workspace, site_packages_dirs, stdlib_names)
                if classification == "internal":
                    unresolved.append(UnresolvedImport(
                        module=dotted,
                        line=lineno,
                        detail=(
                            f"'import {full_dotted}' (dotted, no 'as' clause) targets an "
                            f"internal package and can't be safely rewritten -- Python "
                            f"binds only the top-level name '{top_name}' for this form, "
                            f"and preserving that binding while relocating the module "
                            f"under company_core would require an attribute chain a "
                            f"single 'as' clause can't express. Rewrite as "
                            f"'import {full_dotted} as {full_dotted.split('.')[-1]}' or "
                            f"'from {'.'.join(full_dotted.split('.')[:-1]) or full_dotted} "
                            f"import {full_dotted.split('.')[-1]}' instead."
                        ),
                    ))

            for literal, lineno in visitor.dynamic_imports:
                if literal is None:
                    unresolved.append(UnresolvedImport(
                        module=dotted,
                        line=lineno,
                        detail=(
                            "dynamic import (importlib.import_module/__import__) with a "
                            "non-literal argument -- EdgeBuild cannot verify or rewrite "
                            "this at build time. Refactor to a static import, or if this "
                            "must stay dynamic, ensure it never targets an internal "
                            "module (only stdlib/third-party names)."
                        ),
                    ))
                    continue
                classification = classify_import(literal, workspace, site_packages_dirs, stdlib_names)
                if classification == "internal":
                    target = top_level_index.get(literal)
                    if target:
                        deps.add(target)
                elif classification == "unknown":
                    unresolved.append(UnresolvedImport(
                        module=dotted,
                        line=lineno,
                        detail=f"dynamic import target '{literal}' does not resolve to any known module",
                    ))

            dependency_graph[dotted] = deps

        assets, configs, models = self._classify_assets(workspace, asset_files)

        return Project(
            root=workspace,
            main_file=main_file,
            modules=modules,
            packages=packages,
            assets=assets,
            configs=configs,
            models=models,
            dependency_graph=dependency_graph,
            unresolved_imports=unresolved,
            metadata={
                "module_count": str(len(modules)),
                "package_count": str(len(packages)),
            },
        )

    # -- helpers -----------------------------------------------------------

    def _walk(self, workspace: Path) -> tuple[list[Path], list[Path]]:
        py_files: list[Path] = []
        asset_files: list[Path] = []

        def _recurse(dir_path: Path) -> None:
            for entry in sorted(dir_path.iterdir()):
                if entry.is_dir():
                    if _is_ignored_dir_name(entry.name):
                        continue
                    # Every directory is walked the same way, including
                    # `models/`, `config/`, `assets/`, etc. Those directory
                    # names still matter for bucketing non-Python assets
                    # (see `_classify_assets`), but a directory name alone
                    # no longer exempts the .py files inside it from being
                    # treated as internal modules -- every non-main Python
                    # file anywhere in the project gets discovered,
                    # rewritten, and compiled like any other, regardless
                    # of which folder it happens to live in.
                    _recurse(entry)
                elif entry.is_file():
                    if entry.name in IGNORED_FILE_NAMES:
                        continue
                    if entry.suffix == ".py":
                        py_files.append(entry)
                    elif entry.suffix.lower() in ASSET_FILE_EXTENSIONS:
                        asset_files.append(entry)
                    # Files with unrecognized extensions are silently
                    # skipped (e.g. README, LICENSE) -- they're neither
                    # code nor deployment assets.

        _recurse(workspace)
        return py_files, asset_files

    def _dotted_name(self, rel_path: Path) -> str:
        parts = list(rel_path.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
            if not parts:
                return ""  # root __init__.py, shouldn't normally occur
        # No special-casing of the entry point needed here: a top-level
        # file's dotted name is just its stem regardless of what it's
        # named (main.py -> "main", app.py -> "app", run_service.py ->
        # "run_service") -- the general join below already produces that.
        return ".".join(parts)

    def _build_top_level_index(
        self, modules: dict[str, ModuleInfo], packages: set[str]
    ) -> dict[str, str]:
        """Map a bare top-level import name (what appears in `import X` or
        `from X import y`) to the dotted module/package name used as the
        key in `modules`/`dependency_graph`.
        """
        index: dict[str, str] = {}
        for dotted, info in modules.items():
            if info.is_entry_point:
                continue
            top = dotted.split(".")[0]
            # Prefer package roots over deeply nested same-named modules;
            # first writer wins is fine here since collisions at the
            # top-level component are structurally rare (that would require
            # e.g. both "utils.py" and "utils/__init__.py" at project root,
            # which the filesystem itself won't allow).
            index.setdefault(top, top)
        for pkg in packages:
            top = pkg.split(".")[0]
            index.setdefault(top, top)
        return index

    def _classify_assets(
        self, workspace: Path, asset_files: list[Path]
    ) -> tuple[list[Path], list[Path], list[Path]]:
        assets: list[Path] = []
        configs: list[Path] = []
        models: list[Path] = []

        model_exts = {".onnx", ".pt", ".pth", ".tflite", ".pb", ".h5", ".engine", ".bin"}
        config_exts = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env"}

        for f in asset_files:
            rel = f.relative_to(workspace)
            top_dir = rel.parts[0].lower() if len(rel.parts) > 1 else ""
            if top_dir in ("models", "model") or f.suffix.lower() in model_exts:
                models.append(rel)
            elif top_dir in ("config", "configs") or f.suffix.lower() in config_exts:
                configs.append(rel)
            else:
                assets.append(rel)

        return assets, configs, models
