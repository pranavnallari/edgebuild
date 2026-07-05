# Design Decisions

This documents the reasoning behind the non-obvious choices in the Phase 1
implementation, including one real bug found and fixed during initial
build-and-run testing.

## 1. Module classification is resolution-based, not heuristic

Every top-level import name is classified by checking, in order: does it
resolve under the project root (→ `internal`)? Under the target venv's
`site-packages` (→ `third_party`)? Is it in `sys.stdlib_module_names` (→
`stdlib`)? If none of those, it's `unknown` — a hard build error, never a
guess.

`internal` is checked before `third_party` so a project's own module can
never be silently shadowed by a similarly-named third-party package (see
`test_internal_takes_priority_over_third_party`).

`--venv` lets the classifier check the *actual deployment environment*
rather than whatever environment happens to be running EdgeBuild, which
matters because a name might be a stdlib-adjacent third-party package in
one Python version/environment and not another.

## 2. Rewrite hazards are caught at analyze time, not silently mishandled

Three import forms can't be rewritten safely by a simple "replace the
module path" transform, and each is either handled correctly or explicitly
rejected rather than silently producing broken output:

- **`import X.Y` with no `as` clause, where `X` is internal.** Python
  binds only the top-level name `X` for this form (code goes on to write
  `X.Y.whatever`). Rewriting the path to `company_core.X.Y` while keeping
  the binding name `X` would require an attribute chain that a single
  `as` clause can't express. The analyzer flags this as an
  `UnresolvedImport` with a suggested fix (`import X.Y as Y` or
  `from X import Y`), rather than the rewriter quietly breaking it.
- **`importlib.import_module(...)` / `__import__(...)` with a non-literal
  argument.** If the target is computed at runtime, EdgeBuild can't verify
  or rewrite it — flagged as unresolved.
- **Imports inside `if TYPE_CHECKING:` blocks.** These never execute, so
  they're intentionally *not* rewritten and *not* flagged — forcing them
  through the resolver would be friction with no runtime benefit.

## 3. Bug found during testing: bare `import X` breaks its own binding

The first working version of the rewriter turned `import utils` into
`import company_core.utils`. This is wrong: `import a.b` binds the name
`a` in the local namespace (with `.b` reached via attribute access) — it
does **not** bind `a.b`. So `import company_core.utils` binds the name
`company_core`, not `utils`, and every subsequent `utils.log(...)` call in
that module raised `NameError` at runtime.

This was caught by actually running the built output
(`examples/smart-camera` → build → `python main.py`) rather than just
inspecting the rewritten source — a case where structural correctness
(valid Python, plausible-looking diff) was not the same as behavioral
correctness.

Fix: a bare `import X` (no existing `as`) is rewritten to
`import company_core.X as X`, which relocates the module while preserving
the original binding name exactly. If an `as` clause already exists
(`import X as x`), only the path is rewritten — the binding name is
unaffected by the relocation, so no `as`-injection is needed.

This is now locked in by
`test_bare_import_preserves_original_binding_name` in
`tests/test_rewriter.py`, plus the end-to-end test that runs both the dev
and deployed versions of the example project and asserts identical
stdout.

## 4. `company_core/` mirrors the source tree exactly — no flattening

Internal modules are written into `company_core/` at the same relative
path they had in the source project (`sensors/imu.py` →
`company_core/sensors/imu.py`), rather than being flattened into a single
directory. Two reasons:

- **Namespace collisions become structurally impossible.** Two files
  can't already occupy the same relative path in the source project, so
  they can't collide under `company_core/` either.
- **Relative imports between internal modules need no rewriting at all.**
  `from .calibration import X` inside `sensors/imu.py` still resolves
  correctly once the whole `sensors/` package is relocated intact — only
  *absolute* internal imports (which cross into a differently-located
  package from the importer's perspective) need rewriting to the
  `company_core.` prefix.

## 5. The rewriter runs on every internal module, not just `main.py`

The original spec sketch described only `main.py` being rewritten. In
practice, any internal module can import any other internal module (e.g.
`sensors/imu.py` does `import utils`), and after relocation into
`company_core/`, those imports need the same `company_core.` prefixing
`main.py`'s do — the same binding-preservation logic applies uniformly.
`ImportRewriter.rewrite_all()` therefore processes every module in
`Project.modules`, including `main.py`.

## 6a. Every non-`main.py` Python file is compiled, regardless of directory

The original implementation treated any file under a recognized asset
directory (`models/`, `config/`, `assets/`, etc.) as an asset, full stop --
even `.py` files, which were copied verbatim instead of being discovered,
rewritten, and compiled. That meant proprietary logic placed in a
`config/` or `models/` folder (e.g. a calibration helper shipped next to a
model file) shipped as plain, unprotected source, defeating the point of
the tool for exactly the files a user might reasonably put there.

Fixed: directory name no longer affects whether a `.py` file is treated as
Python. Every directory is walked the same way; a file's *extension*
decides whether it's a module (`.py`) or an asset (recognized asset
extension), never its parent folder's name. Asset-directory names
(`ASSET_DIR_NAMES`) now only affect how *non-Python* files are bucketed
into `models/` / `config/` / `assets/` in the output -- they no longer
gate module discovery at all. One consequence worth knowing: a `.py` file
under one of these directories is now moved into `company_core/` (compiled)
rather than left at its original relative path -- if any such file was
meant to be run standalone (e.g. invoked directly via `python
models/some_script.py`, not imported), moving it will break that usage.

## 6b. Import classification recognizes PEP 420 implicit namespace packages

`classify_import` originally required `__init__.py` to exist before
treating a directory as an internal package (`root / name / "__init__.py"`).
But the analyzer's file walk has never required `__init__.py` to discover
modules inside a directory -- `helpers/calibration.py` with no
`helpers/__init__.py` was already tracked as module `helpers.calibration`.
That left an inconsistency: the module was in `Project.modules`, yet
`import helpers` or `import helpers.calibration` resolved to `"unknown"`
and hard-failed the build, because the *directory's own name* wasn't
recognized as internal without an `__init__.py`.

Fixed: a directory with no `__init__.py` still classifies as `internal` as
long as it contains at least one `.py` file somewhere in its tree (real
PEP 420 namespace-package semantics). A directory with zero `.py` files
anywhere inside it (a pure-asset folder like `models/` containing only
`.onnx` files) is deliberately still `unknown` -- there's no actual Python
package there to import. `Project.packages` is now populated by walking
every module's ancestor directories rather than only directories with an
`__init__.py`, so namespace packages show up consistently everywhere
`packages` is consulted (CLI `inspect` output, the rewriter's internal-name
set), not just in the classifier.

## 6c. Other issues found in passing

- **`IGNORED_DIR_NAMES` never actually matched `*.egg-info`.** The check
  was plain `in` set membership, which only matches exact strings --
  `"*.egg-info"` as a literal never matches a real directory named e.g.
  `mypkg.egg-info`. Fixed with an `fnmatch`-based check for any entry
  containing a wildcard, exact-string comparison otherwise.
- **Dead code in package registration.** The old
  `dotted.rsplit(".__init__", 1)[0] if dotted.endswith("__init__") else dotted`
  branch could never take its `if` side, since `_dotted_name` already
  strips `__init__` before returning. Removed as part of the 6b rewrite.

## 7. Phase 1 compiler was intentionally "just copy"

Per the phased plan, Phase 1 proved the pipeline end-to-end with
`company_core/` containing plain (rewritten) `.py` files, on the premise
that Phase 2 would replace `Compiler.compile()`'s body with a real
Nuitka/Cython backend without any other stage changing, since every stage
only depends on the `Project` model and the
`rewritten_sources: Dict[str, str]` mapping, not on how compilation
happens to be implemented. Phase 2 (below) confirms that premise held.

## 8. Phase 2: pluggable compiler backends, Nuitka as the real one

`Compiler` now delegates the "write one module's rewritten source to a
file" step to a `CompilerBackend` (`core/compiler.py`), rather than doing
it inline. Everything else in `Compiler.compile()` -- mirroring the source
tree, deciding which directories need a synthesized `__init__.py`,
iterating `project.modules` -- is unchanged and backend-agnostic. This
confirms the Phase 1 premise: no other pipeline stage (loader, analyzer,
rewriter, bundler, builder's sequencing) needed to change.

Two backends:

- **`CopyBackend`** ("copy") is exactly Phase 1's original behavior,
  extracted verbatim into the new seam. It has no external dependencies,
  which is why it's the default at the library level (`Compiler()` /
  `Builder().build(...)` with no `backend=` given) -- this is what the
  test suite targets, so tests never need a C toolchain installed. It's
  also a legitimate real feature going forward: a fast local debug build
  for anyone iterating on their project structure who doesn't want to pay
  Nuitka's compile time on every run.
- **`NuitkaBackend`** ("nuitka") compiles each module with
  `python -m nuitka --module`, one module per subprocess invocation, each
  in its own freshly created scratch directory. The per-module isolation
  matters because Nuitka names its output after the *input filename's*
  stem -- two same-named modules in different packages (`sensors/imu.py`
  and `legacy/imu.py`) would silently clobber each other's output file if
  compiled into a shared directory. Only `--module` mode is used, never
  `--standalone`: this compiles exactly the one file handed to it and
  leaves its `import` statements (including the `company_core.`-prefixed
  ones the rewriter already produced) as ordinary runtime imports resolved
  by the normal import system at load time, rather than trying to inline
  or bundle other internal modules. That's what keeps the rewriter's
  output valid, unmodified input to this backend.

  The compiled output's platform/ABI suffix (e.g.
  `.cpython-312-x86_64-linux-gnu.so` on Linux, `.pyd` on Windows) is never
  hardcoded; whatever file Nuitka actually produces is moved as-is, since
  the tag depends on the interpreter build, ABI, and architecture running
  the build -- hardcoding it would silently produce wrong output on any
  environment other than the one it was written against.

**The CLI's default differs from the library's default, on purpose.**
`edgebuild build` defaults to `--backend nuitka`, since producing
protected output is the entire reason the tool exists in production use.
But bare `Compiler()` / `Builder().build(...)` (no `backend=` argument)
default to `"copy"`, since that's what lets the existing test suite and
any other programmatic caller run without a C toolchain or Nuitka
installed as a hard prerequisite. `edgebuild build --backend copy` is the
explicit escape hatch for a human who wants the same fast, dependency-free
build the tests get.

**`main.py` is never compiled, by either backend.** It stays a plain,
rewritten entry point at the output root. This was already true in
Phase 1 (`Compiler.compile()` explicitly skips `dotted == "main"`, and
`Builder.build()` writes it directly) and Phase 2 preserves it unchanged:
`main.py` is meant to be a thin orchestration shim, with the actual
proprietary logic living in `company_core/` where it gets protected.

**A subtlety the `__init__.py`-synthesis logic had to account for.** In
Phase 1, if directory `sensors/` needed a package-completion
`__init__.py` and the source project's own `sensors/__init__.py` had real
content, the ancestor-completion loop might write an *empty* placeholder
`__init__.py` first (while processing a sibling module like
`sensors/imu.py`), then the module-processing loop would later overwrite
that same file with the real rewritten content when it reached
`sensors.__init__` in `project.modules` -- correct by accident, since both
writes target the identical filename (`__init__.py`) under the copy
backend. That accident breaks under a compiled backend: the *real*
`sensors/__init__.py` compiles to `__init__.<ext>.so`, a **different**
filename than the empty placeholder (`__init__.py`), so both files would
end up sitting side by side instead of one cleanly replacing the other.

Fixed by computing `real_init_dirs` up front -- the set of directories
where `project.modules` already has a real `is_package_init=True` entry --
and having the ancestor-completion loop skip synthesizing a placeholder
for any directory in that set, regardless of processing order or which
backend is active, rather than inferring "has this directory already got
an `__init__.py`" from a same-named file existing on disk.

**Known limitations, worth validating against your own project/toolchain
before depending on this in production:**

- Nuitka module compilation of a lone `__init__.py` (i.e. asking Nuitka to
  compile a file literally named `__init__.py` in isolation, outside its
  package directory) is expected to work the same as compiling any other
  single-file module under `--module` mode, per Nuitka's documented
  behavior -- but it has not been run against a real Nuitka installation
  in this environment. Test one real package with a non-trivial
  `__init__.py` before shipping.
- Nuitka's first run on a fresh machine may need to download supporting
  components (e.g. a bundled MinGW on Windows); `--assume-yes-for-downloads`
  is passed so this doesn't hang waiting for interactive confirmation in a
  CI/build pipeline, but the download itself still needs network access
  at build time in that case.
- Compiling one module per subprocess call is simple and correctly
  isolates same-named modules from each other, but means one Nuitka
  process spawn per module -- for a project with hundreds of internal
  modules, that's hundreds of subprocess + C-compiler invocations. Nothing
  in the current design prevents batching multiple modules through one
  Nuitka invocation later (Nuitka can compile a whole package directory in
  one call) if build time on large projects becomes a real bottleneck;
  it just isn't needed for Phase 2 to be correct.