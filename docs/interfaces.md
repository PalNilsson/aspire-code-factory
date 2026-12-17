# Interfaces

[← README](../README.md)

## Runner

Creates one isolated sandbox per stage run (`aspire_cf.runner`): `check`,
`start`, `status`, `logs`, `cancel`, `cleanup`. Implementations: `docker`
(local containers; hardening in [containers](containers.md)), `process`
(same layout as a local process, no isolation, for tests and trials);
Kubernetes Jobs later. Log streaming comes with the API.

Every sandbox has the same layout (`aspire_cf.sandbox`):

| Path | Contents |
|---|---|
| `/workspace/<repo-id>/` | Each repository at the commit pinned at intake; no remote |
| `/inputs/task.json` | Task, run, stage, attempt, declared outcomes, deliverable, worker, model profile, timeout, snapshot digest, file list, withheld artifacts, repositories |
| `/inputs/prompt.md`, `role.md`, `request.md` | Stage prompt, worker role prompt, request text (untrusted) |
| `/inputs/artifacts/NNN-<name>` | The task's earlier artifacts |
| `/outputs/result.json` | Required: outcome, summary, artifact list, metrics |
| `/outputs/artifacts/` | Files to keep, all listed in `result.json` |

`/inputs` is read-only and redacted for the stage model's `dataPolicy`
([data protection](data-protection.md)); artifacts that cannot be scanned
are withheld and named in `task.json`. Readers ignore unknown `task.json`
fields, so older agent images work with newer factories; a breaking change
gets a new `format`. The working directory is the repository when there
is one. The sandbox backend (`SandboxBackend`) prepares the directories
under `ACF_DATA_DIR/runs/<run>`, waits for the sandbox up to the run's
timeout, reads the outputs and removes sandbox and directories. Outputs are
read without following symbolic links, only regular files, at most 100
files, 64 MiB each and 256 MiB in all; anything else fails the run. A
non-zero exit fails the run (its `result.json` is kept as evidence).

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
  backend and calls no model. It picks each run's outcome from a script by
  stage and attempt, or else the first declared outcome, and writes a
  report where one is required; its output depends only on stage, attempt
  and snapshot. `sandbox-fake` runs the same fake agent inside a sandbox
  (`acf sandbox fake`), to exercise runner and contract until a harness
  replaces it.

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
