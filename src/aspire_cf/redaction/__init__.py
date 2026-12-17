"""The redaction filter: secrets out for every model, identifiers out for external ones.

See docs/data-protection.md. :class:`Redactor` applies :data:`CORE_RULES`
(plus pack rules); placeholders come from a :data:`PlaceholderBook`, which
the store keeps per task (:meth:`aspire_cf.store.Store.placeholders`).
"""

from aspire_cf.redaction.engine import (
    PlaceholderBook,
    Redacted,
    Redactor,
    UnscannableError,
    local_book,
)
from aspire_cf.redaction.rules import (
    CORE_RULES,
    PLACEHOLDER,
    DataPolicy,
    Kind,
    Rule,
    entropy,
    looks_random,
)

__all__ = [
    "CORE_RULES",
    "PLACEHOLDER",
    "DataPolicy",
    "Kind",
    "PlaceholderBook",
    "Redacted",
    "Redactor",
    "Rule",
    "UnscannableError",
    "entropy",
    "local_book",
    "looks_random",
]
