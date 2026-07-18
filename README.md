# EdgeBuild

Compiles proprietary Python business logic into a protected,
deployment-ready package while preserving the original `python main.py`
execution model. Development stays 100% plain Python; deployment becomes a
single build step.

The full pipeline is Loader → Analyzer → Import Rewriter → Compiler →
Asset Bundler → Output Generator. As of **Phase 2**, the Compiler stage is
pluggable:

- **`nuitka`** (CLI default) — every internal module is compiled into a
  native CPython extension (`.so` on Linux/macOS, `.pyd` on Windows) via
  `python -m nuitka --module`. This is real protection: `company_core/`
  ends up containing compiled binaries, not readable source.
- **`copy`** — the original Phase 1 behavior. Rewritten `.py` source is
  written verbatim into `company_core/`, with zero compilation and zero
  protection. No C toolchain required, so this is what the library-level
  API (`Builder().build(...)` with no `backend=` argument) and the test
  suite default to, and it doubles as a fast local debug build
  (`edgebuild build ... --backend copy`).

Every stage before the Compiler is backend-agnostic and unaffected by this
choice — see `docs/DECISIONS.md` §8.

## Install

```bash
pip install -e .

# Also needed for the default --backend nuitka:
pip install -e ".[compile]"
# ...and a working C compiler must be on PATH separately (gcc/clang on
# Linux/macOS, MSVC on Windows) -- pip can't install that part for you.
```

## Usage

```bash
# See how EdgeBuild understands your project without building anything.
# Reports every internal module, its dependencies, discovered assets, and
# any import it can't safely handle.
edgebuild inspect path/to/project/

# Build. Defaults to ./output; pass --venv if your deployment environment
# is not the one currently running edgebuild (needed so third-party
# imports classify correctly). Defaults to --backend nuitka -- real
# compilation, requires Nuitka + a C compiler (see Install above).
edgebuild build path/to/project/ --output build/ --venv /path/to/deploy/venv

# Fast local debug build: no compilation, no C toolchain needed, plain
# readable .py in company_core/. Not for production/shipping to anyone
# you don't trust with the source.
edgebuild build path/to/project/ --output build/ --backend copy

# Pass extra raw options straight through to Nuitka (repeatable).
edgebuild build path/to/project/ --backend nuitka --nuitka-option=--lto=yes

# Remove a previous build.
edgebuild clean --output build/

# Verbose logging (debug-level, shows every file written). --verbose must
# come before the subcommand.
edgebuild --verbose build path/to/project/
```

Input can be a folder or a `.zip` archive. The source project is never
modified.

## Use as a library

Everything the CLI does is also available as a plain Python API — the
`edgebuild` console script (`cli.py`) is just a thin wrapper over it:

```python
from edgebuild import build, inspect_project, Builder

# One-shot build. Defaults to --backend copy (no C toolchain / Nuitka
# needed) -- this differs from the CLI, which defaults to nuitka.
result = build("path/to/project", output="build/")
print(result.output_root, result.module_count, result.backend)

# See what EdgeBuild finds without building anything (same as `edgebuild inspect`)
project = inspect_project("path/to/project")
print(project.modules, project.unresolved_imports)

# Reuse one Builder (e.g. same --venv) across multiple calls
builder = Builder(venv="/path/to/deploy/venv")
result = builder.build("path/to/project", output="build/", backend="nuitka")
```

`build()` / `inspect_project()` accept the same options as the CLI
(`output`, `backend`, `venv`, `entry_point`, `nuitka_options`). `build()`
raises `edgebuild.BuildError` if the project has unresolved imports or the
chosen backend fails; checking `project.unresolved_imports` up front lets
you avoid that instead of catching the error.

## What a build produces

With `--backend copy` (or the library default):

```
output/
├── main.py              # rewritten entry point
├── company_core/        # your proprietary modules, package hierarchy preserved
│   ├── __init__.py
│   ├── detector.py
│   └── sensors/
│       ├── __init__.py
│       └── imu.py
├── models/               # copied verbatim
├── config/               # copied verbatim
└── assets/               # copied verbatim
```

With `--backend nuitka` (the CLI default), every module under
`company_core/` is a compiled native extension instead of a `.py` file --
same tree shape, different suffix (the exact suffix, e.g.
`.cpython-312-x86_64-linux-gnu.so`, depends on your interpreter/platform):

```
output/
├── main.py                                        # still plain, rewritten .py -- never compiled
├── company_core/
│   ├── __init__.cpython-312-x86_64-linux-gnu.so
│   ├── detector.cpython-312-x86_64-linux-gnu.so
│   └── sensors/
│       ├── __init__.cpython-312-x86_64-linux-gnu.so
│       └── imu.cpython-312-x86_64-linux-gnu.so
├── models/
├── config/
└── assets/
```

`main.py` is never compiled by either backend -- it's meant to stay a thin,
plain entry point, with the protected logic living in `company_core/`.

Deployment still runs with `python main.py` from inside `output/`.
Third-party libraries are never bundled — the deployment environment is
expected to already have a configured virtualenv.

Every `.py` file in the project is treated as an internal module and
compiled into `company_core/`, no matter which directory it's in —
including `models/`, `config/`, and `assets/`. Only non-Python files in
those directories are bundled verbatim. If you have a standalone script in
one of those folders that's meant to be run directly (not imported), be
aware it'll be relocated into `company_core/` like any other module.

## Try it

An example project lives in `examples/smart-camera/`. It deliberately
exercises every rewriting edge case EdgeBuild handles:

- a plain `import utils` (binding-preservation case)
- `from detector import Detector` (standard internal import)
- a package (`sensors/`) with an internal absolute import (`import utils`)
  *and* a relative import within the package (`from .calibration import X`)
- a dynamic-but-static-literal import (`importlib.import_module("utils")`)
- an `if TYPE_CHECKING:` block referencing an internal module (left alone)

```bash
edgebuild inspect examples/smart-camera
edgebuild build examples/smart-camera --output /tmp/out --backend copy
cd /tmp/out && python main.py
```

(`--backend copy` above just avoids requiring Nuitka + a C compiler for a
quick first look; drop it once those are installed to get a real
compiled build.)

## Project layout

```
src/edgebuild/
├── __init__.py          # public library API: Builder, build(), inspect_project()
├── cli.py               # build / inspect / clean commands (thin wrapper over __init__.py)
└── core/
    ├── constants.py
    ├── project.py       # the immutable Project model
    ├── loader.py         # folder/zip -> workspace
    ├── analyzer.py        # workspace -> Project
    ├── rewriter.py         # AST-based import rewriting
    ├── compiler.py          # Project + rewritten sources -> company_core/
    │                        # (pluggable backends: CopyBackend, NuitkaBackend)
    ├── bundler.py            # copies assets/configs/models verbatim
    └── builder.py             # orchestrates the full pipeline
```

See `docs/DECISIONS.md` for the reasoning behind the trickier design
choices (module classification, rewrite hazards, namespace collisions).