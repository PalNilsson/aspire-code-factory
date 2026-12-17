# Stages

[← README](../README.md)

Every agent stage writes a `result.json` with one of its declared outcomes
(see [interfaces](interfaces.md)). "Done" means the result is valid and the
listed evidence exists as artifacts.

| Stage | Done when | Outcomes |
|---|---|---|
| route | A routing event records the matched rule or fall-through. No model. | entry stage |
| triage | Report: request restated, affected code, reproduction result (for bugs), size and risk. | `needs_spec`, `implement`, `needs_info`, `not_actionable` |
| spec | Spec with product part, technical part and a validation checklist; human gate decides. | `approved`, `changes_requested`, `rejected` |
| implement | Change on a `acf/` branch, static checks and tests pass, merge-risk note written. | `ready_for_review`, `blocked` |
| review | Verdict with reasons; required changes and human questions listed separately. Reviewer does not see the builder's transcript. | `approve`, `changes_required`, `needs_judgement` |
| deliver | Report and/or pull request created; requester notified. | `delivered` |

## The report

Contains the request, triage findings, spec, diff, test evidence, review
verdict, merge-risk note, open questions, cost and duration. A pull request
carries the same content in its description.

Factories add their own skills, merge-risk categories and deliverable
choice; see the [pilot example](pilot-example.md).

## How the orchestrator moves a task

Code: `aspire_cf.orchestrator`. Deterministic; each step appends the events
for one decision (event types in [data model](data-model.md)).

1. **Route.** The first router rule whose `source` and labels all match
   wins; otherwise `router.default`. `task.routed` records the rule index
   (null for the default). Without a router the task enters
   `blueprint.start`.
2. **Check limits** before every run, in this order: cost so far against
   `maxCostUsd`, time since `task.created` against `maxWallMinutes`, runs of
   this stage in this task against `maxRuns` (or `maxRunsPerStage`). The
   first one reached records `limit.exceeded` and moves the task to
   `needs_human` with the limit as reason. A run that pushes the cost over
   the budget still completes, and its transition still applies.
3. **Run** the stage on the agent backend, with the remaining wall time as
   its timeout.
4. **Check the result.** `result.json` must name a declared outcome, list
   exactly the files in `/outputs/artifacts/`, and, in a stage with
   `deliverable: [report]` whose outcome leads to `done`, list a report.
   Otherwise the run fails and the reason is kept as `result-error.txt`.
5. **Transition.** A successful run's `run.finished`, its deliverables and
   its transition (`stage.entered`, or `task.state_changed` to `done` or
   `needs_human` with the outcome as reason) are one append. A failed or
   timed-out run leaves the task in its stage, so the next step runs the
   stage again until its limit is reached.

A run left running by a stopped orchestrator blocks the task until it is
recovered (`acf task run --recover`), which marks it failed. Human gates
(Phase 2) and pull-request deliverables (GitHub step) are not executed yet;
the orchestrator refuses factories that use them.

**Replay.** A replay is a new task with the same snapshot and a
`replay_of` link. With the same configuration and a deterministic backend
it takes the same path, which `acf task replay` checks (log contents, which
hold times, are not compared). The snapshot records
a fingerprint of the factory files, so a replay under a changed
configuration is reported as such.
