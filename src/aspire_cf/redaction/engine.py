"""Apply redaction rules to text.

All matches of the applicable rules are collected first. Overlapping matches
are merged into one replacement (so nothing leaks around an edge), which
takes the label of the first rule, a secret rule winning over an identifier
rule. Each distinct value gets a placeholder from a :class:`PlaceholderBook`,
so the same e-mail address is ``<EMAIL_1>`` everywhere in a task.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from aspire_cf.redaction.rules import CORE_RULES, PLACEHOLDER, DataPolicy, Rule

#: (label, original value) → placeholder, for many values at once.
PlaceholderBook = Callable[[Sequence[tuple[str, str]]], dict[tuple[str, str], str]]


class UnscannableError(ValueError):
    """Content that cannot be scanned, so it must not be passed on."""


@dataclass
class Redacted:
    text: str
    counts: Counter[str] = field(default_factory=Counter[str])


@dataclass
class _Span:
    start: int
    end: int
    rule: Rule


def local_book() -> PlaceholderBook:
    """Placeholders numbered in memory, for tests and one-off use."""
    numbers: dict[tuple[str, str], str] = {}
    per_label: Counter[str] = Counter()

    def book(items: Sequence[tuple[str, str]]) -> dict[tuple[str, str], str]:
        for label, value in items:
            if (label, value) not in numbers:
                per_label[label] += 1
                numbers[(label, value)] = f"<{label}_{per_label[label]}>"
        return {item: numbers[item] for item in items}

    return book


class Redactor:
    def __init__(self, book: PlaceholderBook, rules: Iterable[Rule] = CORE_RULES) -> None:
        self._book = book
        self._rules = tuple(rules)

    def _spans(self, text: str, policy: DataPolicy) -> list[_Span]:
        found: list[_Span] = []
        for rule in self._rules:
            if not rule.applies(policy):
                continue
            has_value = "value" in rule.pattern.groupindex
            for match in rule.pattern.finditer(text):
                group = "value" if has_value and match.group("value") is not None else 0
                start, end = match.span(group)
                value = text[start:end]
                if not value or PLACEHOLDER.fullmatch(value):
                    continue
                if rule.check is not None and not rule.check(value):
                    continue
                found.append(_Span(start, end, rule))
        found.sort(key=lambda s: (s.start, s.rule.kind != "secret", s.start - s.end))
        merged: list[_Span] = []
        for span in found:
            last = merged[-1] if merged else None
            if last is not None and span.start < last.end:
                last.end = max(last.end, span.end)
                if last.rule.kind != "secret" and span.rule.kind == "secret":
                    last.rule = span.rule
            else:
                merged.append(_Span(span.start, span.end, span.rule))
        return merged

    def redact(self, text: str, policy: DataPolicy) -> Redacted:
        spans = self._spans(text, policy)
        if not spans:
            return Redacted(text)
        items = [(s.rule.label, text[s.start : s.end]) for s in spans]
        placeholders = self._book(items)
        parts: list[str] = []
        counts: Counter[str] = Counter()
        position = 0
        for span, item in zip(spans, items, strict=True):
            parts += [text[position : span.start], placeholders[item]]
            position = span.end
            counts[span.rule.name] += 1
        parts.append(text[position:])
        return Redacted("".join(parts), counts)

    def redact_bytes(self, data: bytes, policy: DataPolicy) -> Redacted:
        """Redact UTF-8 text; anything else cannot be scanned and is blocked."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise UnscannableError("not UTF-8 text") from None
        if "\x00" in text:
            raise UnscannableError("binary content")
        return self.redact(text, policy)
