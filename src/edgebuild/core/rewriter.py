"""Import Rewriter.

Rewrites every internal absolute import (`import detector`,
`from detector import Detector`, `importlib.import_module("detector")`) so
it points at `company_core.<same dotted path>` instead.

Design fix baked in here (see design review): this is applied to EVERY
internal module, not just main.py. Once modules move into company_core/,
their own absolute imports of other internal modules would break exactly
the same way main.py's would -- only relative imports (`from . import x`)
are naturally unaffected, since package hierarchy is preserved under
company_core/.

Uses `ast`, never regex, per the spec. `ast.unparse` (3.9+) is used to
regenerate source; this does not preserve comments or exact original
formatting -- callers should be aware compiled/copied modules will be
re-formatted, not byte-identical (acceptable for Phase 1, since Phase 1
output is discarded once real compilation lands in Phase 2 anyway).
"""

from __future__ import annotations

import ast
from typing import Dict

from edgebuild.core.constants import COMPANY_CORE_DIR
from edgebuild.core.project import Project


def _is_type_checking_test(node: ast.expr) -> bool:
    if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING":
        return True
    return False


class _RewriteTransformer(ast.NodeTransformer):
    def __init__(self, internal_top_names: set[str]):
        self._internal = internal_top_names

    def visit_If(self, node: ast.If) -> ast.AST:
        if _is_type_checking_test(node.test):
            # Leave the TYPE_CHECKING branch's imports untouched -- they
            # never execute at runtime, so an unrewritten internal
            # reference there is harmless. Still process the else branch.
            node.orelse = [self.visit(stmt) for stmt in node.orelse]
            return node
        return self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> ast.AST:
        # `import X` (no `as`) binds the name X in the local namespace, and
        # code goes on to reference X.something. Rewriting the module path
        # to `company_core.X` without preserving that binding would silently
        # break every reference to X in the module (NameError at runtime) --
        # `import company_core.X` on its own binds the name `company_core`,
        # not `X`. So a bare, non-dotted `import X` must become
        # `import company_core.X as X` to keep the original binding intact.
        #
        # `import X.Y` (dotted, no `as`) binds only the top-level name `X`,
        # with `X.Y` reached via attribute access -- rewriting that safely
        # would require preserving the whole `X` -> `X.Y` chain, which a
        # single `as` clause can't express. This pattern is rejected at the
        # analyzer stage (RewriteHazard) rather than silently mishandled
        # here; by the time the rewriter runs, project.is_buildable() has
        # already guaranteed no such import remains.
        #
        # `import X as y` / `import X.Y as z`: the binding name is
        # unaffected by rewriting the path, so these are always safe.
        for alias in node.names:
            top = alias.name.split(".")[0]
            if top not in self._internal:
                continue
            original_name = alias.name
            alias.name = f"{COMPANY_CORE_DIR}.{original_name}"
            if alias.asname is None:
                alias.asname = original_name.split(".")[0]
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST:
        if node.level and node.level > 0:
            return node  # relative import, untouched
        if node.module:
            top = node.module.split(".")[0]
            if top in self._internal:
                node.module = f"{COMPANY_CORE_DIR}.{node.module}"
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        is_dynamic = (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
            or (isinstance(node.func, ast.Name) and node.func.id in ("__import__", "import_module"))
        )
        if is_dynamic and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                top = first.value.split(".")[0]
                if top in self._internal:
                    first.value = f"{COMPANY_CORE_DIR}.{first.value}"
        self.generic_visit(node)
        return node


class ImportRewriter:
    def __init__(self, project: Project):
        self._project = project
        self._internal_top_names = {
            dotted.split(".")[0]
            for dotted, info in project.modules.items()
            if not info.is_entry_point
        } | {pkg.split(".")[0] for pkg in project.packages}
    def rewrite_all(self) -> Dict[str, str]:
        """Return dotted_name -> rewritten source text for every internal
        module, including main.py.
        """
        rewritten: Dict[str, str] = {}
        for dotted, info in self._project.modules.items():
            source = info.absolute_path.read_text(encoding="utf-8")
            rewritten[dotted] = self.rewrite_source(source)
        return rewritten

    def rewrite_source(self, source: str) -> str:
        tree = ast.parse(source)
        transformer = _RewriteTransformer(self._internal_top_names)
        new_tree = transformer.visit(tree)
        ast.fix_missing_locations(new_tree)
        return ast.unparse(new_tree)
