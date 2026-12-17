# Data protection

[← README](../README.md)

Coding agents read files and logs inside their sandbox and send what they
read to a model. Filtering only at intake would therefore miss most of it, so
the filter sits on **every outbound model call**.

## What may leave

| Data | Commercial API | CERN AI Gateway, local |
|---|---|---|
| Source code (open-source repositories) | Yes | Yes |
| Job logs (e.g. `pilotlog.txt`, `payload.stdout`, `payload.stderr`) and job metadata (JSON) | Yes, after redaction | Yes, after secret scanning |
| User identifiers (names, usernames, e-mail, grid DNs) | No | Configurable |
| Tokens, passwords, proxies, keys | Never | Never |

## Redaction filter

Code: `aspire_cf.redaction`. A core component, applied per model according
to its `dataPolicy` (`external` or `internal`): today to sandbox inputs,
with the model gateway to every call.

1. **Secret scan** whatever the provider: PEM blocks (keys, certificates,
   proxies), known token formats (GitHub, AWS, Anthropic, OpenAI, Slack,
   Google, JWT), `Authorization`/`Bearer` values, passwords in URLs,
   `password=`, `*_TOKEN:` and similar assignments, and high-entropy
   strings. Content that cannot be scanned (binary files) is withheld.
2. **Identifier redaction** for `external` providers: e-mail addresses,
   X.509 DNs (slash and comma form), user names in URLs and in `/home/…`
   and `/Users/…` paths; packs add their own rules.
3. **Consistent placeholders** per task (`<EMAIL_1>`, `<DN_1>`), so the
   model can still tell identifiers apart, and inputs and calls agree. The
   store keeps only a SHA-256 of each original.
4. **Every redaction is an event** (`redaction.applied`: rule names,
   counts, items withheld), so filtering is auditable and testable.

Originals stay in the artifact store, readable only by the factory.

Known limits: personal names in free text are not detected (that needs
named-entity recognition, e.g. Presidio); `internal` models always see
identifiers (the doc's "configurable" is not configurable yet); the
entropy rule keeps hex strings (commit ids, digests) and names with three
or more `_` or `-`, so a context-free base64url token of that shape passes
unless a keyword, header, URL or known prefix gives it away. Random base64
and alphanumeric tokens without context are caught in over 99.6% of cases
(32 characters; more for longer ones).

We use our own rule engine rather than detect-secrets or Presidio: we need
exact spans to replace, consistent placeholders and pack rules, and
Presidio's models are a heavy download. Either can be added behind the
`Rule` interface if the corpus shows gaps.

## Redaction before the sandbox (D28)

Everything placed in a sandbox's `/inputs` (logs, trigger text, evidence from
packs) is a redacted copy, filtered for the strictest `dataPolicy` the stage
may use. Placeholders are consistent per task, so inputs and model calls
agree. The gateway filter still runs on every call, as a second layer.

Because a sandbox then holds nothing confidential, its egress may be relaxed
until Kubernetes NetworkPolicy is available: internet yes; host, private and
internal ranges no. This holds only while sandboxes have no credentials:
models are reached only through the factory gateway with a per-run,
budget-capped token, and the factory, not the sandbox, pushes to GitHub.
It does not solve isolation on aipanda033 (host networking; open question 9).

Status: `/inputs` is redacted for the stage model's `dataPolicy`. Sandboxes
still run with no network: they have nothing to reach before the model
gateway, which brings relaxed egress (Phase 1 step 8).

## Packs add rules

Redaction rules are an extension point. The [PanDA pack](panda-pack.md)
adds grid DNs, PanDA and CERN usernames, and proxy and token formats used in
PanDA.

## Testing

`tests/redaction_corpus/` holds real-looking logs, configuration, shell
output and job metadata with planted secrets and identifiers, filled with
fresh generated values for each test case, plus a list of strings that must
survive (commit ids, digests, dataset names, paths). Anything planted that
gets through fails `scripts/check.sh`, which CI and the release workflow
run, so a release cannot ship with a leak.
