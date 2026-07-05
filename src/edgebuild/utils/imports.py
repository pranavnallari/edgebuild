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


def get_site_packages_dirs(venv: Optional[Path] = None) -> list[Path]:
    """Return site-packages directories to treat as "third-party"."""
    if venv is not None:
        venv = venv.resolve()
        candidates = []
        # POSIX venv layout
        for lib_dir in (venv / "lib").glob("python*"):
            candidates.append(lib_dir / "site-packages")
        # Windows venv layout
        candidates.append(venv / "Lib" / "site-packages")
        return [p for p in candidates if p.exists()]

    # Fall back to the interpreter currently running EdgeBuild.
    dirs = []
    try:
        dirs.extend(Path(p) for p in site.getsitepackages())
    except Exception:
        pass
    purelib = sysconfig.get_path("purelib")
    if purelib:
        dirs.append(Path(purelib))
    return [p for p in dirs if p.exists()]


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
