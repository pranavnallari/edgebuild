"""Compiler.

Phase 1 shipped with a single, intentionally trivial backend: rewritten
.py source copied verbatim into company_core/. Phase 2 adds the real one
-- Nuitka -- which compiles the *entire* company_core package tree into a
single merged native extension in one invocation (not one .so per
module), selected via `Compiler(backend=...)` / `edgebuild build
--backend`.

Both backends share one substrate: `_write_plain_tree()` materializes
every internal module's rewritten source as plain .py files mirroring the
project's directory structure, synthesizing __init__.py where the source
used implicit namespace packages (see docs/DECISIONS.md #4, #6b). What
happens to that tree afterward is the only thing that differs per
backend:

- `CopyBackend` ("copy"): that plain tree *is* the final output --
  written directly into company_core/ in the build's output directory.
  Zero external dependencies, zero protection. Library-level default
  (`Compiler()` / `Builder()` with no `backend=`), so the test suite never
  needs a C toolchain, and it doubles as a fast local debug build.
- `NuitkaBackend` ("nuitka"): the plain tree is written into a scratch
  directory first, then compiled *as a whole package* via
  `python -m nuitka --module --include-package=company_core`, which
  embeds every submodule into one merged compiled extension rather than
  producing a separate .so per file. The resulting single file (e.g.
  `company_core.cpython-312-x86_64-linux-gnu.so`) is moved directly into
  the output root, sitting alongside main.py -- there is no company_core/
  directory at all in this mode, since there's nothing left to put in
  one: it's all inside that one file. CLI default for `edgebuild build`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Union

from edgebuild.core.constants import COMPANY_CORE_DIR, DEFAULT_COMPILER_BACKEND
from edgebuild.core.project import Project
from edgebuild.utils.filesystem import write_text
from edgebuild.utils.logging import get_logger


class CompilerError(Exception):
    pass


def _write_plain_tree(project: Project, rewritten_sources: Dict[str, str], core_root: Path) -> Path:
    """Write every non-`main` internal module as plain, rewritten .py
    source under `core_root`, mirroring the project's relative paths
    exactly (see docs/DECISIONS.md #4: this is what makes namespace
    collisions structurally impossible and keeps relative imports within
    a package correct with no rewriting). Synthesizes an empty
    `__init__.py` for any directory that needs to become a real package
    under `core_root` but didn't have one in the source project
    (namespace packages, #6b) -- but never for a directory where the
    source project already has a *real* `__init__.py`, since that's
    already tracked in `project.modules` and gets written by the loop
    below like any other module; synthesizing an extra placeholder there
    too would just get silently overwritten under this function's own
    plain-.py output (harmless here), but callers that compile this tree
    afterward (like `NuitkaBackend`) must never see two different
    candidate `__init__` files for the same package, so it's tracked
    explicitly via `is_package_init` rather than inferred from "does
    __init__.py already exist on disk".

    Returns `core_root`.
    """
    core_root.mkdir(parents=True, exist_ok=True)

    real_init_dirs = {
        info.relative_path.parent
        for info in project.modules.values()
        if info.is_package_init
    }

    created_dirs: set[Path] = set()

    for dotted, info in project.modules.items():
        if info.is_entry_point:
            continue  # entry point stays at output root, handled by Builder

        dest = core_root / info.relative_path
        dest.parent.mkdir(parents=True, exist_ok=True)

        d = dest.parent
        while d != core_root and d not in created_dirs:
            created_dirs.add(d)
            if d.relative_to(core_root) not in real_init_dirs:
                init_file = d / "__init__.py"
                if not init_file.exists():
                    init_file.write_text("", encoding="utf-8")
            d = d.parent

        write_text(dest, rewritten_sources[dotted])

    # company_core/ itself needs an __init__ -- it's a synthetic package
    # root with no source-project equivalent, so it's always a plain
    # empty file.
    core_init = core_root / "__init__.py"
    if not core_init.exists():
        core_init.write_text("", encoding="utf-8")

    return core_root


class CompilerBackend(Protocol):
    """A backend turns a whole Project + its rewritten sources into
    whatever `company_core` ends up being in the output: a directory of
    plain .py files (`CopyBackend`), or a single merged compiled extension
    file (`NuitkaBackend`). Returns the path actually produced (a
    directory or a file) so the caller can log/verify it without needing
    to know the backend's output shape.
    """

    name: str

    def compile(self, project: Project, rewritten_sources: Dict[str, str], output_root: Path) -> Path:
        ...


class CopyBackend:
    """Phase 1 behavior: the plain rewritten-source tree *is* the output,
    written into `company_core/`. No compilation, no protection -- fully
    readable source. Zero external dependencies, which is exactly why
    this stays the default for `Compiler()` / `Builder()` at the library
    level.
    """

    name = "copy"

    def compile(self, project: Project, rewritten_sources: Dict[str, str], output_root: Path) -> Path:
        return _write_plain_tree(project, rewritten_sources, output_root / COMPANY_CORE_DIR)


class NuitkaBackend:
    """Phase 2 real backend. Compiles the *entire* company_core package
    tree into one merged native CPython extension via a single
    `python -m nuitka --module --include-package=company_core` call.

    Design notes:

    - `--include-package=company_core` is what merges everything into one
      file: Nuitka's default module-compile behavior, if given only a
      package directory with no `--include-package`, compiles just that
      package's own `__init__.py` and leaves submodule imports as
      ordinary Python imports resolved from separate files on disk (which
      is what produced one `.so` per module before this revision).
      `--include-package` tells it to follow into every submodule of
      `company_core` and embed them all into the single resulting
      extension, which then serves `import company_core.sensors.imu`
      internally at runtime with no separate files needed for any of it.
    - Scoped to `company_core` only -- third-party imports elsewhere in
      the rewritten source are left as ordinary imports resolved against
      the deployment venv at runtime, same as before; nothing outside
      `company_core` is ever bundled or compiled (see README: "Third-party
      libraries are never bundled").
    - Compiling the whole tree in one shot (rather than one module per
      subprocess call, as an earlier revision of this backend did) also
      means Nuitka sees the real package structure natively, so relative
      imports between internal modules need no special handling here --
      it's compiling an actual, intact package, not isolated files.
    - The output filename's platform/ABI tag (e.g.
      `.cpython-312-x86_64-linux-gnu.so` on Linux, `.pyd` on Windows) is
      never hardcoded -- whatever Nuitka actually produces is moved as-is,
      since the tag depends on the interpreter build, ABI, and
      architecture running the build.
    - `main.py` is never compiled by any backend -- it stays a plain
      rewritten entry point at the output root either way, and it's the
      one file that survives as a directly-readable .py in the deployed
      output regardless of backend.
    """

    name = "nuitka"

    def __init__(self, extra_args: Optional[List[str]] = None) -> None:
        self._extra_args = list(extra_args) if extra_args else []
        self._checked = False

    def _check_available(self) -> None:
        if self._checked:
            return
        try:
            subprocess.run(
                [sys.executable, "-m", "nuitka", "--version"],
                capture_output=True, check=True, text=True,
            )
        except FileNotFoundError as e:
            raise CompilerError(
                "Nuitka is not installed in this interpreter. Install it "
                "with `pip install edgebuild[compile]` or `pip install "
                "nuitka` -- a working C compiler (gcc/clang on "
                "Linux/macOS, MSVC on Windows) must also be available on "
                "PATH. Use `--backend copy` for an uncompiled debug build "
                "in the meantime."
            ) from e
        except subprocess.CalledProcessError as e:
            raise CompilerError(
                f"`python -m nuitka --version` failed:\n{e.stderr}"
            ) from e
        self._checked = True

    def compile(self, project: Project, rewritten_sources: Dict[str, str], output_root: Path) -> Path:
        self._check_available()
        log = get_logger()

        scratch = Path(tempfile.mkdtemp(prefix="edgebuild-nuitka-"))
        try:
            pkg_dir = scratch / COMPANY_CORE_DIR
            _write_plain_tree(project, rewritten_sources, pkg_dir)

            build_dir = scratch / "build"
            build_dir.mkdir()

            cmd = [
                sys.executable, "-m", "nuitka",
                "--module",
                f"--include-package={COMPANY_CORE_DIR}",
                "--no-pyi-file",
                "--remove-output",
                "--assume-yes-for-downloads",
                f"--output-dir={build_dir}",
                *self._extra_args,
                str(pkg_dir),
            ]
            log.debug("Compiler(nuitka): %s", " ".join(cmd))
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise CompilerError(
                    f"Nuitka failed compiling {COMPANY_CORE_DIR}/ as a "
                    f"single merged extension:\n{result.stderr or result.stdout}"
                )

            compiled = self._find_compiled_output(build_dir, COMPANY_CORE_DIR)
            dest = output_root / compiled.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(compiled), str(dest))
            return dest
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    @staticmethod
    def _find_compiled_output(build_dir: Path, stem: str) -> Path:
        """Locate the single compiled extension Nuitka produced for the
        `company_core` package.

        Deliberately does not hardcode a platform extension suffix (it
        varies by interpreter ABI/architecture) -- instead take whichever
        file named `{stem}.*` Nuitka left behind, excluding report/stub
        files that `--remove-output --no-pyi-file` should already have
        stripped but which older Nuitka versions may still emit.
        """
        candidates = sorted(
            p for p in build_dir.rglob(f"{stem}.*")
            if p.is_file() and p.suffix not in (".pyi", ".txt")
        )
        if not candidates:
            raise CompilerError(
                f"Nuitka reported success but no single merged compiled "
                f"output for '{stem}' was found under {build_dir}."
            )
        return candidates[0]


def get_backend(name: str, nuitka_options: Optional[List[str]] = None) -> CompilerBackend:
    if name == "copy":
        return CopyBackend()
    if name == "nuitka":
        return NuitkaBackend(extra_args=nuitka_options)
    raise CompilerError(f"Unknown compiler backend '{name}'. Choose from: copy, nuitka")


class Compiler:
    """Project + rewritten sources -> whatever `company_core` ends up
    being in the output (a directory or a single merged file), per the
    configured backend. Thin dispatcher -- all the real behavior lives in
    the backend classes above.
    """

    def __init__(self, backend: Union[str, CompilerBackend] = DEFAULT_COMPILER_BACKEND):
        self._backend: CompilerBackend = (
            get_backend(backend) if isinstance(backend, str) else backend
        )

    def compile(self, project: Project, rewritten_sources: Dict[str, str], output_root: Path) -> Path:
        log = get_logger()
        result = self._backend.compile(project, rewritten_sources, output_root)
        log.debug("Compiler(%s): produced %s", self._backend.name, result)
        return result