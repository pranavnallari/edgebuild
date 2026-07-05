"""EdgeBuild CLI.

    edgebuild build project/ [--output build/] [--venv path/to/venv]
        [--backend nuitka|copy] [--nuitka-option=...] [--entry-point NAME]
        [--verbose]
    edgebuild inspect project/ [--venv path/to/venv] [--entry-point NAME] [--verbose]
    edgebuild clean [--output build/]
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from edgebuild.core.analyzer import AnalyzerError
from edgebuild.core.builder import BuildError, Builder
from edgebuild.core.constants import COMPILER_BACKENDS, DEFAULT_OUTPUT_DIR
from edgebuild.core.loader import LoaderError
from edgebuild.utils.logging import setup_logger

CLI_DEFAULT_BACKEND = "nuitka"


def _build_command(args: argparse.Namespace) -> int:
    logger = setup_logger(args.verbose)
    venv = Path(args.venv) if args.venv else None
    builder = Builder(venv=venv)
    try:
        result = builder.build(
            Path(args.project),
            Path(args.output) if args.output else None,
            backend=args.backend,
            nuitka_options=args.nuitka_option,
            entry_point=args.entry_point,
        )
    except (LoaderError, AnalyzerError, BuildError) as e:
        logger.error(str(e))
        return 1

    logger.info(
        "Wrote %d modules and %d assets to %s (backend: %s)",
        result.module_count, result.asset_count, result.output_root, result.backend,
    )
    return 0


def _inspect_command(args: argparse.Namespace) -> int:
    logger = setup_logger(args.verbose)
    venv = Path(args.venv) if args.venv else None
    builder = Builder(venv=venv)
    try:
        project = builder.analyze_only(Path(args.project), entry_point=args.entry_point)
    except (LoaderError, AnalyzerError) as e:
        logger.error(str(e))
        return 1

    print(f"Project root: {project.root}")
    print(f"Main file:    {project.main_file}")
    print(f"\nInternal modules ({len(project.modules)}):")
    for dotted, info in sorted(project.modules.items()):
        deps = sorted(project.dependency_graph.get(dotted, set()))
        deps_str = f"  -> {', '.join(deps)}" if deps else ""
        print(f"  {dotted:<30} {info.relative_path}{deps_str}")

    print(f"\nPackages ({len(project.packages)}): {', '.join(sorted(project.packages)) or '(none)'}")
    print(f"\nModels  ({len(project.models)}): {', '.join(str(p) for p in project.models) or '(none)'}")
    print(f"Configs ({len(project.configs)}): {', '.join(str(p) for p in project.configs) or '(none)'}")
    print(f"Assets  ({len(project.assets)}): {', '.join(str(p) for p in project.assets) or '(none)'}")

    if project.unresolved_imports:
        print(f"\n⚠ Unresolved imports ({len(project.unresolved_imports)}) -- build will fail:")
        for u in project.unresolved_imports:
            print(f"  {u.module} (line {u.line}): {u.detail}")
        return 1

    print("\n✓ No unresolved imports. Project is buildable.")
    return 0


def _clean_command(args: argparse.Namespace) -> int:
    logger = setup_logger(args.verbose)
    output = Path(args.output) if args.output else Path.cwd() / DEFAULT_OUTPUT_DIR
    if output.exists():
        shutil.rmtree(output)
        logger.info("Removed %s", output)
    else:
        logger.info("Nothing to clean at %s", output)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="edgebuild", description=__doc__)
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_build = subparsers.add_parser("build", help="Build a deployment-ready project")
    p_build.add_argument("project", help="Path to project folder or .zip archive")
    p_build.add_argument("--output", help=f"Output directory (default: ./{DEFAULT_OUTPUT_DIR})")
    p_build.add_argument("--venv", help="Path to the target deployment virtualenv")
    p_build.add_argument(
        "--entry-point",
        help=(
            "Entry point filename, relative to the project root "
            "(default: main.py). Must be a top-level file, not nested "
            "in a subdirectory. Never compiled by either backend; it's "
            "written to the output root under its original filename."
        ),
    )
    p_build.add_argument(
        "--backend",
        choices=sorted(COMPILER_BACKENDS),
        default=CLI_DEFAULT_BACKEND,
        help=(
            "Compiler backend. 'nuitka' (default) compiles every module "
            "into a native extension -- requires Nuitka and a C compiler "
            "to be installed. 'copy' writes plain, uncompiled, unprotected "
            ".py source -- no external dependencies, useful for a fast "
            "local debug build."
        ),
    )
    p_build.add_argument(
        "--nuitka-option",
        action="append",
        help=(
            "Extra raw CLI option to pass through to Nuitka, e.g. "
            "--nuitka-option=--lto=yes. Repeatable. Ignored unless "
            "--backend nuitka."
        ),
    )
    p_build.set_defaults(func=_build_command)

    p_inspect = subparsers.add_parser("inspect", help="Analyze a project without building it")
    p_inspect.add_argument("project", help="Path to project folder or .zip archive")
    p_inspect.add_argument("--venv", help="Path to the target deployment virtualenv")
    p_inspect.add_argument(
        "--entry-point",
        help="Entry point filename, relative to the project root (default: main.py)",
    )
    p_inspect.set_defaults(func=_inspect_command)

    p_clean = subparsers.add_parser("clean", help="Remove a previous build output directory")
    p_clean.add_argument("--output", help=f"Output directory (default: ./{DEFAULT_OUTPUT_DIR})")
    p_clean.set_defaults(func=_clean_command)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "verbose"):
        args.verbose = False
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())