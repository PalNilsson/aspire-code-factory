# Frameworks

[← README](../README.md)

ASPIRE uses existing open-source frameworks wherever they fit. It builds only
the thin layer that none of them provides: the deterministic orchestrator,
the factory API and the pack system.

## What we use

| Need | Framework | License |
|---|---|---|
| Coding agent (triage, spec, builder) | One of OpenHands, mini-swe-agent, Aider, OpenCode; chosen by bake-off | MIT / Apache 2.0 |
| Model access, cost tracking | LiteLLM | MIT |
| Direct-model stages (reviewer, reporter, foreman) | PydanticAI | MIT |
| MCP server and clients | `mcp` SDK, FastMCP | MIT / Apache 2.0 |
| API and storage | FastAPI, Pydantic, SQLAlchemy | MIT |
| Scorers and benchmarks (Phase 6) | Inspect AI | MIT |
| Chat UI components | assistant-ui | MIT |
| Local model serving | Ollama, LM Studio, mlx-lm, llama.cpp | MIT (LM Studio: free, not open source) |
| Redaction filter | Own rule engine; detect-secrets or Presidio only if the corpus shows gaps ([why](data-protection.md#redaction-filter)) | — |
| Durable workflows (if needed) | DBOS | MIT |

All dependencies are pinned to exact versions.

## Harness bake-off (Phase 1)

The coding-agent harness does most of the work, so it is chosen on evidence:
three to five historical pilot fixes are reverted and given to each
candidate, with the same models (one local open-weight, one Anthropic). We
compare success, cost, time and how easily the harness runs in a container
sandbox. The tasks become the start of the Phase 6 benchmark suite.

## Why not an existing factory or agent framework?

| Alternative | Why not |
|---|---|
| Hosted factories (e.g. Warp) | Code, logs and credentials leave our control; cannot run on CERN Kubernetes; usually tied to the vendor's models |
| Agent orchestration (LangGraph, CrewAI, AutoGen) | Let models steer the workflow; we require deterministic, auditable transitions (D4, D5). They add no gates, snapshots, replay or packs |
| Workflow engines (Temporal, Prefect) | Solve durability, not agents; Temporal adds a server cluster to operate. DBOS is kept in reserve as a library-only option |
| A coding agent as the whole factory (e.g. OpenHands resolver) | One agent per issue; no spec gate, independent reviewer, validation, budgets or outer loop. We use it as a component instead |

In short: no existing framework provides a deterministic, model-agnostic,
self-hostable pipeline with human gates, replayable snapshots and
domain packs. What we build is that layer; everything underneath is reused.
We revisit this if a framework appears that covers it.
