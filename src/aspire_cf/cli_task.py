"""``acf task`` commands (the parser is in :mod:`aspire_cf.cli`).

Tasks run in the CLI process until they leave ``active``. The only backend
so far is the fake one, so ``--backend fake`` is required.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from aspire_cf.config import Factory, FactoryConfigError, load_factory
from aspire_cf.intake import IntakeError, config_changed, replay, submit
from aspire_cf.orchestrator import (
    AgentBackend,
    FakeBackend,
    Orchestrator,
    OrchestratorError,
    cancel,
    check_script,
    parse_script,
    recover,
    timeline,
)
from aspire_cf.settings import data_dir_from_env
from aspire_cf.store import Store, StoreError, TaskView


class _UsageError(ValueError):
    pass


def _factory(directory: Path) -> Factory:
    try:
        return load_factory(directory)
    except FactoryConfigError as exc:
        raise _UsageError(f"{directory}: invalid factory\n  " + "\n  ".join(exc.problems)) from None


def _backend(args: argparse.Namespace, factory: Factory) -> AgentBackend:
    try:
        script = parse_script(args.fake)
    except ValueError as exc:
        raise _UsageError(f"--fake: {exc}") from None
    problems = check_script(script, factory)
    if problems:
        raise _UsageError("--fake: " + "; ".join(problems))
    if args.fake_cost < 0:
        raise _UsageError("--fake-cost must not be negative")
    return FakeBackend(script, cost_usd=args.fake_cost)


def _summary(task: TaskView) -> str:
    return (
        f"{task.id}  {task.state}  stage {task.stage or '-'}  "
        f"cost ${task.cost_usd:.4f}  factory {task.factory}"
    )


def _print_task(store: Store, task: TaskView, *, ids: bool) -> None:
    print(_summary(task))
    for line in timeline(store.events(task=task.id, limit=100_000), ids=ids):
        print(f"  {line}")


def _request_text(args: argparse.Namespace) -> str:
    if args.text is not None:
        return str(args.text)
    path: Path = args.file
    try:
        return sys.stdin.read() if str(path) == "-" else path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _UsageError(f"--file: {exc}") from None


def _submit(store: Store, args: argparse.Namespace) -> int:
    factory = _factory(args.factory)
    orchestrator = None
    if not args.no_run:
        orchestrator = Orchestrator(store, factory, _backend(args, factory))
    task = submit(store, factory, _request_text(args), source=args.source, labels=args.label)
    view = orchestrator.drive(task) if orchestrator else store.task(task)
    assert view is not None
    _print_task(store, view, ids=False)
    return 0


def _run(store: Store, args: argparse.Namespace) -> int:
    factory = _factory(args.factory)
    orchestrator = Orchestrator(store, factory, _backend(args, factory))
    if args.recover:
        for run in recover(store, args.task):
            print(f"{run}: marked failed")
    _print_task(store, orchestrator.drive(args.task), ids=False)
    return 0


def _replay(store: Store, args: argparse.Namespace) -> int:
    factory = _factory(args.factory)
    orchestrator = Orchestrator(store, factory, _backend(args, factory))
    original = store.task(args.task)
    if original is None:
        raise _UsageError(f"task {args.task} does not exist")
    if original.state == "active":
        raise _UsageError(f"task {args.task} is still active")
    view = orchestrator.drive(replay(store, factory, args.task))
    _print_task(store, view, ids=False)
    same = timeline(store.events(task=args.task, limit=100_000)) == timeline(
        store.events(task=view.id, limit=100_000)
    )
    if config_changed(store, factory, args.task):
        print("note: the factory files changed since the original task was submitted")
    print(f"replay {'matches' if same else 'differs from'} {args.task}")
    return 0 if same else 1


def _show(store: Store, args: argparse.Namespace) -> int:
    task = store.task(args.task)
    if task is None:
        raise _UsageError(f"task {args.task} does not exist")
    _print_task(store, task, ids=True)
    return 0


def _list(store: Store, args: argparse.Namespace) -> int:
    for task in store.tasks(state=args.state):
        print(_summary(task))
    return 0


def _cancel(store: Store, args: argparse.Namespace) -> int:
    cancel(store, args.task, "cli")
    print(f"{args.task}: cancelled")
    return 0


_COMMANDS: dict[str, Callable[[Store, argparse.Namespace], int]] = {
    "submit": _submit,
    "run": _run,
    "replay": _replay,
    "show": _show,
    "list": _list,
    "cancel": _cancel,
}


def main(args: argparse.Namespace) -> int:
    try:
        with Store.open(data_dir_from_env()) as store:
            return _COMMANDS[args.task_command](store, args)
    except _UsageError as exc:
        print(f"acf: {exc}", file=sys.stderr)
        return 2
    except (IntakeError, OrchestratorError, StoreError) as exc:
        print(f"acf: {exc}", file=sys.stderr)
        return 1
