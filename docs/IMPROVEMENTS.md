# EdgeBuild — Proposed Improvements

A backlog of feature ideas, roughly ordered by priority / effort tradeoff.

## 1. Incremental builds using the existing content hash

`ModuleInfo.content_hash` (SHA-256) is already computed for every module
but never used for anything. Since the `nuitka` backend compiles the
entire `company_core/` tree as one atomic unit, a project with hundreds
of modules pays the full compile cost on every build, even if only one
file changed.

**Proposal:** write a build manifest (e.g. `.edgebuild-cache/hashes.json`)
recording each module's hash after a successful build. On the next build,
skip recompilation if every hash is unchanged from the last build with the
same backend/entry-point/venv. Biggest win-to-effort ratio of anything
here, since the hashing infrastructure already exists.

## 2. Config file support

Every option (`--venv`, `--backend`, `--entry-point`, `--nuitka-option`,
`--output`) is a CLI flag today, retyped on every invocation.

**Proposal:** support a `[tool.edgebuild]` table in `pyproject.toml` (or a
standalone `edgebuild.toml`) for defaults, with any CLI flag given
explicitly overriding the config value. Reduces friction for repeated
local builds and CI pipelines.

## 3. Escape hatch for standalone scripts

Already flagged as a known limitation: a `.py` file meant to be run
directly (`python models/calibrate.py`), not imported, gets silently
relocated into `company_core/` like any other internal module and breaks.

**Proposal:** add `--exclude` glob patterns (or a `.edgebuildignore`
file) so specific files can opt out of module discovery entirely and get
bundled as a plain, uncompiled asset instead.

## 4. Multiple entry points

Currently exactly one entry point is supported. Many real projects have
more than one top-level script (e.g. a web server and a worker/CLI) that
both need to import the same protected `company_core`.

**Proposal:** let `--entry-point` be repeatable / accept a list. Every
listed entry point gets the same treatment: never compiled, excluded from
the internal-rewrite namespace, written to the output root under its
original filename.

## 5. Large-asset handling (hardlink mode)

Every asset is `shutil.copy`'d verbatim on every build. For large files
(e.g. multi-GB model weights), that's slow and doubles disk usage per
build even when the content hasn't changed.

**Proposal:** add `--link-assets`, using hardlinks where source and
output share a filesystem, falling back to a normal copy otherwise. No
change to output shape, just faster/lighter builds. This is the "large
external asset" thread that's been open for a while.

## 6. Build manifest

**Proposal:** write a `manifest.json` alongside build output recording:
backend used, entry point, module count and hashes, Python/Nuitka
version, and build timestamp. Useful for diffing builds and for
verifying exactly what shipped in a given deployment.

## 7. `edgebuild build --verify`

The test suite already does a full build-then-execute check for the
internal example project, asserting dev-mode and deployed output produce
identical stdout.

**Proposal:** expose an equivalent as a real build-time flag —
spin up a subprocess, import `company_core` (or run the entry point with
a no-op flag), fail loudly if it doesn't import cleanly. Catches a broken
build at build time instead of at deploy time.