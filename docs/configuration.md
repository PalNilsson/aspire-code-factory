# Configuration

[← README](../README.md)

A factory is a directory under version control:

```
examples/pilot/
  factory.yaml           # packs, repositories, models, defaults, router, blueprint
  workers/<name>.md      # role prompt + permissions (front matter)
  stages/<name>.md       # stage prompts
  skills/<name>/SKILL.md
  triggers/<name>.yaml   # how work enters
```

## Rules

- Transitions are keyed on each stage's declared outcomes; every outcome has
  exactly one transition. Targets are stages, `done` or `needs_human`.
- The router's rules match on `source` and `labels`; unmatched tasks go to
  `router.default`. Labels are lower-case tokens (letters, digits,
  `. _ : / -`); intake will normalise trigger labels to that form.
- Models are referenced through named profiles, so benchmarks can swap them.
  A profile's `fallback` must keep its `dataPolicy`.
- Budgets and loop limits are explicit: `defaults.limits.maxRunsPerStage`,
  overridable per stage with `maxRuns`.
- `independence.differentFamilyFrom` names the stages whose model families a
  stage must not share, fallbacks included (D9).
- Each model profile has a `dataPolicy` that decides what the redaction
  filter removes ([data protection](data-protection.md)).
- Workers declare their backend, secrets (by name) and network allowlist in
  front matter.
- Packs are enabled by name; their parts are referenced by name (see
  [extensibility](extensibility.md)).
- Unknown fields, duplicate YAML keys, unreachable stages and blueprints
  with no path to `done` are errors.

## Validation

```
uv run acf validate examples/hello
uv run acf schema > schema/factory.schema.json
```

The schema is defined as Pydantic models (`aspire_cf.config`); the generated
[JSON Schema](../schema/factory.schema.json) gives editors completion and
checks. Triggers and skills are not validated yet.

## Example (abridged)

From [`examples/hello`](../examples/hello/factory.yaml), plus a reviewer:

```yaml
schemaVersion: acf/v0
id: hello
packs: []
repositories:
  - { id: aspire-code-factory, url: https://github.com/PalNilsson/aspire-code-factory,
      access: read }
models:
  profiles:
    local:  { provider: openai-compatible, endpoint: http://localhost:11434/v1,
              model: nemotron-3-nano, family: nvidia, dataPolicy: internal }
    claude: { provider: anthropic, model: claude-sonnet-5-5, family: anthropic,
              dataPolicy: external }
defaults:
  budget: { maxCostUsd: 2, maxWallMinutes: 30 }
  limits: { maxRunsPerStage: 3 }
router:
  rules:
    - { match: { labels: [trivial] }, to: implement }
  default: triage
blueprint:
  start: route
  stages:
    triage:
      worker: builder
      model: local
      prompt: stages/triage.md
      outcomes:
        implement: The change is small and clear.
        needs_info: More input is needed.
        not_actionable: Duplicate, done or out of scope.
      transitions: { implement: implement, needs_info: needs_human,
                     not_actionable: done }
    review:
      worker: reviewer
      model: local
      prompt: stages/review.md
      independence: { differentFamilyFrom: [implement] }
      maxRuns: 3
      outcomes: { approve: …, changes_required: …, needs_judgement: … }
      transitions: { approve: deliver, changes_required: implement,
                     needs_judgement: needs_human }
    # implement and deliver follow the same pattern; spec adds
    # `gate: human-approval`, deliver adds `deliverable: [report]`.
```

A worker file, `workers/builder.md`:

```markdown
---
backend: coding-agent     # or direct-model
secrets: []               # names; the runner supplies them as files
egress: []                # hosts the sandbox may reach
---
Role prompt …
```
