"""Redaction rules: what counts as a secret or an identifier (docs/data-protection.md).

A rule is a regular expression; if it has a group named ``value``, only that
part is replaced (``password=<SECRET_1>`` keeps the key). Secrets are
removed for every provider; identifiers only for ``external`` ones. Packs
add rules of their own (e.g. grid DNs in PanDA's formats, CERN usernames).
"""

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

Kind = Literal["secret", "identifier"]
DataPolicy = Literal["internal", "external"]

#: What a replacement looks like; never matched again, so redaction is idempotent.
PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9_]*_\d+>")
RULE_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")


@dataclass(frozen=True)
class Rule:
    name: str  # e.g. secret.github_token; recorded in redaction.applied
    kind: Kind
    label: str  # placeholder label: <LABEL_n>
    pattern: re.Pattern[str]
    check: Callable[[str], bool] | None = None  # extra test on the matched value

    def __post_init__(self) -> None:
        if not RULE_NAME.match(self.name) or len(self.name) > 64:
            raise ValueError(f"bad rule name {self.name!r}")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", self.label):
            raise ValueError(f"bad placeholder label {self.label!r}")

    def applies(self, policy: DataPolicy) -> bool:
        return self.kind == "secret" or policy == "external"


# ------------------------------------------------------------------ checks


def entropy(text: str) -> float:
    """Shannon entropy in bits per character."""
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


_HEX = re.compile(r"[0-9a-fA-F]+")


def looks_random(value: str) -> bool:
    """A long token whose entropy is that of random data, not of a name.

    The threshold is about the 0.01st percentile of random base64 strings of
    the same length (3.95 bits per character at 32 characters, rising with
    length). Kept as names: pure hex (commit ids, digests); tokens with three
    or more ``_`` or ``-`` (dataset and trigger names; base64url secrets of
    that shape are caught only with context: a keyword, header, URL or known
    prefix); tokens without a digit unless they have base64's ``+``, ``/``
    or ``=`` (CamelCase names).
    """
    if _HEX.fullmatch(value) or value.count("_") + value.count("-") >= 3:
        return False
    if not any(c.isdigit() for c in value) and not set(value) & set("+/="):
        return False
    threshold = min(3.95 + 0.026 * (len(value) - 32), 4.75)
    return entropy(value) >= threshold


_NOT_SECRET = {"none", "null", "true", "false", "redacted", "hidden", "xxxxxx", "******"}
_PATH = re.compile(r"(?:/|~/|\./)[\w.-]+(?:/[\w.-]+)+/?")


def plausible_secret(value: str) -> bool:
    """For keyword rules: skip numbers, placeholders, references and file paths."""
    lowered = value.lower()
    return not (
        value.isdigit()
        or lowered in _NOT_SECRET
        or set(value) <= {"*", "x", "X", "."}
        or value.startswith(("$", "%", "{{"))
        or _PATH.fullmatch(value)
    )


def personal_email(value: str) -> bool:
    return value.split("@", 1)[0].lower() not in {"git", "noreply", "no-reply"}


# ------------------------------------------------------------------- rules

# Keywords that announce a secret, not a secret.
_SECRET_KEYWORDS = "|".join(
    (
        "password",
        "passwd",
        "passphrase",
        "secret",
        "token",
        r"api[_-]?key",
        "apikey",
        r"access[_-]?key",
        r"private[_-]?key",
        "credentials?",
    )
)
_KEY_CHARS = r"[A-Za-z0-9+/_-]"  # base64 and base64url; "=" only as padding at the end


def _secret(
    name: str, label: str, pattern: str, check: Callable[[str], bool] | None = None
) -> Rule:
    return Rule(f"secret.{name}", "secret", label, re.compile(pattern), check)


def _identifier(
    name: str, label: str, pattern: str, check: Callable[[str], bool] | None = None
) -> Rule:
    return Rule(f"id.{name}", "identifier", label, re.compile(pattern), check)


CORE_RULES: tuple[Rule, ...] = (
    # Keys, certificates and grid proxies; an unterminated block runs to the end.
    _secret(
        "pem_block", "PEM_BLOCK", r"(?s)-----BEGIN ([A-Z0-9 ]+)-----.*?(?:-----END \1-----|\Z)"
    ),
    _secret(
        "github_token",
        "GITHUB_TOKEN",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b",
    ),
    _secret("aws_access_key", "AWS_KEY", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    _secret("anthropic_key", "API_KEY", r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    _secret("openai_key", "API_KEY", r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"),
    _secret("slack_token", "SLACK_TOKEN", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    _secret("google_api_key", "API_KEY", r"\bAIza[0-9A-Za-z_-]{35}"),
    _secret("jwt", "JWT", r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    _secret(
        "auth_header",
        "AUTH",
        r"(?i)\b(?:proxy-)?authorization\s*[:=]\s*(?:bearer|basic|token|digest)?\s*"
        r"(?P<value>[A-Za-z0-9._~+/=-]{8,})",
    ),
    _secret("bearer", "AUTH", r"(?i)\bbearer\s+(?P<value>[A-Za-z0-9._~+/=-]{16,})"),
    _secret(
        "url_password",
        "PASSWORD",
        r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@<>]+:(?P<value>[^/\s@<>]+)@",
    ),
    _secret(
        "assignment",
        "SECRET",
        rf"(?i)(?<![A-Za-z0-9])[A-Za-z0-9_.-]*(?:{_SECRET_KEYWORDS})[A-Za-z0-9_.-]*"
        r"[\"']?\s*(?:=|:|=>)\s*[\"']?(?P<value>[^\s\"'<>,;]{6,})",
        plausible_secret,
    ),
    _secret(
        "high_entropy",
        "SECRET",
        rf"(?<!{_KEY_CHARS}){_KEY_CHARS}{{32,}}={{0,2}}(?![A-Za-z0-9+/=_-])",
        looks_random,
    ),
    _identifier(
        "email",
        "EMAIL",
        # Not right after ':' or '/', where it would be a URL's user:password@host.
        r"(?<![\w.%+:/-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        personal_email,
    ),
    _identifier("url_user", "USER", r"://(?P<value>[^/\s:@<>]+)(?::[^/\s@<>]*)?@"),
    # X.509 distinguished names, slash form (/DC=ch/.../CN=Name) and comma form.
    _identifier(
        "dn",
        "DN",
        r"(?:/(?:DC|C|ST|L|O|OU|CN|UID|emailAddress)=[^/\n\"',;<>]+){2,}",
    ),
    _identifier(
        "dn_comma",
        "DN",
        r"\b(?:CN|OU|DC|O|C|L|ST|UID)=[^,\n<>]+(?:,\s*(?:CN|OU|DC|O|C|L|ST|UID)=[^,\n<>]+)+",
    ),
    _identifier("home_user", "USER", r"(?:/home|/Users)/(?P<value>[A-Za-z0-9._-]+)"),
)
