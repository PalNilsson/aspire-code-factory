# Interfaces

[← README](../README.md)

## Runner

Creates one isolated sandbox per stage run: `start`, `status`,
`stream_logs`, `collect`, `cancel`, `cleanup`. Implementations: local
containers first, Kubernetes Jobs later.

Every sandbox has the same layout:

| Path | Contents |
|---|---|
| `/workspace` | Repository at the snapshot SHA or task branch |
| `/inputs/` | Task context, assembled prompts, attachments |
| `/outputs/result.json` | Required: outcome, summary, artifact list, metrics |
| `/outputs/artifacts/` | Files to keep |

The orchestrator rejects outcomes the stage did not declare.

`result.json` (`aspire_cf.orchestrator.result`):

```json
{
  "outcome": "ready",
  "summary": "One paragraph for the report.",
  "artifacts": [{"path": "report.md", "kind": "report", "mediaType": "text/markdown"}],
  "metrics": {"tests_passed": 12}
}
```

`kind` is one of `transcript`, `spec`, `diff`, `log`, `report`, `note`,
`other`. The file is untrusted: it is stored as an artifact, and only the
checked outcome reaches the event log.

## Agent backends

- `coding-agent` wraps an existing headless coding-agent harness (file
  edits, commands). Used by triager, spec writer and builder.
- `direct-model` calls a model with prepared context and no workspace
  access. Used by reviewer and reporter.
- `fake` (tests and `acf task --backend fake`) stands in for every worker's
  backend and calls no model. It picks each run's outcome from a script by stage and attempt, or else the first
  declared outcome, and writes a report where one is required; its output
  depends only on stage, attempt and snapshot.

The interface (`aspire_cf.orchestrator.backend`): `run(RunRequest) →
RunOutput`. The request carries task, run, stage and attempt, the stage,
worker and model profile, the prompt, the snapshot digest, the task's
artifacts so far and a timeout. The output is the sandbox's status
(`completed`, `failed`, `timed_out`), the raw `result.json`, the files from
`/outputs/artifacts/`, a log and costs. Costs come from the model gateway,
never from the sandbox. The orchestrator, not the backend, decides whether
the output is acceptable.

## Model registry

Maps profiles to provider, model, family (for reviewer independence) and
price. Provider credentials stay with the runner.

## Factory API

One API for the dashboard, chat UI, triggers and AskPanDA. REST plus a
streaming channel (SSE or WebSocket) for messages and run events.

| Resource | Operations |
|---|---|
| Tasks | submit, list, get, cancel, events (streamed), artifacts |
| Gates | list pending, decide |
| Conversations, messages | create, list, search, stream replies, export Markdown |
| Modes | list |
| Findings | get, create fix task |
| Metrics | costs by stage, model and period |
| Webhooks | GitHub trigger |

## MCP tools

`submit_task`, `get_task`, `list_tasks`, `list_pending_gates`,
`decide_gate`. A gate decision always carries the identity of the human it
is made for; an agent can relay but never approve.
