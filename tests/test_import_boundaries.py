"""Core never imports pack code (docs/extensibility.md, D17).

Stronger than a ban list: every import in ``src/aspire_cf`` must come from the
standard library, from ``aspire_cf`` itself, or from a runtime dependency
declared in pyproject.toml. Pack code is none of these, and neither is a
dependency that was forgotten in pyproject.toml or only arrives transitively.
"""

import ast
import re
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src" / "aspire_cf"


def _normalise(dist: str) -> str:
    return re.sub(r"[-_.]+", "-", dist).lower()


def _declared_runtime_distributions() -> set[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return {
        _normalise(re.split(r"[\s\[=<>!~;]", dep, maxsplit=1)[0]) for dep in project["dependencies"]
    }


def _allowed_top_level_modules() -> set[str]:
    declared = _declared_runtime_distributions()
    provided = {
        module
        for module, dists in packages_distributions().items()
        if any(_normalise(d) in declared for d in dists)
    }
    return set(sys.stdlib_module_names) | {"aspire_cf", "__future__"} | provided


def _imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name.split(".")[0]) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module.split(".")[0]))
    return found


def test_core_imports_only_stdlib_itself_and_declared_dependencies() -> None:
    allowed = _allowed_top_level_modules()
    violations = [
        f"{path.relative_to(ROOT)}:{line}: {module}"
        for path in sorted(CORE.rglob("*.py"))
        for line, module in _imports(path)
        if module not in allowed
    ]
    assert not violations, "core imports outside its boundary:\n" + "\n".join(violations)


def test_every_declared_dependency_is_installed() -> None:
    provided = {_normalise(d) for dists in packages_distributions().values() for d in dists}
    assert _declared_runtime_distributions() <= provided


def test_checker_catches_a_pack_import(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("import os\nfrom aspire_cf_panda.bamboo import Client\n", encoding="utf-8")
    assert [m for _, m in _imports(bad) if m not in _allowed_top_level_modules()] == [
        "aspire_cf_panda"
    ]
