"""Command line: ``acf serve``, ``validate``, ``schema``, ``store``, ``task``, ``sandbox``
and ``version``.
"""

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


def _add_backend(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--backend",
        required=True,
        choices=["fake", "sandbox-fake"],
        help="fake: in-process; sandbox-fake: the fake agent in a sandbox (acf sandbox fake)",
    )
    parser.add_argument(
        "--runner",
        choices=["docker", "process"],
        default="docker",
        help="sandbox runner (process: no isolation, for trying things out)",
    )
    parser.add_argument("--image", help="sandbox image (docker runner), e.g. the factory image")
    parser.add_argument(
        "--fake",
        action="append",
        default=[],
        metavar="STAGE=STEP[,STEP...]",
        help="fake backend: outcomes per attempt, or FAIL, TIMEOUT, INVALID",
    )
    parser.add_argument(
        "--fake-cost", type=float, default=0.0, metavar="USD", help="fake cost per run"
    )


def _add_task_parser(task: argparse.ArgumentParser) -> None:
    task_sub = task.add_subparsers(dest="task_command", required=True)

    p = task_sub.add_parser("submit", help="submit a task and run it")
    p.add_argument("factory", type=Path, help="factory directory")
    text = p.add_mutually_exclusive_group(required=True)
    text.add_argument("--text", help="the request")
    text.add_argument("--file", type=Path, help="file holding the request ('-': stdin)")
    p.add_argument("--label", action="append", default=[], help="a label (repeatable)")
    p.add_argument("--source", default="cli", help="trigger kind the router sees")
    p.add_argument("--no-run", action="store_true", help="only record the task")
    _add_backend(p)

    p = task_sub.add_parser("run", help="run an active task until it stops")
    p.add_argument("task")
    p.add_argument("factory", type=Path, help="factory directory")
    p.add_argument("--recover", action="store_true", help="first mark runs left running as failed")
    _add_backend(p)

    p = task_sub.add_parser("replay", help="run a new task from a task's snapshot and compare")
    p.add_argument("task")
    p.add_argument("factory", type=Path, help="factory directory")
    _add_backend(p)

    p = task_sub.add_parser("show", help="a task's state and timeline")
    p.add_argument("task")

    p = task_sub.add_parser("list", help="tasks, oldest first")
    p.add_argument("--state", choices=["active", "needs_human", "done", "cancelled"])

    p = task_sub.add_parser("cancel", help="cancel a task that is not finished")
    p.add_argument("task")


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
    _add_task_parser(sub.add_parser("task", help="submit and run tasks (ACF_DATA_DIR)"))
    sandbox = sub.add_parser("sandbox", help="commands that run inside a sandbox")
    sandbox_sub = sandbox.add_subparsers(dest="sandbox_command", required=True)
    sandbox_sub.add_parser("fake", help="the fake agent: read /inputs, write /outputs")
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

    if args.command == "task":
        from aspire_cf import cli_task

        return cli_task.main(args)

    if args.command == "sandbox":
        from aspire_cf.sandbox import fake_agent

        return fake_agent()

    if args.command == "version":
        info = buildinfo.current()
        print(f"aspire-cf {info.version} (commit {info.commit})")
        return 0
    return _serve()


if __name__ == "__main__":
    sys.exit(main())
