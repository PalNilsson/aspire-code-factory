# Data model

[← README](../README.md)

The store is event-sourced: an append-only event log is the source of truth;
other tables are projections. Large content (transcripts, diffs, logs) is
stored as artifacts. Untrusted text never goes into event payloads.

## Factory entities

| Entity | Purpose |
|---|---|
| Task | One unit of requested work and its current state |
| Snapshot | Immutable intake record: payload, attachments, repo SHAs, config and model versions, evidence from packs |
| Run | One attempt at one stage: worker, model, outcome, cost |
| Gate | A pending or decided human decision |
| Artifact | Content-addressed file: transcript, spec, diff, log, report |
| Event | Append-only record with actor and small payload |

## Chat entities

| Entity | Purpose |
|---|---|
| Conversation | A chat: title, project, tags, pinned/archived, default mode |
| Message | One message, with the mode it was sent in |
| Mode | A profile: system prompt, tools, model, renderers |
| Finding | A structured result from a chat mode (e.g. AskPanDA: error class, sites, example jobs, links) |
| Conversation ↔ Task | Many-to-many link between chats and factory tasks |
| Finding → Task | Which task a "Create fix task" action started |

Search uses SQLite FTS5 locally; the server database is to be decided (see
[decisions](decisions.md)). SQLAlchemy keeps either option open.

## Event store

Code: `aspire_cf.store`. One SQLite database plus an artifact directory under
`ACF_DATA_DIR` (`/data` in containers):

```
<data>/factory.db      events, meta, projections (WAL mode)
<data>/artifacts/      sha256/<first 2 hex>/<digest>, read-only files
```

- **Append-only.** Database triggers refuse `UPDATE` and `DELETE` on
  `events`; `seq` orders the whole log and is never reused.
- **One transaction per append.** Validating the payload, writing the event
  and updating the projections succeed or fail together. `append_all`
  appends several events for one task atomically. Writers take the write
  lock up front (`BEGIN IMMEDIATE`), so concurrent writers queue.
- **No untrusted text.** Every string in a payload is an identifier, enum,
  digest or URL with a fixed pattern (enforced by a test over all payload
  types). Trigger text, logs and reasons go into artifacts, referenced by
  digest; a digest the artifact store does not hold is refused.
- **Consistency.** An event that does not fit the log is refused: unknown
  task, events after `done` or `cancelled`, a run started outside the
  current stage or while another runs, a run finished twice, a second open
  gate, a gate decided twice. Which stage comes next is the orchestrator's
  business, not the store's.
- **Projections** (`tasks`, `runs`, `gates`, `task_artifacts`,
  `deliverables`) are rebuilt from the log with `acf store rebuild`.
- **Schema version** in `meta`. A different version is refused; there are
  no migrations yet. Projection changes need only a rebuild.
- **Identifiers:** `task-`, `run-`, `gate-` plus 16 hex digits. Actors are
  `system`, `cli`, `router`, `orchestrator`, `runner`, `gateway`, or
  `human:`, `trigger:`, `mcp:` plus an id.

Task states: `active`, `needs_human`, `done`, `cancelled`; `done` and
`cancelled` are final and withdraw an open gate.

## Intake

Code: `aspire_cf.intake`. The intake record is the task's snapshot artifact
(`intake.json`, kind `snapshot`), written in the same append as
`task.created`:

| Field | Content |
|---|---|
| `format` | `acf.intake/v0` |
| `factory`, `fingerprint` | Factory id; SHA-256 over its `factory.yaml`, worker and prompt files |
| `source` | Trigger kind, e.g. `cli` |
| `labels`, `givenLabels` | Normalised labels (as in `task.created`); labels as given |
| `request` | The request text (untrusted) |
| `repositories` | Id, URL and the commit `HEAD` pointed to at intake (null if submitted for a backend without workspace) |

Labels are normalised to lower-case tokens: accents removed, other
characters and spaces become `-`, at most 63 characters, duplicates and
empty labels dropped (`Good First Issue` → `good-first-issue`). At most 32
labels; the request must not be empty or larger than 1 MiB. Identical
requests share one snapshot file. Commits are pinned with `git ls-remote`,
so a task and its replays see the same code. Attachments come later.

## Event types

| Type | Payload |
|---|---|
| `task.created` | factory, source, labels, snapshot (digest of the intake record), the task it replays (if any) |
| `task.routed` | target stage, index of the matched rule (null: default) |
| `stage.entered` | stage |
| `run.started` | run, stage, worker, model profile |
| `run.finished` | run, status (`succeeded`, `failed`, `cancelled`, `timed_out`), outcome (when succeeded), result digest |
| `gate.opened` | gate, stage, kind, subject digest |
| `gate.decided` | gate, decision, the human it is made for, note digest |
| `artifact.created` | digest, kind, file name, media type, size, run |
| `cost.recorded` | run, model profile, USD, tokens |
| `limit.exceeded` | limit (`max_runs`, `max_cost_usd`, `max_wall_minutes`), stage, maximum, observed |
| `task.state_changed` | state, reason |
| `deliverable.created` | kind (`report` with its artifact, `pull-request` with its URL) |
| `redaction.applied` | run, target (`inputs`, `model_call`), data policy, replacements per rule name, items withheld; never content ([data protection](data-protection.md)) |

Later: `score.recorded` with scorers (Phase 6).

Redaction placeholders (`<EMAIL_1>`) are numbered per task in the
`placeholders` table, keyed by the SHA-256 of the original value. It is not
a projection: events never hold originals, so a rebuild keeps it.
