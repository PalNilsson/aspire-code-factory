"""The ``factory.yaml`` schema (``schemaVersion: acf/v0``).

Field names are camelCase in YAML and snake_case in Python. Unknown fields
are errors, so typos fail validation instead of being ignored. Cross-field
rules (references, transitions, reachability, reviewer independence) are
checked here; checks that need the factory directory (worker and prompt
files, installed packs) are in :mod:`aspire_cf.config.loader`.
See docs/configuration.md.
"""

from collections import deque
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self
from urllib.parse import urlparse

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from pydantic.alias_generators import to_camel

SCHEMA_VERSION = "acf/v0"
ROUTER = "route"
#: Where a task can go instead of a stage. ``needs_human`` is also where any
#: stage escalates, and where exceeded limits and budgets send a task.
SYSTEM_STATES = ("done", "needs_human")

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*$", max_length=63)]
Outcome = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=63)]
FactoryId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]*$", max_length=63)]
Text = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
#: A task label: a lower-case token. Intake normalises trigger labels to this form.
Label = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._:/-]{0,62}$")]


def _url(*schemes: str) -> AfterValidator:
    def check(value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in schemes or not (parsed.netloc or parsed.scheme == "file"):
            raise ValueError(f"must be a {' or '.join(schemes)} URL")
        return value

    return AfterValidator(check)


def _relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("must be a relative path inside the factory directory")
    return value


RepoUrl = Annotated[str, _url("https", "file")]
EndpointUrl = Annotated[str, _url("http", "https")]
RelativePath = Annotated[str, AfterValidator(_relative_path)]


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
    )


class Repository(_Model):
    id: Name
    url: RepoUrl
    access: Literal["read", "branch-push"] = "read"


class ModelProfile(_Model):
    provider: Literal["anthropic", "openai-compatible"]
    model: Text
    family: Name = Field(description="Model family, for reviewer independence")
    data_policy: Literal["internal", "external"] = Field(
        description="What the redaction filter removes (docs/data-protection.md)"
    )
    endpoint: EndpointUrl | None = None
    fallback: Name | None = Field(default=None, description="Profile used when this one fails")

    @model_validator(mode="after")
    def _endpoint_needed(self) -> Self:
        if self.provider == "openai-compatible" and self.endpoint is None:
            raise ValueError("openai-compatible profiles need an endpoint")
        return self


class Models(_Model):
    profiles: dict[Name, ModelProfile] = Field(min_length=1)

    @model_validator(mode="after")
    def _fallbacks(self) -> Self:
        for name, profile in self.profiles.items():
            seen = {name}
            current = profile
            while current.fallback is not None:
                target = current.fallback
                if target not in self.profiles:
                    raise ValueError(f"profile {name!r}: fallback {target!r} is not defined")
                if target in seen:
                    raise ValueError(f"profile {name!r}: fallback cycle through {target!r}")
                fallback = self.profiles[target]
                if fallback.data_policy != profile.data_policy:
                    raise ValueError(
                        f"profile {name!r}: fallback {target!r} has dataPolicy "
                        f"{fallback.data_policy!r}, not {profile.data_policy!r}"
                    )
                seen.add(target)
                current = fallback
        return self

    def families(self, profile: str) -> set[str]:
        """Families a profile may use, following its fallbacks."""
        found: set[str] = set()
        current: str | None = profile
        while current is not None and current not in found:
            found.add(current)
            current = self.profiles[current].fallback
        return {self.profiles[p].family for p in found}


class Budget(_Model):
    max_cost_usd: float = Field(ge=0)
    max_wall_minutes: int = Field(ge=1)


class Limits(_Model):
    max_runs_per_stage: int = Field(
        default=3, ge=1, description="Default for how often one stage may run in a task"
    )


class Defaults(_Model):
    budget: Budget
    limits: Limits = Limits()


class RouterMatch(_Model):
    source: Name | None = None
    labels: list[Label] = Field(default_factory=list[str], description="All must be present")

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if self.source is None and not self.labels:
            raise ValueError("a rule must match on source, labels or both")
        return self


class RouterRule(_Model):
    match: RouterMatch
    to: Name


class Router(_Model):
    rules: list[RouterRule] = Field(default_factory=list[RouterRule])
    default: Name = Field(description="Stage for tasks no rule matches")


class Independence(_Model):
    different_family_from: list[Name] = Field(min_length=1)


Deliverable = Literal["report", "pull-request"]


class Stage(_Model):
    worker: Name = Field(description="workers/<worker>.md")
    model: Name = Field(description="A profile in models.profiles")
    prompt: RelativePath
    outcomes: dict[Outcome, Text] = Field(min_length=1, description="Outcome → when to use it")
    transitions: dict[Outcome, Name]
    gate: Literal["human-approval"] | None = None
    independence: Independence | None = None
    deliverable: list[Deliverable] | None = Field(default=None, min_length=1)
    max_runs: int | None = Field(default=None, ge=1, description="Overrides the default limit")

    @model_validator(mode="after")
    def _transitions_match_outcomes(self) -> Self:
        missing = sorted(set(self.outcomes) - set(self.transitions))
        extra = sorted(set(self.transitions) - set(self.outcomes))
        if missing:
            raise ValueError(f"outcomes without a transition: {', '.join(missing)}")
        if extra:
            raise ValueError(f"transitions for undeclared outcomes: {', '.join(extra)}")
        if self.deliverable and len(set(self.deliverable)) != len(self.deliverable):
            raise ValueError("deliverable lists an item twice")
        return self


class Blueprint(_Model):
    start: Name
    stages: dict[Name, Stage] = Field(min_length=1)

    @model_validator(mode="after")
    def _names_and_targets(self) -> Self:
        reserved = {ROUTER, *SYSTEM_STATES}
        clash = sorted(reserved & set(self.stages))
        if clash:
            raise ValueError(f"reserved names used as stages: {', '.join(clash)}")
        if self.start != ROUTER and self.start not in self.stages:
            raise ValueError(f"start {self.start!r} is neither {ROUTER!r} nor a stage")
        targets = set(self.stages) | set(SYSTEM_STATES)
        for name, stage in self.stages.items():
            for outcome, target in stage.transitions.items():
                if target not in targets:
                    raise ValueError(f"stage {name!r}: {outcome} → unknown target {target!r}")
        return self


class FactoryConfig(_Model):
    """A factory: one product's repositories, models, router and blueprint."""

    schema_version: Literal["acf/v0"]
    id: FactoryId
    description: Text | None = None
    packs: list[Name] = Field(default_factory=list[str])
    repositories: list[Repository] = Field(min_length=1)
    models: Models
    defaults: Defaults
    router: Router | None = None
    blueprint: Blueprint

    @model_validator(mode="after")
    def _cross_references(self) -> Self:
        stages = self.blueprint.stages
        problems: list[str] = []

        if len(set(self.packs)) != len(self.packs):
            problems.append("packs: a pack is listed twice")
        ids = [r.id for r in self.repositories]
        if len(set(ids)) != len(ids):
            problems.append("repositories: ids must be unique")

        if self.blueprint.start == ROUTER and self.router is None:
            problems.append("blueprint starts at 'route' but there is no router section")
        if self.router is not None:
            if self.blueprint.start != ROUTER:
                problems.append("router is defined but blueprint.start is not 'route'")
            for target in [self.router.default, *(r.to for r in self.router.rules)]:
                if target not in stages:
                    problems.append(f"router: target {target!r} is not a stage")

        for name, stage in stages.items():
            if stage.model not in self.models.profiles:
                problems.append(f"stage {name!r}: model profile {stage.model!r} is not defined")
                continue
            if stage.independence is not None:
                problems += self._independence(name, stage, stage.independence)
            wants_pr = bool(stage.deliverable) and "pull-request" in (stage.deliverable or [])
            if wants_pr and not any(r.access == "branch-push" for r in self.repositories):
                problems.append(
                    f"stage {name!r}: pull-request needs a repository with branch-push access"
                )

        if not problems:
            problems += self._reachability()
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _independence(self, name: str, stage: Stage, rule: Independence) -> list[str]:
        problems: list[str] = []
        mine = self.models.families(stage.model)
        for other in rule.different_family_from:
            other_stage = self.blueprint.stages.get(other)
            if other_stage is None:
                problems.append(f"stage {name!r}: independence refers to unknown stage {other!r}")
                continue
            if other_stage.model not in self.models.profiles:
                continue
            shared = mine & self.models.families(other_stage.model)
            if shared:
                problems.append(
                    f"stage {name!r} must use a different model family from {other!r}, "
                    f"but both may use {', '.join(sorted(shared))} (fallbacks included)"
                )
        return problems

    def _reachability(self) -> list[str]:
        stages = self.blueprint.stages
        if self.blueprint.start == ROUTER and self.router is not None:
            first = {self.router.default, *(r.to for r in self.router.rules)}
        else:
            first = {self.blueprint.start}
        seen: set[str] = set()
        queue = deque(first)
        while queue:
            node = queue.popleft()
            if node in seen:
                continue
            seen.add(node)
            if node in stages:
                queue.extend(stages[node].transitions.values())
        problems: list[str] = []
        unreachable = sorted(set(stages) - seen)
        if unreachable:
            problems.append(f"stages not reachable from the start: {', '.join(unreachable)}")
        if "done" not in seen:
            problems.append("no path from the start reaches 'done'")
        return problems
