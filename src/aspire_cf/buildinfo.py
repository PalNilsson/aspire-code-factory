"""Version and commit of the running code.

The build script records the commit in the image as ``ACF_BUILD_COMMIT``; a
source checkout reports ``unknown``.
"""

import os
from dataclasses import dataclass

from aspire_cf import __version__


@dataclass(frozen=True)
class BuildInfo:
    version: str
    commit: str


def current() -> BuildInfo:
    return BuildInfo(version=__version__, commit=os.environ.get("ACF_BUILD_COMMIT") or "unknown")
