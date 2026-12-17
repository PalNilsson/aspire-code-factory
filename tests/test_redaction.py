import base64
import json
import random
import re
import string
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from aspire_cf.redaction import (
    CORE_RULES,
    PLACEHOLDER,
    DataPolicy,
    Kind,
    Redactor,
    Rule,
    UnscannableError,
    entropy,
    local_book,
    looks_random,
)
from aspire_cf.store import Store, new_task_id

CORPUS = Path(__file__).resolve().parent / "redaction_corpus"
ALNUM = string.ascii_letters + string.digits
#: Seeded per test case, so every run checks the same values.
RNG = random.Random(0)


def rand(alphabet: str, n: int) -> str:
    return "".join(RNG.choice(alphabet) for _ in range(n))


def rand_bytes(n: int) -> bytes:
    return RNG.randbytes(n)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def jwt() -> str:
    header = b64url(b'{"alg":"RS256","typ":"JWT"}')
    claims = b64url(json.dumps({"sub": "jdoe", "nonce": rand(ALNUM, 12)}).encode())
    return f"{header}.{claims}.{b64url(rand_bytes(64))}"


def pem(kind: str) -> str:
    body = base64.b64encode(rand_bytes(144)).decode()
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return "\n".join([f"-----BEGIN {kind}-----", *lines, f"-----END {kind}-----"])


#: Planted kinds: what is generated for @@name@@ and whether it is a secret.
PLANTED: dict[str, tuple[Kind, Callable[[], str]]] = {
    "github_token": ("secret", lambda: "ghp_" + rand(ALNUM, 36)),
    "github_pat": ("secret", lambda: "github_pat_" + rand(ALNUM + "_", 82)),
    "aws_key_id": ("secret", lambda: "AKIA" + rand(string.ascii_uppercase + string.digits, 16)),
    "aws_secret": ("secret", lambda: rand(ALNUM + "+/", 40)),
    "anthropic_key": ("secret", lambda: "sk-ant-api03-" + rand(ALNUM + "_-", 93)),
    "openai_key": ("secret", lambda: "sk-proj-" + rand(ALNUM + "_-", 48)),
    "slack_token": ("secret", lambda: f"xoxb-{rand(string.digits, 12)}-{rand(ALNUM, 24)}"),
    "google_key": ("secret", lambda: "AIza" + rand(ALNUM + "_-", 35)),
    "jwt": ("secret", jwt),
    "opaque_token": ("secret", lambda: b64url(rand_bytes(30))),
    "password": ("secret", lambda: "Tr0ub4dor&3-" + rand(ALNUM, 4)),
    "url_password": ("secret", lambda: "pw" + rand(ALNUM, 10)),
    "hex_secret": ("secret", lambda: rand_bytes(32).hex()),
    "random_base64": ("secret", lambda: base64.b64encode(rand_bytes(30)).decode()),
    "private_key": ("secret", lambda: pem("RSA PRIVATE KEY")),
    "proxy": ("secret", lambda: pem("CERTIFICATE") + "\n" + pem("RSA PRIVATE KEY")),
    "email": ("identifier", lambda: f"jane.doe{rand(string.digits, 3)}@example.org"),
    "username": ("identifier", lambda: "jdoe" + rand(string.digits, 3)),
    "url_user": ("identifier", lambda: "svc" + rand(string.ascii_lowercase, 5)),
    "dn_slash": (
        "identifier",
        lambda: "/DC=ch/DC=cern/OU=Organic Units/OU=Users/CN=jdoe/CN=765432/CN=Jane Doe",
    ),
    "dn_comma": ("identifier", lambda: "CN=Jane Doe,OU=Users,O=Example Lab,C=CH"),
}


def fragments(value: str) -> list[str]:
    """What must not appear: the value, and each line of a multi-line one."""
    parts = [line for line in value.splitlines() if not line.startswith("-----")]
    parts.append(value)
    if "Jane Doe" in value:
        parts.append("Jane Doe")
    return [p for p in parts if p]


def fill(template: str) -> tuple[str, dict[str, tuple[Kind, str]]]:
    planted: dict[str, tuple[Kind, str]] = {}

    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in planted:
            kind, make = PLANTED[name]
            planted[name] = (kind, make())
        return planted[name][1]

    return re.sub(r"@@([a-z0-9_]+)@@", value, template), planted


TEMPLATES = sorted(p for p in CORPUS.iterdir() if p.name not in {"README.md", "keep.txt"})
KEEP = [line for line in (CORPUS / "keep.txt").read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
@pytest.mark.parametrize("policy", ["internal", "external"])
@pytest.mark.parametrize("attempt", range(20))  # different values each time
def test_corpus_nothing_planted_gets_through(
    template: Path, policy: DataPolicy, attempt: int
) -> None:
    RNG.seed(f"{template.name}-{policy}-{attempt}")
    text, planted = fill(template.read_text(encoding="utf-8"))
    out = Redactor(local_book()).redact(text, policy).text
    leaks = [
        f"{name}: {fragment[:40]!r}"
        for name, (kind, value) in planted.items()
        if kind == "secret" or policy == "external"
        for fragment in fragments(value)
        if fragment in out
    ]
    assert not leaks, f"{template.name} ({policy}) leaks:\n" + "\n".join(leaks) + "\n\n" + out


def test_corpus_uses_every_planted_kind() -> None:
    used = {m for p in TEMPLATES for m in re.findall(r"@@([a-z0-9_]+)@@", p.read_text("utf-8"))}
    assert used == set(PLANTED)


@pytest.mark.parametrize("policy", ["internal", "external"])
def test_corpus_keeps_what_agents_need(policy: DataPolicy) -> None:
    texts = [fill(p.read_text(encoding="utf-8"))[0] for p in TEMPLATES]
    out = "\n".join(Redactor(local_book()).redact(t, policy).text for t in texts)
    lost = [k for k in KEEP if k not in out]
    assert not lost, f"redacted although needed ({policy}): {lost}"


def test_internal_keeps_identifiers() -> None:
    text = "mail jane@example.org from /home/jdoe as /DC=ch/CN=jdoe/CN=Jane Doe"
    assert Redactor(local_book()).redact(text, "internal").text == text


# ------------------------------------------------------------------- engine


def redact(text: str, policy: DataPolicy = "external") -> str:
    return Redactor(local_book()).redact(text, policy).text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password = hunter2hunter2", "password = <SECRET_1>"),
        ("DB_PASSWORD='s3cret-value'", "DB_PASSWORD='<SECRET_1>'"),
        ('{"api_key": "abcd1234efgh"}', '{"api_key": "<SECRET_1>"}'),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "Authorization: Basic <AUTH_1>"),
        (
            "https://bob:pa55word@host.example.org/x",
            "https://<USER_1>:<PASSWORD_1>@host.example.org/x",
        ),
        ("tokens: 123456, max_tokens = 4096", "tokens: 123456, max_tokens = 4096"),
        ("password: ${DB_PASSWORD}", "password: ${DB_PASSWORD}"),
        ("password: null", "password: null"),
        (
            "ACF_API_TOKEN_FILE=/run/secrets/aspire/api_token",
            "ACF_API_TOKEN_FILE=/run/secrets/aspire/api_token",
        ),
        ("git@github.com:org/repo.git", "git@github.com:org/repo.git"),
        ("C=CH alone is not a DN", "C=CH alone is not a DN"),
    ],
)
def test_rules(text: str, expected: str) -> None:
    assert redact(text) == expected


def test_same_value_same_placeholder() -> None:
    redactor = Redactor(local_book())
    first = redactor.redact("a@example.org b@example.org a@example.org", "external")
    second = redactor.redact("b@example.org", "external")
    assert first.text == "<EMAIL_1> <EMAIL_2> <EMAIL_1>"
    assert second.text == "<EMAIL_2>"
    assert first.counts == {"id.email": 3}


def test_overlaps_merge_and_secrets_win() -> None:
    token = "ghp_" + "Ab1" * 12
    out = Redactor(local_book()).redact(f"export GITHUB_TOKEN={token}", "external")
    assert out.text == "export GITHUB_TOKEN=<GITHUB_TOKEN_1>"
    assert out.counts == {"secret.github_token": 1}


def test_redaction_is_idempotent() -> None:
    for template in TEMPLATES:
        text, _ = fill(template.read_text(encoding="utf-8"))
        redactor = Redactor(local_book())
        once = redactor.redact(text, "external").text
        assert redactor.redact(once, "external").text == once
        assert PLACEHOLDER.search(once)


def test_unscannable_content_is_blocked() -> None:
    redactor = Redactor(local_book())
    with pytest.raises(UnscannableError, match="not UTF-8"):
        redactor.redact_bytes(b"\xff\xfe\x00binary", "internal")
    with pytest.raises(UnscannableError, match="binary"):
        redactor.redact_bytes(b"text\x00with nul", "internal")
    assert redactor.redact_bytes(b"plain", "internal").text == "plain"


def test_random_tokens_without_context_are_caught() -> None:
    """Standalone base64 and alphanumeric tokens: the entropy rule's miss rate.

    base64url tokens with three or more '_' or '-' look like dataset names
    and are caught only with context (see looks_random).
    """
    rng = random.Random(1)
    tokens = [
        base64.b64encode(rng.randbytes(length)).decode()[:length]
        for length in range(32, 65, 4)
        for _ in range(250)
    ]
    tokens += [
        "".join(rng.choice(ALNUM) for _ in range(n)) for n in range(32, 65) for _ in range(60)
    ]
    redactor = Redactor(local_book())
    missed = [t for t in tokens if t in redactor.redact(f"blob {t} end", "internal").text]
    assert len(missed) <= len(tokens) * 0.002, missed[:5]


def test_entropy_threshold_scales_with_length() -> None:
    assert entropy("aaaa") == 0
    assert looks_random(base64.b64encode(random.Random(2).randbytes(30)).decode())
    assert not looks_random("c767fb526c56e3f105fc0f0bacf519be8f45f5c2")  # hex: a commit
    assert not looks_random("AbstractSingletonProxyFactoryBeanImplementation")  # no digit
    assert not looks_random("PhPy8EG_A14_ttbar_hdamp258p75_nonallhad")
    assert not looks_random("6f0a6c3e-9b6d-4f8a-a1b2-3c4d5e6f7a8b")  # a UUID
    assert not looks_random("mc20_13TeV_MC_Py8EG_A14NNPDF23LO_jj_JZ2")
    assert not looks_random("HLT_e26_lhtight_ivarloose_L1EM22VHI")


def test_rule_names_and_labels_are_checked() -> None:
    with pytest.raises(ValueError, match="bad rule name"):
        Rule("Secret!", "secret", "X", re.compile("x"))
    with pytest.raises(ValueError, match="bad placeholder label"):
        Rule("secret.x", "secret", "lower", re.compile("x"))
    assert len({r.name for r in CORE_RULES}) == len(CORE_RULES)


def test_extra_rules_from_packs() -> None:
    panda_user = Rule("id.panda_user", "identifier", "USER", re.compile(r"user\.(?P<value>\w+)\."))
    redactor = Redactor(local_book(), [*CORE_RULES, panda_user])
    assert redactor.redact("user.jdoe.test.v1", "external").text == "user.<USER_1>.test.v1"


# -------------------------------------------------------------------- store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store.open(tmp_path / "data") as s:
        yield s


def test_placeholders_are_kept_per_task(store: Store, tmp_path: Path) -> None:
    one, two = new_task_id(), new_task_id()
    items = [("EMAIL", "a@x.org"), ("EMAIL", "b@x.org"), ("USER", "a"), ("EMAIL", "a@x.org")]
    assert store.placeholders(one, items) == {
        ("EMAIL", "a@x.org"): "<EMAIL_1>",
        ("EMAIL", "b@x.org"): "<EMAIL_2>",
        ("USER", "a"): "<USER_1>",
    }
    assert store.placeholders(two, [("EMAIL", "b@x.org")]) == {("EMAIL", "b@x.org"): "<EMAIL_1>"}
    store.rebuild_projections()
    store.close()
    with Store.open(tmp_path / "data") as again:
        assert again.placeholders(one, [("EMAIL", "b@x.org"), ("EMAIL", "c@x.org")]) == {
            ("EMAIL", "b@x.org"): "<EMAIL_2>",
            ("EMAIL", "c@x.org"): "<EMAIL_3>",
        }
    db = (tmp_path / "data" / "factory.db").read_bytes()
    assert b"a@x.org" not in db  # only digests are stored
