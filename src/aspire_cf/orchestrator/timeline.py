"""A task's events as short lines, for people and for comparing replays.

Without ``ids`` the lines leave out what differs between a task and its
replay (event times, run ids, the replay link, the content of logs), so two
tasks that took the same path through the same configuration have equal
timelines.
"""

from collections.abc import Iterable

from aspire_cf.store import (
    ArtifactCreated,
    CostRecorded,
    DeliverableCreated,
    Event,
    GateDecided,
    GateOpened,
    LimitExceeded,
    RedactionApplied,
    RunFinished,
    RunStarted,
    StageEntered,
    TaskCreated,
    TaskRouted,
    TaskStateChanged,
)


def _short(digest: str | None) -> str:
    return "-" if digest is None else digest[:12]


def _number(value: float) -> str:
    return f"{value:g}"


def timeline(events: Iterable[Event], *, ids: bool = False) -> list[str]:
    stages: dict[str, str] = {}  # run → stage
    lines: list[str] = []
    for event in events:
        p = event.payload
        prefix = f"{event.at:%Y-%m-%d %H:%M:%S}  " if ids else ""
        run_id = ""
        match p:
            case TaskCreated():
                text = f"created   source {p.source}  labels {','.join(p.labels) or '-'}"
                text += f"  snapshot {_short(p.snapshot)}"
                if ids and p.replay_of:
                    text += f"  replay of {p.replay_of}"
            case TaskRouted():
                text = f"routed    → {p.to} ({'default' if p.rule is None else f'rule {p.rule}'})"
            case StageEntered():
                text = f"stage     {p.stage}"
            case RunStarted():
                stages[p.run] = p.stage
                run_id = p.run
                text = f"run       {p.stage} started  worker {p.worker}  model {p.model}"
            case RunFinished():
                run_id = p.run
                text = f"run       {stages.get(p.run, '?')} {p.status}"
                if p.outcome:
                    text += f"  outcome {p.outcome}"
            case ArtifactCreated():
                run_id = p.run or ""
                # Logs carry times and durations, so a replay cannot reproduce them.
                shown = _short(p.digest) if ids or p.kind != "log" else "(log)"
                text = f"artifact  {p.kind} {p.name}  {shown}"
            case CostRecorded():
                run_id = p.run
                text = f"cost      ${p.usd:.4f}  model {p.model}"
                text += f"  tokens {p.input_tokens}/{p.output_tokens}"
            case LimitExceeded():
                text = f"limit     {p.limit} in {p.stage or '-'}"
                text += f"  maximum {_number(p.maximum)}  observed {_number(p.observed)}"
            case TaskStateChanged():
                text = f"state     {p.state} ({p.reason})"
            case DeliverableCreated():
                text = f"deliver   {p.kind}  {_short(p.artifact) if p.artifact else p.url}"
            case RedactionApplied():
                run_id = p.run or ""
                counts = ", ".join(f"{name} {n}" for name, n in sorted(p.counts.items()))
                text = f"redact    {p.target} ({p.policy})  {counts or 'nothing found'}"
                if p.withheld:
                    text += f"  withheld {p.withheld}"
            case GateOpened():
                text = f"gate      {p.stage} {p.kind} opened"
            case GateDecided():
                text = f"gate      decided {p.decision} for {p.human}"
            case _:  # pragma: no cover - every payload type is listed (tested)
                text = event.type
        if ids and run_id:
            text += f"  [{run_id}]"
        lines.append(prefix + text)
    return lines
