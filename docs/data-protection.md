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

A core component in the model gateway, applied per provider according to its
`dataPolicy` (`external` or `internal`).

1. **Secret scan** on every call, whatever the provider: known token and key
   formats, password assignments, proxy and certificate blocks, high-entropy
   strings. A match is replaced; a match it cannot replace blocks the call.
2. **Identifier redaction** for `external` providers: generic rules (e-mail,
   names) plus rules from packs.
3. **Consistent placeholders** (`<USER_1>`, `<DN_1>`), so the model can still
   tell identifiers apart.
4. **Every redaction is an event** (`redaction.applied`, counts and rule
   names only), so filtering is auditable and testable.

Originals stay in the artifact store, readable only by the factory.
Candidate libraries: detect-secrets (Apache 2.0) and Presidio (MIT).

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

Status: the filter does not exist yet, so `/inputs` is not redacted and
sandboxes run with no network at all.

## Packs add rules

Redaction rules are an extension point. The [PanDA pack](panda-pack.md)
adds grid DNs, PanDA and CERN usernames, and proxy and token formats used in
PanDA.

## Testing

The filter has its own test corpus of real-looking logs with planted
secrets and identifiers. A release fails if anything planted gets through.
