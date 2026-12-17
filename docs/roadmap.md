# Roadmap

[← README](../README.md)

## Factory

| Phase | Status | Scope | Exit criterion |
|---|---|---|---|
| 0 | Done | Design documents; cluster questions sent | Design reviewed; Mac container runtime chosen (D27) |
| 1 | In progress | CLI intake, router, triage → implement → deliver; generic example factory; SQLite event log; orchestrator with limits and budgets, tested with a fake agent backend; all in containers (Docker Compose); redaction filter; then the harness bake-off, the coding-agent backend and local Nemotron and Anthropic models | A trivial task completes and can be replayed, with no packs installed; planted secrets never reach a model; images pass the secret check; harness chosen; open question 2 answered |
| 2 | Planned | Spec gate, independent reviewer, limits and budgets with real models | Ambiguous task stops at the gate; bad diff is bounced, then escalated |
| 3 | Planned | API, dashboard, MCP server | Spec approved from the dashboard; AskPanDA reads task status |
| 4 | Planned | PanDA pack (Bamboo), pilot example factory, GitHub trigger | Known historical pilot bugs fixed on the fork with evidence; core tests still pass without the pack |
| 5 | Planned | AskPanDA findings become tasks | One real error cluster becomes a reviewed report |
| 6 | Planned | Scorers, benchmarks, self-improvement | A configuration change chosen by benchmark |
| 7 | Planned | Kubernetes deployment, sign-in | Phase 4 tasks run on the cluster with the same results |

### Phase 1 progress

| Step | Content | Status |
|---|---|---|
| 1 | Scaffolding: package, API probes, images, CI | Done |
| 2 | `factory.yaml` schema and `examples/hello` | Done |
| 3 | Event store, projections, artifacts | Done |
| 4 | CLI intake, orchestrator with a fake agent backend, replay | Done |
| 5 | Local container runner, sandbox contract, pinned repositories | Done |
| 6 | Redaction filter on sandbox inputs, planted-secret corpus, release gate | Done |
| 7 | Harness bake-off | Next |
| 8 | Coding-agent backend, model gateway (local Nemotron, Anthropic) with the redaction filter on every call, sandbox egress per D28 | Planned |

Not yet covered by a step: running the orchestrator inside the Compose
deployment (it needs access to a container engine; open question 9).

## Chat UI

Runs alongside the factory phases ([details](chat-ui.md)).

| Chat phase | Needs |
|---|---|
| 1 — Local chat | Can start during factory Phase 1 |
| 2 — AskPanDA mode | AskPanDA service API |
| 3 — Factory mode | Factory Phase 3 |
| 4 — Create fix task, Kubernetes | Factory Phases 5 and 7 |

## Future agents

Not scheduled. Candidates after Phase 4, in order: reproducer, validator
(CERN-PTEST test jobs for the pilot), visual presenter. See
[agents](agents.md).
