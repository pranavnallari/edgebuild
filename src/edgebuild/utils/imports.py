"""Import classification.

This is the module discovery fix from the design review: instead of
guessing whether an import is "internal" via heuristics (name doesn't look
like a known package, etc.), we resolve every top-level import name against
two concrete roots:

  1. the project root (contains main.py and internal packages/modules)
  2. the target virtualenv's site-packages (third-party libraries)

plus the interpreter's own stdlib module list. Anything that resolves to
none of these is "unknown" and is a hard build error, never a silent guess.
"""

from __future__ import annotations

import site
import sys
import sysconfig
from pathlib import Path
from typing import Iterable, Literal, Optional

Classification = Literal["internal", "third_party", "stdlib", "unknown"]


def get_stdlib_module_names() -> frozenset[str]:
    """Return the set of standard library top-level module names."""
    names = getattr(sys, "stdlib_module_names", None)
    if names:
        # Python 3.10+. Filter private/internal-only names (leading underscore
        # modules like _thread are real but rarely imported directly; keep
        # them anyway since they ARE stdlib and misclassifying them as
        # "unknown" would be a false-positive build failure).
        return frozenset(names)

    # Python 3.9 fallback: derive from sys.builtin_module_names plus a
    # conservative hand-maintained list of common stdlib top-level packages.
    fallback_extra = {
        "abc", "argparse", "array", "ast", "asyncio", "base64", "bisect",
        "collections", "configparser", "contextlib", "copy", "csv",
        "dataclasses", "datetime", "decimal", "enum", "functools", "glob",
        "hashlib", "heapq", "hmac", "html", "http", "importlib", "inspect",
        "io", "ipaddress", "itertools", "json", "logging", "math",
        "multiprocessing", "operator", "os", "pathlib", "pickle",
        "platform", "pprint", "queue", "random", "re", "sched", "secrets",
        "shutil", "signal", "site", "socket", "sqlite3", "ssl",
        "statistics", "string", "struct", "subprocess", "sys",
        "sysconfig", "tempfile", "textwrap", "threading", "time",
        "traceback", "types", "typing", "unittest", "urllib", "uuid",
        "warnings", "weakref", "xml", "zipfile", "zlib",
    }
    return frozenset(set(sys.builtin_module_names) | fallback_extra)


def _parse_pyvenv_cfg(venv: Path) -> dict[str, str]:
    """Best-effort parse of <venv>/pyvenv.cfg into a key -> value dict."""
    cfg_path = venv / "pyvenv.cfg"
    if not cfg_path.exists():
        return {}
    values: dict[str, str] = {}
    for line in cfg_path.read_text(errors="replace").splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def _system_site_dirs_for_base(base_python_bin_dir: Path) -> list[Path]:
    """Given a base interpreter's bin/ dir (from pyvenv.cfg's `home`),
    return that interpreter's own site-packages / dist-packages dirs.

    Debian/Ubuntu ship apt-installed packages (this is where things like
    system OpenCV or vendor-provided TensorRT wheels commonly end up) under
    `dist-packages`, not `site-packages` -- both naming conventions are
    checked, versioned and version-less alike.
    """
    base_prefix = base_python_bin_dir.parent
    dirs = []
    for lib_root in (base_prefix / "lib", base_prefix / "lib64"):
        if not lib_root.is_dir():
            continue
        for py_dir in lib_root.glob("python*"):
            dirs.append(py_dir / "site-packages")
            dirs.append(py_dir / "dist-packages")
        # Debian's version-less alias, e.g. /usr/lib/python3/dist-packages
        dirs.append(lib_root / "python3" / "dist-packages")
    return [p for p in dirs if p.exists()]


def _follow_pth_files(directory: Path) -> list[Path]:
    """Resolve extra search roots recorded in .pth files inside `directory`.

    Some installers (older-style editable installs, vendor packages that
    ship native libraries outside site-packages, nvidia-pyindex-style
    packages, etc.) don't drop the actual package under `directory` at
    all -- they drop a .pth file whose lines are extra paths to add to
    sys.path. Lines starting with `import` are executable and skipped
    (evaluating arbitrary code here would be unsafe); blank lines and
    `#`-comments are also skipped.
    """
    extra: list[Path] = []
    try:
        pth_files = list(directory.glob("*.pth"))
    except OSError:
        return extra
    for pth in pth_files:
        try:
            lines = pth.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("import"):
                continue
            candidate = Path(line)
            if not candidate.is_absolute():
                candidate = (directory / candidate).resolve()
            if candidate.is_dir():
                extra.append(candidate)
    return extra


def get_site_packages_dirs(venv: Optional[Path] = None) -> list[Path]:
    """Return site-packages directories to treat as "third-party".

    Beyond the venv's own site-packages, this also accounts for:
      * `include-system-site-packages = true` venvs (pyvenv.cfg), which
        expose a base/system interpreter's packages without physically
        containing them
      * Debian/Ubuntu's `dist-packages` convention, used by apt-installed
        Python packages (common for vendor libraries like system OpenCV
        or board-vendor TensorRT wheels) alongside or instead of
        `site-packages`
      * extra roots recorded in `.pth` files, which some installers use
        instead of placing the real package directory in site-packages
    """
    if venv is not None:
        venv = venv.resolve()
        candidates = []
        # POSIX venv layout
        for lib_dir in (venv / "lib").glob("python*"):
            candidates.append(lib_dir / "site-packages")
            candidates.append(lib_dir / "dist-packages")
        # Windows venv layout
        candidates.append(venv / "Lib" / "site-packages")
        dirs = [p for p in candidates if p.exists()]

        cfg = _parse_pyvenv_cfg(venv)
        if cfg.get("include-system-site-packages", "").lower() == "true":
            home = cfg.get("home") or cfg.get("base-executable")
            if home:
                dirs.extend(_system_site_dirs_for_base(Path(home)))

        for d in list(dirs):
            dirs.extend(_follow_pth_files(d))
        # De-duplicate while preserving order.
        seen: set[Path] = set()
        unique_dirs = []
        for d in dirs:
            if d not in seen:
                seen.add(d)
                unique_dirs.append(d)
        return unique_dirs

    # Fall back to the interpreter currently running EdgeBuild.
    dirs = []
    try:
        dirs.extend(Path(p) for p in site.getsitepackages())
    except Exception:
        pass
    purelib = sysconfig.get_path("purelib")
    if purelib:
        dirs.append(Path(purelib))
    dirs = [p for p in dirs if p.exists()]
    for d in list(dirs):
        dirs.extend(_follow_pth_files(d))
    seen = set()
    unique_dirs = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            unique_dirs.append(d)
    return unique_dirs


def _exists_as_module_or_package(top_name: str, root: Path) -> bool:
    """Does `top_name` resolve to a real module or package under `root`?

    This must recognize PEP 420 implicit namespace packages -- a directory
    with no `__init__.py` but containing `.py` files is still a perfectly
    importable package at runtime (`import foo` succeeds, `foo.bar` works
    as a submodule). Requiring `__init__.py` here would misclassify such a
    directory's own name as "unknown" even though the analyzer's file walk
    already discovers and tracks the `.py` files inside it as internal
    modules -- an inconsistency where a module ends up in `Project.modules`
    yet importing its own containing package name blocks the build.

    A bare directory with no `.py` files anywhere inside it (e.g. an
    asset-only `models/` folder containing just `.onnx` files) is
    deliberately NOT treated as internal here: there is no actual Python
    package there to import, so `import models` should still resolve as
    "unknown" rather than falsely "internal".
    """
    if (root / f"{top_name}.py").exists():
        return True

    candidate = root / top_name
    if not candidate.is_dir():
        return False
    if (candidate / "__init__.py").exists():
        return True
    # No __init__.py: only counts as internal if it actually contains at
    # least one Python file somewhere in its tree.
    return next(candidate.rglob("*.py"), None) is not None


def classify_import(
    top_level_name: str,
    project_root: Path,
    site_packages_dirs: Iterable[Path],
    stdlib_names: frozenset[str],
) -> Classification:
    """Classify a single top-level import name.

    `top_level_name` should already be just the first dotted component,
    e.g. "detector" from "detector.helpers", since that's the unit that
    actually gets resolved on sys.path.
    """
    if top_level_name in stdlib_names:
        return "stdlib"

    if _exists_as_module_or_package(top_level_name, project_root):
        return "internal"

    for sp in site_packages_dirs:
        if _exists_as_module_or_package(top_level_name, sp):
            return "third_party"
        # dist-info / egg-link presence also counts (namespace packages,
        # compiled extension modules with only a .so + dist-info, etc.)
        if list(sp.glob(f"{top_level_name}-*.dist-info")):
            return "third_party"
        if (sp / f"{top_level_name}.so").exists():
            return "third_party"
        for so in sp.glob(f"{top_level_name}*.so"):
            return "third_party"

    return "unknown"