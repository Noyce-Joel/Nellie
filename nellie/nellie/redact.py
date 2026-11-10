"""Secrets out of text before it is stored or sent: known key formats, high-entropy tokens, emails."""

import math
import re
from collections import Counter

ESC = r"(?<=\\[nrt])|(?<=\\u[0-9a-fA-F]{4})"  # right after a literal \n \r \t or \uXXXX: JSON-dumped input, printf
B = r"(?:\b|" + ESC + r"|(?<=[^\x00-\x7f]))"  # a word boundary, such an escape, or a non-ASCII letter before it
SECRET_PATTERNS = [
    # to its END line, or to the end when it was cut off before one; one pattern, so a BEGIN with no END is linear
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(?:.*?-----END [A-Z ]*PRIVATE KEY"
            r"(?: BLOCK)?-----|.*)",
            re.S,
        ),
    ),
    ("anthropic", re.compile(B + r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai", re.compile(B + r"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("aws", re.compile(B + r"(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Za-z])")),  # no \b after: CJK text is a "word" too
    ("github", re.compile(B + r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("slack", re.compile(B + r"xox[a-eprs]-[A-Za-z0-9\-]{10,}")),
    ("google", re.compile(B + r"AIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])")),
    (
        "jwt",
        re.compile(
            r"(?:" + ESC + r"|(?<![A-Za-z0-9_\-]))eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
        ),
    ),
    # user:pass, :pass, or a token as the user; after :// or JSON's :\/\/
    ("url_creds", re.compile(r"(?:(?<=://)|(?<=:\\/\\/)|(?<=:\\\\/\\\\/))(?:[^/\s:@]*:[^@\s/]+|[^/\s:@]{20,})(?=@)")),
    # an address names a person; one that names a tool (git@host:, noreply@) or an example is kept (SECRET_CHECK)
    (
        "email",
        re.compile(
            B + r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@(?![0-9])(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}"
            r"(?![A-Za-z0-9-])"
        ),
    ),
    (
        "keys",
        re.compile(B + r"(?:[sr]k_live_[0-9A-Za-z]{10,}|glpat-[\w-]{20,}|npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{30,})"),
    ),
    ("bearer", re.compile(r"(?i)(" + B + r"bearer\s+)([\w.~+/=-]{8,})")),
    # the credential after any one-word scheme, if it looks like a token: `Authorization: Bearer ${TOKEN}` is code
    ("authorization", re.compile(r"(?i)(" + B + r"authorization[\"']?\s*[:=]\s*[\"']?(?:\w+\s+)?)([\w.~+/=-]{8,})")),
    (
        "password",
        re.compile(r"(--password(?:=|\s+|\"\s*,\s*\"))(\"[^\"]*\"|'[^']*'|[^\s\"]+)"),
    ),  # also ["--password", "x"]
    # name=value. The name is matched once from its start and checked for a keyword in sub(): a keyword inside the
    # pattern backtracked cubically over names like key.key.key… (62 s for one tool result). Also \"name\":\"v\"
    # (JSON in a command, dumped again), 'name' => v, and cfg['name'] = v
    ("assignment", re.compile(r"(?<![\w.-])([\w.-]+\\*[\"']?\]?\s*[:=]>?\s*\\*[\"']?)([^\s\"'`,;)}]{8,})")),
    # a bare base64 key, "/" and all (AWS secret keys are 40 chars), of exactly 40, 44, 64 or 88 chars, mixed case and
    # a digit; a run whose "/"-pieces are all words, SHAs or camelCase is a path (in a real store's last 40 days, every one)
    # after "=" yes (KEY=…, ?Sig=…); after "." no: that is a domain, and the run its URL path (docs.google.com/…/d/<id>)
    ("base64", re.compile(r"(?:" + ESC + r"|(?<![A-Za-z0-9/+.\\]))[A-Za-z0-9/+]{38,88}={0,2}(?![A-Za-z0-9/+=])")),
]
WORDISH = re.compile(r"[a-z0-9]*|[A-Z0-9]+|[A-Z]?[a-z]+(?:[A-Z][a-z]+)*[0-9]*")  # a path segment: words, a SHA
SECRET_NAME = re.compile(r"(?i)key|secret|token|passw(?:or)?d|pwd|credential")
ENTROPY_CANDIDATE = re.compile(r"[A-Za-z0-9_\-+/=]{32,}")
PRIVATE = re.compile(r"(?i)<private>.*?(?:</private>|\Z)", re.S)  # yours to keep out; unclosed: hidden to the end


def _entropy(s):
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


def _mixed(s):  # mixed case and a digit: API keys yes; hex SHAs, uuids, words no
    return bool(re.search(r"[a-z]", s) and re.search(r"[A-Z]", s) and re.search(r"\d", s))


def _high_entropy(s):  # > 4 bits/char too; a run with "/" is a path or URL (the base64 rule takes the keys among them)
    return "/" not in s and _mixed(s) and _entropy(s) > 4.0


def _tokenish(s):  # a digit, or mixed case that isn't camelCase: a credential, not `undefined` or `authHeader`
    return bool(re.search(r"\d", s) or (re.search(r"[a-z]", s) and re.search(r"[A-Z]", s) and not WORDISH.fullmatch(s)))


# a match of these patterns is a secret only if its check passes; with two groups, the first (a name) is kept
TOOL_EMAIL = re.compile(
    r"(?i)^(?:git|noreply|no-reply)@|@users\.noreply\.github\.com$|@example\.(?:com|org|net|invalid)$"
)
SECRET_CHECK = {
    "assignment": lambda m: SECRET_NAME.search(m.group(1)),
    "email": lambda m: not TOOL_EMAIL.search(m.group(0)),
    # keys are mixed case, or hex; "sk-learn-…" slugs are neither
    "openai": lambda m: re.search(r"[A-Z]", m.group(0)) or (re.search(r"\d", m.group(0)) and "-" not in m.group(0)[3:]),
    "bearer": lambda m: _tokenish(m.group(2)),
    "authorization": lambda m: _tokenish(m.group(2)),
    "base64": lambda m: (
        len(m.group(0)) in (40, 44, 64, 88)
        and _mixed(m.group(0))
        and not all(WORDISH.fullmatch(x) for x in m.group(0).rstrip("=").split("/"))
    ),
}


def redact(text, hits=None):
    hits = Counter() if hits is None else hits
    text, n = PRIVATE.subn("[private]", text)
    if n:
        hits["private"] += n
    for name, pat in SECRET_PATTERNS:

        def sub(m, name=name, pat=pat):
            if name in SECRET_CHECK and not SECRET_CHECK[name](m):
                return m.group(0)
            hits[name] += 1
            return (m.group(1) + "[REDACTED]") if pat.groups == 2 else "[REDACTED]"

        text = pat.sub(sub, text)

    def ent(m):
        if _high_entropy(m.group(0)):
            hits["entropy"] += 1
            return "[REDACTED]"
        return m.group(0)

    return ENTROPY_CANDIDATE.sub(ent, text)
