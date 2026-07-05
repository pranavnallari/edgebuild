"""Shared constants for the EdgeBuild pipeline."""

from __future__ import annotations

# Name of the protected package that internal modules are compiled into.
COMPANY_CORE_DIR = "company_core"

# Default output directory name (relative to cwd) when --output isn't given.
DEFAULT_OUTPUT_DIR = "output"

# Default entry-point filename, used when the caller doesn't specify one
# via --entry-point. The entry point (whatever it's named) must still live
# at the project root (see docs/DECISIONS.md: "the entry point must be
# top-level").
DEFAULT_ENTRY_POINT_NAME = "main.py"

# Directory names recognized when bucketing *non-Python* asset files into
# models/ vs config/ vs generic assets/ in the build output (see
# `analyzer._classify_assets`). This no longer exempts .py files from
# module discovery -- every .py file is treated as an internal module and
# goes through the rewrite/compile pipeline regardless of which directory
# it lives in, including these. A vendored calibration script sitting next
# to a model file, for example, is compiled into company_core/ like any
# other internal module; only its non-Python siblings are bundled verbatim.
ASSET_DIR_NAMES = {
    "models",
    "model",
    "config",
    "configs",
    "assets",
    "static",
    "certs",
    "certificates",
    "firmware",
    "data",
}

# File extensions that are always treated as assets, never as Python
# modules, regardless of which directory they're found in.
ASSET_FILE_EXTENSIONS = {
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env",
    ".onnx", ".pt", ".pth", ".tflite", ".pb", ".h5", ".engine",
    ".pem", ".crt", ".key", ".cer",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico",
    ".mp3", ".wav", ".ogg",
    ".html", ".css", ".js", ".map",
    ".txt", ".md", ".csv",
    ".bin", ".dat",
}

# Compiler backends. "copy" is the Phase 1 passthrough: rewritten .py
# source is written verbatim into company_core/, with zero compilation
# and zero protection. It has no external dependencies (no C toolchain,
# no Nuitka install), so it's what `Compiler()`/`Builder()` default to at
# the library level -- this is what the test suite targets, and it
# doubles as a fast "does the pipeline wire up correctly" debug build for
# real use. "nuitka" is the Phase 2 real backend: every module is
# compiled to a native CPython extension (.so / .pyd) via Nuitka's
# `--module` mode. The CLI defaults `edgebuild build` to "nuitka", since
# protecting source is the entire point of the tool in production use.
COMPILER_BACKENDS = {"copy", "nuitka"}
DEFAULT_COMPILER_BACKEND = "copy"

# Directories that are never scanned at all (neither as modules nor assets).
IGNORED_DIR_NAMES = {
    "__pycache__", ".git", ".hg", ".svn", ".venv", "venv", "env",
    ".mypy_cache", ".pytest_cache", ".idea", ".vscode", "node_modules",
    "dist", "build", "*.egg-info",
}

# Files that are never scanned.
IGNORED_FILE_NAMES = {
    ".DS_Store", "requirements.txt", "requirements-dev.txt",
    "Pipfile", "Pipfile.lock", "poetry.lock", "pyproject.toml",
    "setup.py", "setup.cfg", "MANIFEST.in",
}