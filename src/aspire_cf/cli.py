"""Command line: ``acf serve``, ``validate``, ``schema``, ``store`` and ``version``."""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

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
    from aspire_cf.store import Store, StoreError
    from aspire_cf.tls import install_ca_bundle

    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        print(f"acf: configuration error: {exc}", file=sys.stderr)
        return 2
    try:  # fail before uvicorn starts, with a clear message (the app opens it again)
        Store.open(settings.data_dir).close()
    except StoreError as exc:
        print(f"acf: store error: {exc}", file=sys.stderr)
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


def _validate(directory: Path) -> int:
    from aspire_cf.config import FactoryConfigError, load_factory

    try:
        factory = load_factory(directory)
    except FactoryConfigError as exc:
        print(f"{directory}: invalid", file=sys.stderr)
        for problem in exc.problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    config = factory.config
    print(
        f"{directory}: factory {config.id!r} is valid "
        f"({len(config.blueprint.stages)} stages, packs: {', '.join(config.packs) or 'none'})"
    )
    return 0


def _store(command: str, task: str | None, after: int) -> int:
    import json

    from aspire_cf.settings import data_dir_from_env
    from aspire_cf.store import Store, StoreError

    data_dir = data_dir_from_env()
    try:
        with Store.open(data_dir) as store:
            if command == "rebuild":
                count = store.rebuild_projections()
                print(f"{data_dir}: projections rebuilt from {count} events")
                return 0
            while batch := store.events(task=task, after=after):
                for event in batch:
                    record = {
                        "seq": event.seq,
                        "id": event.id,
                        "type": event.type,
                        "task": event.task,
                        "actor": event.actor,
                        "at": event.at.isoformat(),
                        "payload": event.payload.model_dump(mode="json"),
                    }
                    print(json.dumps(record, sort_keys=True))
                after = batch[-1].seq
            return 0
    except StoreError as exc:
        print(f"acf: store error: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="acf", description="ASPIRE Code Factory")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the factory API")
    validate = sub.add_parser("validate", help="validate a factory directory")
    validate.add_argument("directory", type=Path)
    sub.add_parser("schema", help="print the JSON Schema for factory.yaml")
    store = sub.add_parser("store", help="inspect or maintain the task store (ACF_DATA_DIR)")
    store_sub = store.add_subparsers(dest="store_command", required=True)
    events = store_sub.add_parser("events", help="print events as JSON lines")
    events.add_argument("--task", help="only this task's events")
    events.add_argument("--after", type=int, default=0, help="only events after this seq")
    store_sub.add_parser("rebuild", help="rebuild the projections from the event log")
    sub.add_parser("version", help="print version and commit")
    args = parser.parse_args(argv)

    if args.command == "validate":
        return _validate(args.directory)
    if args.command == "schema":
        from aspire_cf.config import json_schema

        sys.stdout.write(json_schema())
        return 0

    if args.command == "store":
        return _store(args.store_command, getattr(args, "task", None), getattr(args, "after", 0))

    if args.command == "version":
        info = buildinfo.current()
        print(f"aspire-cf {info.version} (commit {info.commit})")
        return 0
    return _serve()


if __name__ == "__main__":
    sys.exit(main())
