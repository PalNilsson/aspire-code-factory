"""Load and validate a factory directory.

::

    <factory>/
      factory.yaml           packs, repositories, models, defaults, router, blueprint
      workers/<name>.md      front matter (backend, secrets, egress) + role prompt
      stages/<name>.md       stage prompts (any path the stage's `prompt` names)

All problems are collected and reported together.
"""

import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from aspire_cf.config.schema import FactoryConfig
from aspire_cf.config.yamlio import YamlError, read_yaml, split_front_matter

FACTORY_FILE = "factory.yaml"
PACK_ENTRY_POINT_GROUP = "aspire_cf.packs"

SecretName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]*$")]
Host = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9.*-]+(:\d+)?$")]


class FactoryConfigError(ValueError):
    """A factory directory is invalid. ``problems`` lists every problem found."""

    def __init__(self, root: Path, problems: list[str]) -> None:
        self.root = root
        self.problems = problems
        super().__init__(f"{root}: {len(problems)} problem(s):\n  " + "\n  ".join(problems))


class WorkerSpec(BaseModel):
    """Front matter of ``workers/<name>.md``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: Literal["coding-agent", "direct-model"]
    secrets: list[SecretName] = []  # names; the runner supplies them as files
    egress: list[Host] = []  # hosts the sandbox may reach


@dataclass(frozen=True)
class Worker:
    name: str
    spec: WorkerSpec
    role_prompt: str


@dataclass(frozen=True)
class Factory:
    root: Path
    config: FactoryConfig
    workers: Mapping[str, Worker] = field(default_factory=dict[str, Worker])
    prompts: Mapping[str, str] = field(default_factory=dict[str, str])  # stage → prompt text
    #: SHA-256 over the files the factory uses (factory.yaml, workers, prompts),
    #: recorded in each task's snapshot so a replay can tell if the configuration changed.
    fingerprint: str = ""


def installed_packs() -> set[str]:
    """Names of packs registered through the ``aspire_cf.packs`` entry point group."""
    return {ep.name for ep in entry_points(group=PACK_ENTRY_POINT_GROUP)}


def _format(exc: ValidationError) -> list[str]:
    problems: list[str] = []
    for error in exc.errors():
        where = ".".join(str(part) for part in error["loc"]) or "factory.yaml"
        message = error["msg"].removeprefix("Value error, ")
        problems.append(f"{where}: {message}")
    return problems


def fingerprint(files: Mapping[str, str]) -> str:
    """A digest over relative paths and contents, independent of order."""
    listing = "".join(
        f"{hashlib.sha256(text.encode()).hexdigest()}  {name}\n"
        for name, text in sorted(files.items())
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def _read_text(root: Path, relative: str) -> str:
    """Read a file that must stay inside the factory directory."""
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("points outside the factory directory")
    if not path.is_file():
        raise ValueError("file not found")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("file is empty")
    return text


def load_factory(root: Path, available_packs: Collection[str] | None = None) -> Factory:
    """Load ``root``, or raise :class:`FactoryConfigError` listing every problem."""
    try:
        raw = read_yaml(root / FACTORY_FILE)
        files = {FACTORY_FILE: (root / FACTORY_FILE).read_text(encoding="utf-8")}
    except FileNotFoundError:
        raise FactoryConfigError(root, [f"{FACTORY_FILE} not found"]) from None
    except YamlError as exc:
        raise FactoryConfigError(root, [f"{FACTORY_FILE}: {exc}"]) from None

    try:
        config = FactoryConfig.model_validate(raw)
    except ValidationError as exc:
        raise FactoryConfigError(root, _format(exc)) from None

    problems: list[str] = []
    packs = installed_packs() if available_packs is None else set(available_packs)
    problems += [f"packs: {p!r} is not installed" for p in config.packs if p not in packs]

    workers: dict[str, Worker] = {}
    for name in sorted({s.worker for s in config.blueprint.stages.values()}):
        where = f"workers/{name}.md"
        try:
            text = _read_text(root, where)
            files[where] = text
            front, body = split_front_matter(text)
            workers[name] = Worker(name, WorkerSpec.model_validate(front), body.strip())
        except (ValueError, YamlError) as exc:
            detail = "; ".join(_format(exc)) if isinstance(exc, ValidationError) else str(exc)
            problems.append(f"{where}: {detail}")

    prompts: dict[str, str] = {}
    for name, stage in config.blueprint.stages.items():
        try:
            prompts[name] = files[stage.prompt] = _read_text(root, stage.prompt)
        except ValueError as exc:
            problems.append(f"blueprint.stages.{name}.prompt ({stage.prompt}): {exc}")

    if problems:
        raise FactoryConfigError(root, problems)
    return Factory(
        root=root, config=config, workers=workers, prompts=prompts, fingerprint=fingerprint(files)
    )
