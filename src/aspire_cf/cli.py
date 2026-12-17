"""Command line: ``acf serve`` and ``acf version``."""

import argparse
import logging
import sys
from collections.abc import Sequence

from aspire_cf import buildinfo
from aspire_cf.settings import ConfigurationError, Settings

log = logging.getLogger("aspire_cf")


def _configure_logging(level: str) -> None:
    # Quiet stdout: our own short timeline plus warnings and errors from libraries.
    logging.basicConfig(
        stream=sys.stdout,
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _serve() -> int:
    # Imported here so that `acf version` stays fast.
    import uvicorn

    from aspire_cf.api import create_app
    from aspire_cf.tls import install_ca_bundle

    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        print(f"acf: configuration error: {exc}", file=sys.stderr)
        return 2

    _configure_logging(settings.log_level)
    info = buildinfo.current()
    log.info("aspire-cf %s (commit %s) starting", info.version, info.commit)
    install_ca_bundle(settings.extra_ca_dirs, settings.runtime_dir)
    log.info("serving on %s:%d", settings.host, settings.port)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        server_header=False,
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="acf", description="ASPIRE Code Factory")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the factory API")
    sub.add_parser("version", help="print version and commit")
    args = parser.parse_args(argv)

    if args.command == "version":
        info = buildinfo.current()
        print(f"aspire-cf {info.version} (commit {info.commit})")
        return 0
    return _serve()


if __name__ == "__main__":
    sys.exit(main())
