"""One CA bundle for every outbound TLS connection.

At start-up the service concatenates the system CAs with any extra CA
directories (for example the CERN CAs under ``/cvmfs``, or a mounted copy on a
Mac) and points ``SSL_CERT_FILE`` and ``REQUESTS_CA_BUNDLE`` at the result.
Directory locations come from configuration, never from code.
"""

import logging
import os
import ssl
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger(__name__)

CERT_SUFFIXES = (".pem", ".crt")
CERT_MARKER = "-----BEGIN CERTIFICATE-----"
BUNDLE_NAME = "ca-bundle.pem"


def system_cafile() -> Path | None:
    """Return OpenSSL's default CA file, if it exists."""
    paths = ssl.get_default_verify_paths()
    for candidate in (paths.cafile, paths.openssl_cafile):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _certificates_in(directory: Path) -> list[str]:
    found: list[str] = []
    for path in sorted(directory.iterdir()):
        if path.suffix not in CERT_SUFFIXES or not path.is_file():
            continue
        text = path.read_text(encoding="ascii", errors="replace")
        if CERT_MARKER in text:
            found.append(text.strip() + "\n")
    return found


def build_ca_bundle(system: Path | None, extra_dirs: Sequence[Path], dest_dir: Path) -> Path:
    """Write the combined bundle into ``dest_dir`` and return its path.

    Missing extra directories are skipped with a warning (``/cvmfs`` is not
    mounted everywhere); duplicate certificates are written once.
    """
    parts: list[str] = []
    if system is not None:
        parts.append(system.read_text(encoding="ascii", errors="replace").strip() + "\n")
    added = 0
    for directory in extra_dirs:
        if not directory.is_dir():
            log.warning("extra CA directory %s not found; skipped", directory)
            continue
        for cert in _certificates_in(directory):
            if cert not in parts:
                parts.append(cert)
                added += 1
    if not parts:
        raise RuntimeError("no CA certificates found; refusing to build an empty bundle")

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / BUNDLE_NAME
    tmp = dest.with_suffix(".tmp")
    tmp.write_text("".join(parts), encoding="ascii")
    tmp.chmod(0o644)
    tmp.replace(dest)
    log.info("CA bundle ready: system CAs plus %d extra certificates", added)
    return dest


def install_ca_bundle(extra_dirs: Sequence[Path], dest_dir: Path) -> Path:
    """Build the bundle and make it the default for this process and its children."""
    bundle = build_ca_bundle(system_cafile(), extra_dirs, dest_dir)
    os.environ["SSL_CERT_FILE"] = str(bundle)
    os.environ["REQUESTS_CA_BUNDLE"] = str(bundle)
    return bundle
