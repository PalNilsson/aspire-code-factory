# Redaction corpus

Templates of real-looking logs, configuration and shell output with planted
secrets and identifiers. `@@name@@` marks a planted value; the test
(`tests/test_redaction.py`) fills each one with a freshly generated value
of that kind, so no token-shaped strings live in the repository. Anything
planted that survives redaction fails the test suite, and with it CI and
releases (docs/data-protection.md).

`keep.txt` lists strings that must survive: commit ids, digests, dataset
names, paths and other things agents need.

To add a case: put a template here, using the names defined in
`PLANTED` in the test, and run `scripts/check.sh`.
