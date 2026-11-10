"""What redaction removes before anything is stored, sent or shown, and what it keeps."""

import collections
import glob
import json
import os
import tempfile
import time

from support import FAKE_KEY, PLUGIN, captured_entry, digest_ctx, rec

from nellie import archive, distill, memory, redact, transcripts

ENTROPY_TOKEN = "Zq8" + "xK2mP9vL4wR7tN3b" * 2  # 35 mixed-case chars


def test_redact_and_shrink():
    lines = [
        rec("user", f"<system-reminder>hidden</system-reminder>use key {FAKE_KEY} and token={ENTROPY_TOKEN}"),
        rec(
            "assistant",
            [
                {"type": "thinking", "thinking": "secret thoughts"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "npm run test:ci"}},
            ],
        ),
        rec(
            "user",
            [
                {"type": "tool_result", "is_error": True, "content": "TypeError: boom"},
                {"type": "tool_result", "content": "huge successful output"},
            ],
        ),
        rec("assistant", "side", isSidechain=True),
        '{"type":"user","message":{"content":"partial',
    ]
    text = redact.redact(transcripts.shrink(lines))
    assert FAKE_KEY not in text and ENTROPY_TOKEN not in text, text
    assert "hidden" not in text and "secret thoughts" not in text and "huge successful" not in text
    assert "T: Bash npm run test:ci" in text and "E: TypeError: boom" in text and "side" not in text
    assert "R: huge successful" in transcripts.shrink(lines, results=40), "successful tool output on request"
    assert (
        redact.redact("commit 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39 at /a/b/c")
        == "commit 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39 at /a/b/c"
    )  # hex SHA kept


def test_email_addresses_are_redacted_but_tool_addresses_kept():
    for addr in (
        "jane.doe@gmail.com",
        "founder+crm@startup.ai",
        "a.b@imperial.ac.uk",
        "x_y@sub.mail.example.co.uk",
        "J.Smith@Company.COM",
    ):
        out = redact.redact(f"send it to {addr}, thanks")
        assert addr not in out and "[REDACTED]" in out, out
    for keep in (
        "git@github.com:owner/repo.git",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "117308862+someone@users.noreply.github.com",
        "email@example.com",
        "icon@2x.png",
        "pkg@1.2.3",
        "npm i @types/node",
        "a@b.T",
        "build@v2",
    ):
        assert redact.redact(keep) == keep, (keep, redact.redact(keep))
    assert redact.redact("https://alex:hunter2hunter2@github.com/x/y.git") == "https://[REDACTED]@github.com/x/y.git", (
        "credentials in a URL go first, and the host is not taken for an address"
    )
    hits = collections.Counter()
    redact.redact("mail jane@corp.io", hits)
    assert hits["email"] == 1
    t = time.time()
    redact.redact("a" + ".b" * 50000 + "@" + "c." * 50000)
    assert time.time() - t < 1, "no slow path on a long dotted run"


def test_redacts_before_cutting_and_formats_entries():
    body = "A1b2C3d4" * 4
    cut_key = "x" * 3973 + " sk-ant-" + body  # the 4,000-char cut used to leave 19 chars of the key, too few to match
    assert body[:12] not in transcripts.shrink([rec("user", cut_key)]), "a key straddling the cut is still redacted"
    cmd = "echo " + "y" * 180 + " sk-ant-" + body  # same at the 200-char tool-summary cut
    tool = transcripts.shrink([rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}])])
    assert body[:6] not in tool, tool[-40:]
    err = transcripts.shrink(
        [rec("user", [{"type": "tool_result", "is_error": True, "content": "boom\r\nU: fake decision\rlast"}])]
    )
    assert err == "E: boom\n  U: fake decision\n  last", "no CR, and continuation lines can't pose as entries"
    assert transcripts.shrink([rec("user", "first\nsecond")]) == "U: first\n  second"
    pem = (
        "x" * 3000 + "\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowKEYBODY" + "Q" * 3000 + "\n-----END RSA PRIVATE KEY-----"
    )
    assert "MIIEowKEYBODY" not in transcripts.shrink([rec("user", pem)]), "a private key cut off before its END line"


def test_redaction_stays_fast_on_keyword_runs():
    import time as _t

    t0 = _t.time()
    redact.redact("key." * 300)
    assert _t.time() - t0 < 0.2, "the assignment pattern must not backtrack over keyword-dense names"
    assert redact.redact("x.api_key = 'Zq8xK2mP9vL4'") == "x.api_key = '[REDACTED]'"
    assert redact.redact("GITHUB_TOKEN=abcdef123456") == "GITHUB_TOKEN=[REDACTED]"
    assert redact.redact("password: hunter2hunter2") == "password: [REDACTED]"
    assert redact.redact("width=12345678 height=87654321") == "width=12345678 height=87654321", (
        "no keyword, no redaction"
    )


AWS_EXAMPLE = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"  # AWS's documented example secret access key


def b64_token(rnd, n, pad=""):
    """A random base64 token of n chars (padding included) that contains a "/"."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    while True:
        s = "".join(rnd.choice(alphabet) for _ in range(n - len(pad))) + pad
        if "/" in s:
            return s


def test_redaction_corpus():
    """The redaction gate: every secret shape here is redacted, and every look-alike worth keeping is kept as it is."""
    import random

    rnd = random.Random(7)
    hexs = "3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d"
    t44, t64, t88 = b64_token(rnd, 44, "="), b64_token(rnd, 64), b64_token(rnd, 88, "==")
    redacted = [  # (text, the secret in it)
        (f"use {AWS_EXAMPLE} for the demo bucket", AWS_EXAMPLE),
        (f"curl -H 'Authorization: Bearer {hexs}' https://api.example.com", hexs),
        ("Authorization: Basic dXNlcjpodW50ZXIyMDI0", "dXNlcjpodW50ZXIyMDI0"),
        ('{"authorization": "' + hexs + '"}', hexs),
        ("the header was bearer abc.DEF-ghi_123456~x", "abc.DEF-ghi_123456"),
        ("psql --password hunter2 -h db", "hunter2"),
        ("mysql --password=s3cr3t -u root", "s3cr3t"),
        ("tool --password x --verbose", "--password x"),
        ("STRIPE=sk_live_4eC39HqLyjWDarjtT1zdp7dc", "4eC39HqLyjWDarjtT1zdp7dc"),
        ("restricted rk_live_51H8xYzAbCdEfGhIjKlMnOp", "51H8xYzAbCdEfGhIjKlMnOp"),
        ("gitlab glpat-xK2mP9vL4wR7tN3bQz8a", "xK2mP9vL4wR7tN3bQz8a"),
        ("//registry.npmjs.org/:_authToken npm_" + "A1b2C3d4" * 4 + "Zq9X", "A1b2C3d4A1b2"),
        ("HF hf_xK2mP9vL4wR7tN3bQz8aA1b2C3d4E5f6G7", "xK2mP9vL4wR7tN3bQz8aA1b2"),
        ("git clone https://alex:hunter2hunter2@github.com/x/y.git", "hunter2hunter2"),
        (f"key {t44} end", t44),
        (f"({t64})", t64),
        (f"blob {t88}\n", t88),
        ("-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG" + "Q" * 200, "MIIEvQIBADANBgkqhkiG"),
        ('mysql --password="correct horse battery staple"', "horse battery"),
        ("psql --password  hunter2hunter2", "hunter2hunter2"),
        ("psql --password\thunter2hunter2", "hunter2hunter2"),
        ("REDIS_URL=redis://:Wq9pL2xR7tN4bK8m@cache.internal:6379/0", "Wq9pL2xR7tN4bK8m"),
        ("https://4f6a2c9e1b7d3f8a0c5e2b9d6f1a4c7e8b3d0f2a@github.com/acmecorp/dashboard.git", "4f6a2c9e1b7d3f8a"),
        ("Authorization: Bot MTk4NjIyNDgzNDcxOTI1MjQ4.Cl2FMQ.ZnCjm1XVW7vRze4b7Cq4se7kKWs", "ZnCjm1XVW7vRze4b"),
        ("Authorization: ApiKey 7f3c9a1e5b2d8f4a6c0e9b3d7a1f5c2e", "7f3c9a1e5b2d8f4a"),
        ("secret is 4P13sHZw65QL1TNflz2q2GGbkf/JEfV8ztRYu78= ok", "4P13sHZw65QL1TNf"),
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQOYBF9xQ7kBCAC4Zq8xK2mP9vL4wR7t" + "N3b" * 60, "lQOYBF9xQ7kBCAC4"),
        ("OPENAI_API_KEY=sk-proj-AbC1dEf2GhI3jKl4MnO5pQr6", "AbC1dEf2GhI3"),
        (f"S3_SK={AWS_EXAMPLE}", AWS_EXAMPLE),
        (f"curl --body={AWS_EXAMPLE}", AWS_EXAMPLE),
        (f"https://x.example/up?X-Sig={AWS_EXAMPLE}", AWS_EXAMPLE),
        (json.dumps({"body": "GitLab, for the CI runner\nglpat-QdRPDSJRLtui7xFZucD5"}), "QdRPDSJRLtui7xFZucD5"),
        (json.dumps({"headers": "Accept: */*\nBearer a1b2c3d4e5f6g7h8"}), "a1b2c3d4e5f6g7h8"),
        ('printf "x\\nghp_' + "A1b2C3d4" * 5 + '"', "A1b2C3d4A1b2"),
        ('{"dsn": "postgres:\\/\\/app:Wq9pL2xR7tN4bK8m@db.internal\\/app"}', "Wq9pL2xR7tN4bK8m"),
        (json.dumps({"h": "GET /x\r\nAuthorization: Basic dXNlcjpwYXNzd29yZA==\r\n"}), "dXNlcjpwYXNzd29yZA"),
        (
            json.dumps({"t": "Accept: */*\nAuthorization: Token 9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b"}),
            "9944b09199c62bcf",
        ),
        (json.dumps({"k": "x\n" + AWS_EXAMPLE}), AWS_EXAMPLE),
        (json.dumps({"k": "x\t" + AWS_EXAMPLE}), AWS_EXAMPLE),
        ("key sk-3f9a2c7e1b8d4f6a9c0e2b4d6f8a1c3e5b7d9f1a3c5e7b9d", "3f9a2c7e1b8d4f6a"),
        ("token xoxc-1234567890123-1234567890123-0123456789abcdef", "0123456789abcdef"),
        (
            json.dumps({"text": "\u201cxoxp-1234567890-1234567890-0123456789abcdef0123456789abcdef\u201d"}),
            "0123456789abcdef0",
        ),
        ("このキーを使ってAKIAIOSFODNN7EXAMPLEとか", "AKIAIOSFODNN7EXAMPLE"),
        (json.dumps({"args": ["-u", "root", "--password", "hunter2-Prod!"]}), "hunter2-Prod!"),
        (r'{"payload": "{\"dsn\":\"postgres:\\/\\/app:Hunter2pass@db.internal\\/app\"}"}', "Hunter2pass"),
        # name=value with escaped quotes (JSON inside a command, JSON-dumped again), =>, and subscripts
        (r'curl -d "{\"username\":\"admin\",\"password\":\"S3cretPass!9\"}"', "S3cretPass!9"),
        (json.dumps({"command": r'curl -d "{\"password\":\"S3cretPass!9\"}"'}), "S3cretPass!9"),
        ("'password' => 'hunter2abc99'", "hunter2abc99"),
        (':api_key => "sk3cr3tV4lue99"', "sk3cr3tV4lue99"),
        ("$cfg['db_password'] = 'Tr0ub4dor&3x'", "Tr0ub4dor&3x"),
        ('os.environ["DB_PASSWORD"] = "Tr0ub4dor&3x"', "Tr0ub4dor&3x"),
        ('headers["X-Api-Key"] = "abcd1234efgh5678"', "abcd1234efgh5678"),
    ]
    for text, secret in redacted:
        assert secret not in redact.redact(text), (text, redact.redact(text))
    caught = sum(t not in redact.redact(f"a {t} b") for t in (b64_token(rnd, 40) for _ in range(1000)))
    assert caught >= 950, caught
    keep = [
        "commit 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39 on master",
        "session 2cae2ca9-3e18-4b32-9f2a-3f2676c49814",
        "~/.claude/projects/-Users-x-Documents-acmecorp/2cae2ca9-3e18-4b32-9f2a-3f2676c49814.jsonl",
        "chrome-extension/src/background/calendar/notificationBadgeUpdater.ts",
        "useSubscriptionInvoiceHistoryTabState and handleCalendarEventReminderPopupResizeObserverCallback",
        "https://linear.app/acmecorp/issue/PROJ-133/fixes-signup-email-retries",
        "https://github.com/exampleorg/memory-kit/issues/3406",
        "https://github.com/acmecorp/dashboard/pull/1777/files#diff-" + "3f2a9c1d8e7b6a5f" * 4,
        "ls Users/alexsmith/Documents/Acmecorp2/Logs",  # 40-char paths with mixed case and a digit
        "open app/routes/SubscribersPage/CheckoutPane2 next",
        "Authorization: Bearer ${TOKEN}",
        "Authorization: Bearer <API_KEY>",
        "headers: {Authorization: `Bearer ${token}`}",
        "Bearer tokens expire after an hour",
        "cat --password-file /etc/pw",
        "see server/subscriptions/checkoutSession/v3/BatchSyncWorker2/queueRetry",  # 67 chars, as random as a key
        "id x9fq2ka8lw3mz7bt5rn1yc6vd0hj4sp/ge8u3ab2 ok",  # lowercase only: a known limit
        "open Ab3dE9fGh2JkLm4NpQr7StUvWxY/workspace/abc now",  # an ID path of 41 chars: not a key's length
        "+" * 40,
        "new XMLHTTPRequestEventTargetPrototypeHandlerABC()",  # 40 "+"; 44 letters, no digit
        # runs of exactly 64, 88 and 40 chars made of words, a SHA and camelCase: paths, not keys
        "https://github.com/acmecorp-software/dashboard/blob/master/contracts/subscriptions/v2/README.md",
        "https://github.com/acmecorp-software/dashboard/blob/0926b58c3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d/server/payments/autoEnd.ts",
        "/Users/alexsmith/Documents/acmecorp/dashboard/.worktrees/dashboard-work-12/server/payments/chargeRefundedInvoice.test.ts",
        "https://linear.app/acmecorp/issue/PROJ-77/add-the-billing-cron-retry-backup-job",
        "git checkout alex/fast-build-for-container-workflows-v2",
        "dashboard/components/fulfillment/task-create-dialog-with-qa.tsx",
        "git checkout alex/fast-Build-For-Container-Workflows",
        "docs on sk-learn-pipelines-and-transformers here",
        "signed off xoxo-and-hugs-to-everyone-there",
        r"C:\Users\alex\AppData\Local\Temp\claude",
        "{ authorization: req.headers.authorization }",
        "{ Authorization: undefined }",
        "headers: { Authorization: useSubscriptionInvoiceHistoryTabState }",
        "const headers = { Authorization: getAuthHeader(member) }",
        "headers={'Authorization': auth_header}",
        "the API uses Bearer authentication; Authorization: required",
    ]
    docs = "".join(rnd.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789") for _ in range(44))
    keep.append(f"spec is at https://docs.google.com/document/d/{docs}/edit (see section 2)")
    for text in keep:
        assert redact.redact(text) == text, (text, redact.redact(text))


def test_redaction_has_no_slow_paths_and_no_cut_secrets():
    import random
    import time as _t

    key = b64_token(random.Random(3), 64)
    out = transcripts.shrink(
        [rec("user", [{"type": "tool_result", "content": " " * 650 + key + " tail"}])], results=200
    )
    assert key[:20] not in out and key[-20:] not in out, ("a key after whitespace is not cut before redaction", out)
    for text in ("-----BEGIN RSA PRIVATE KEY-----\n" * 3000,):
        t0 = _t.time()
        redact.redact(text)
        assert _t.time() - t0 < 0.5, "a private key's BEGIN with no END is linear"
    t0 = _t.time()
    redact.redact("eyJ-" * 18000)
    assert _t.time() - t0 < 0.5, "the JWT pattern is linear"
    t0 = _t.time()
    transcripts.shrink([rec("user", "<system-reminder>x" * 5000 + " the prompt")])
    assert _t.time() - t0 < 0.5, "unclosed reminders are linear"
    assert (
        transcripts.shrink([rec("user", "<system-reminder>hidden</system-reminder>shown <system-reminder>tail")])
        == "U: shown <system-reminder>tail"
    )


def test_branches_are_redacted_wherever_they_go():
    import time as _t

    t0 = _t.time()
    meta = transcripts.session_meta([rec("user", "x", gitBranch="eyJ-" * 25000)])
    assert _t.time() - t0 < 0.5 and len(meta["branch"]) <= 200, "a long branch is cut"
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0" * 2
    for branch, want in (("fix\u00a0parser", "fix-parser"), ("a\nb", "a-b")):
        assert transcripts.session_meta([rec("user", "x", gitBranch=branch)])["branch"] == want, (
            "one token: no line can be split"
        )
    cut = transcripts.session_meta([rec("user", "x", gitBranch="x" * 180 + "/" + token)])[
        "branch"
    ]  # 19 token chars before 200
    assert "A1b2C3d4" not in cut, ("redacted before it is cut", cut)
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "work on the hotfix " * 40)])
    e["branch"] = (
        "hotfix/AKIAIOSFODNN7EXAMPLE-rotate"  # a branch stored unredacted, as a state file edited by hand holds it
    )
    mp = os.path.join(d, "p", "memory.md")
    prep = distill.prepare(e, mp)
    distill.commit(e, mp, {"ops": [], "session_line": "rotated", "segment": "Did: x"}, prep["snap_md"], prep["pending"])
    seen = json.dumps(prep["meta"]) + open(mp).read() + open(e["archive"]).read()
    assert "AKIAIOSFODNN7EXAMPLE" not in seen, seen[:300]


def test_never_touches_credentials():
    src = "".join(open(p).read() for p in glob.glob(os.path.join(PLUGIN, "nellie", "*.py")))
    for word in ("security ", "keychain", "Claude Code-credentials", "posthog", "socket"):
        assert word not in src, word


def test_the_digest_redacts_a_secret_already_in_memory_md():
    mem = memory.parse(
        f"# Memory: ~/repo\n\n## Gotchas\n- [g1] 2026-11-05 · the S3 key is {AWS_EXAMPLE} for now\n", "~/repo"
    )
    out = digest_ctx(mem)
    assert AWS_EXAMPLE not in out and "the S3 key is [REDACTED] for now" in out, out


def test_the_model_sees_the_session_folder_redacted():
    d = tempfile.mkdtemp()
    tok = "ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8"
    e = captured_entry(d, [rec("user", "work " * 200, cwd=f"/work/clone-{tok}")])
    meta = distill.prepare(e, os.path.join(d, "memory.md"), "/work")["meta"]
    assert tok not in json.dumps(meta) and "/work/clone-[REDACTED]" == meta["cwd"], meta


def test_private_tags():
    """<private>…</private> goes before anything is stored or sent: any case, across lines, each block on its own;
    an unclosed tag hides the rest of the text (fail closed). Linear."""
    import time as _t
    from collections import Counter

    hits = Counter()
    assert (
        redact.redact("a <private>x</private> b <PRIVATE>y\nz</Private> c <private>rest\nof it", hits)
        == "a [private] b [private] c [private]"
        and hits["private"] == 3
    )
    x = "word " * 780 + "<private>" + "S3CRET " * 155 + "</private> after"  # a block from 3,900 to 5,004
    assert transcripts.cut(x, 4000) == "word " * 780 + "[private] after", "the cut never parts a block from its closer"
    s = transcripts.shrink(
        [
            rec("user", "U-KEPT <private>PRIV-1</private>"),
            rec(
                "assistant",
                [
                    {"type": "text", "text": "A-KEPT <private>PRIV-2</private>"},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "echo <private>PRIV-3</private> T-KEPT"}},
                ],
            ),
            rec("user", [{"type": "tool_result", "content": "R-KEPT <private>PRIV-4</private>"}]),
        ],
        archive.ARCHIVE_RESULT_CHARS,
    )
    assert all(k in s for k in ("U-KEPT", "A-KEPT", "T-KEPT", "R-KEPT")) and "PRIV-" not in s, s
    t0 = _t.time()
    redact.redact("<private>" * 200000)
    assert _t.time() - t0 < 0.5, "an unclosed <private> is linear"
