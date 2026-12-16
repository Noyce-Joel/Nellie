"""Prove the read boundary with synthetic USER and ASSISTANT events. Nothing is stored or run."""

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from nellie import archive, continuation, evidence, interrupted, transcripts


def _cases():
    temp = tempfile.TemporaryDirectory()
    base = Path(temp.name).resolve()
    client = base / ".claude"
    logs, repo = client / "projects/app", base / "app"
    logs.mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / ".git/HEAD").write_text("ref: refs/heads/main\n")
    checkout = evidence.checkout(str(repo))
    now = dt.datetime.now(dt.timezone.utc)
    state = {"sessions": {}}

    def add(sid, age=1, *, directory=logs, root=repo, branch="main", text=None):
        path = directory / (sid + ".jsonl")
        entry = archive.new_entry(sid, "key")
        entry.update(start=str(repo), registered_checkout=list(checkout[:2]))
        state["sessions"][str(path)] = entry
        path.write_text(
            json.dumps(
                dict(
                    type="user",
                    timestamp=(now - dt.timedelta(seconds=age)).isoformat(),
                    message=dict(content=text or sid),
                    cwd=str(root),
                    sessionId=sid,
                    gitBranch=branch,
                )
            )
            + "\n"
        )
        return path, entry

    def latest(*excludes, source="any"):
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(client)):
            return interrupted.latest(state, "key", checkout, {"session_id": "self"}, source, excludes, now.timestamp())

    return temp, add, latest, repo


def test_scope_age_and_ties_precede_extraction():
    temp, add, latest, repo = _cases()
    with temp:
        add("self")
        add("foreign", directory=repo)
        add("old", evidence.WINDOW)
        add("future", -1)
        add("wrong", branch="other")
        _, dismissed = add("dismissed")
        dismissed["handoff"] = {"dismissed": True}
        _, ended = add("ended")
        ended["ended"] = True
        assert latest() is None
        path, _ = add("good")
        assert [r[1:] for r in latest()[2]] == [["U", "good"]]
        assert latest(str(path.parent)) is None
        assert latest(str(repo)) is None and latest(source="codex") is None
        add("tie")
        assert latest().client is None


def test_never_show_a_nested_checkout_or_an_excluded_subdirectory():
    temp, add, latest, repo = _cases()
    with temp:
        nested = repo / "project"
        nested.mkdir()
        add("request", root=nested)
        assert latest()[2][0][2] == "request"
        assert latest(str(nested)) is None
        (nested / ".git").mkdir()
        (nested / ".git/HEAD").write_text("ref: refs/heads/main\n")
        assert latest() is None


def test_unread_text_only_and_aggregate_budget():
    temp, add, latest, _ = _cases()
    with temp:
        path, e = add("prior")
        e["cap_offset"] = path.stat().st_size
        assert latest() is None
        add("one", 2)
        add("two", 1)
        assert latest()[2][0][2] == "two"
        with patch.object(interrupted, "MAX_BYTES", path.stat().st_size + 2):
            try:
                latest()
            except ValueError:
                pass
            else:
                raise AssertionError("unread bytes across both paths exceed the limit")


def test_long_turn_checks_every_sender_but_only_renders_recent_results():
    temp, add, latest, _ = _cases()
    with temp:
        path, _ = add("request", text="Verify the retry fix.")
        request = json.loads(path.read_text())

        def result(i, **kw):
            content = f"unused output {i}"
            if i % 2:  # Codex exec prints a header and the value in separate text blocks.
                content = [dict(type="input_text", text="Script completed"), dict(type="input_text", text=content)]
            block = dict(type="tool_result", tool_use_id=str(i), content=content)
            return dict(request, message=dict(content=[block]), **kw)

        records = [request, result(0, origin=dict(handback=True, handbackReportText="Worker finished."))]
        records.extend(result(i) for i in range(100))
        call = dict(type="tool_use", name="Bash", input=dict(command="pytest -q"), id="check")
        records.append(dict(request, type="assistant", message=dict(content=[call])))
        output = dict(type="tool_result", tool_use_id="check", content="7 passed <private>hidden</private>")
        records.append(dict(request, message=dict(content=[output])))
        # Metadata without an emitted result must not evict a real result.
        records.extend(result(i, isMeta=True, timestamp=None) for i in range(100))
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        turn = latest()
        assert len([r for r in turn.rows if r[1] == "R"]) == evidence.TOOL_WINDOW
        assert turn.rows[0][2] == "Verify the retry fix." and "hidden" not in str(turn.rows)
        assert turn.rows[1][1:] == ["S", "Worker finished."]
        assert evidence.checks(turn.rows, turn.tools)[0][-1] == "7 passed"
        ids = []
        archive_text = transcripts.shrink(path.read_text().splitlines(), archive.ARCHIVE_RESULT_CHARS, tool_ids=ids)
        assert archive_text.count("R: ") == 101 and turn.tools == evidence.tool_keys(ids)
        records[2]["sessionId"] = "foreign"
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        assert latest() is None


def test_private_paths_may_be_hidden_extensionless_or_relative_to_the_active_subdirectory():
    for name in ("private/.env", "private/README", "./private/config", "private/settings.py"):
        temp, add, latest, repo = _cases()
        with temp:
            sub = repo / "component"
            hidden = sub / "private"
            hidden.mkdir(parents=True)
            add("request", root=sub, text="Investigate " + name + ".")
            assert latest() and not latest(str(hidden)), name
            assert not latest(str(hidden / name.rsplit("/", 1)[-1])), name
            assert latest(str(repo / "other")), name


def test_real_interruption_marker_isnt_a_request_and_newlines_survive():
    temp, add, latest, _ = _cases()
    with temp:
        path, _ = add("prior", text="Use the retry key.\nCheck for duplicate invoices.")
        record = json.loads(path.read_text())
        record["message"]["content"] = "[Request interrupted by user for tool use]"
        with path.open("a") as f:
            f.write(json.dumps(record) + "\n")
        turn = latest()
        block = continuation.excerpt(turn.rows, turn.client, turn.at, "live")
        assert "Check for duplicate invoices." in block and "interrupted by user" not in block, block
