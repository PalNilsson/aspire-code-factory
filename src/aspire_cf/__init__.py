"""ASPIRE Code Factory core.

The core is product-agnostic: it must never import pack code. Packs register
through Python entry points (see docs/extensibility.md).
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("aspire-cf")
except PackageNotFoundError:  # pragma: no cover - only when run from an uninstalled tree
    __version__ = "0+unknown"

__all__ = ["__version__"]
