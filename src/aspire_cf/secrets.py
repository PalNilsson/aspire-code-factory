"""The one secret loader.

Secrets are files. A secret called ``NAME`` is read from the file named by the
environment variable ``NAME_FILE``. There is no fallback: if ``NAME`` itself is
set in the environment the loader refuses, so a secret passed with ``-e`` fails
loudly instead of being used. See docs/containers.md.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

FILE_SUFFIX = "_FILE"
_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


class SecretError(RuntimeError):
    """A secret is missing, unreadable, empty or passed the wrong way."""


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> SecretStr:
    """Return the secret ``name`` from the file named by ``<name>_FILE``.

    Trailing line breaks are removed; nothing else is changed, so multi-line
    secrets (keys, certificates) survive intact. Error messages never contain
    the secret's content.
    """
    if not _NAME.fullmatch(name) or name.endswith(FILE_SUFFIX):
        raise ValueError(f"invalid secret name: {name!r}")
    env = os.environ if environ is None else environ
    file_var = name + FILE_SUFFIX

    if name in env:
        raise SecretError(
            f"{name} is set as an environment variable; secrets must be files. "
            f"Unset {name} and set {file_var} to the path of a file instead."
        )
    path_value = env.get(file_var, "")
    if not path_value:
        raise SecretError(f"{file_var} is not set")

    path = Path(path_value)
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "not UTF-8 text"
        raise SecretError(f"cannot read {file_var} ({path}): {reason}") from None

    value = content.rstrip("\r\n")
    if not value.strip():
        raise SecretError(f"{file_var} ({path}) is empty")
    return SecretStr(value)
