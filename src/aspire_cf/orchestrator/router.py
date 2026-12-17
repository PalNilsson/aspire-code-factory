"""The router: fixed rules on a task's source and labels, no model (D6)."""

from collections.abc import Collection

from aspire_cf.config.schema import Router


def route(router: Router, source: str, labels: Collection[str]) -> tuple[str, int | None]:
    """The target stage and the index of the first matching rule (None: ``router.default``).

    A rule matches when its ``source`` (if given) equals the task's source and
    all its labels are among the task's labels.
    """
    for index, rule in enumerate(router.rules):
        match = rule.match
        if match.source is not None and match.source != source:
            continue
        if all(label in labels for label in match.labels):
            return rule.to, index
    return router.default, None
