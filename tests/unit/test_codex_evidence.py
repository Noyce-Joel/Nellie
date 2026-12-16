"""Only an unambiguous command and its own output can support test evidence."""

import json

from nellie import archive, evidence

HEADER = "Script completed Wall time 0.1 seconds Output: "
CALL = """text(await tools.exec_command({cmd:'pytest tests/test_api.py'}))"""
RAW = """const r = await tools.exec_command({cmd:"npm test"}); text(r.output)"""
RESULT = '{"chunk_id":"a02ac3","wall_time_seconds":0.000009791,"exit_code":1,"original_token_count":10,"output":"1 failed, 2 passed\\n"}'


def _check(script, value):
    rows = [[2, "T", "exec " + script], [1, "R", value]]
    return [test[2:] for test in evidence.checks(rows, ["id", "id"])]


def test_custom_exec_recognizes_only_test_counts_and_process_status():
    assert _check(CALL + "\n", HEADER + RESULT) == [("pytest tests/test_api.py", "1 failed, 2 passed, exit 1")]
    assert _check(RAW, HEADER + "Tests: 1 failed, 3 passed") == [("npm test", "1 failed, 3 passed")]
    assert _check(RAW, "Script completed Output: OK") == []
    assert _check(CALL, '{"exit_code":0,"output":"ok","session_id":null}') == [("pytest tests/test_api.py", "exit 0")]
    script = """const run = await tools.exec_command({
        workdir: '/repo/a', "cmd": `uv run pytest -q`, yield_time_ms: 1000, max_output_tokens: 800,
    })
    text(run);"""
    assert _check(script, HEADER + RESULT) == [("uv run pytest -q", "1 failed, 2 passed, exit 1")]
    assert _check("text((await tools.exec_command({'cmd':'go test ./...'})).output)", HEADER + "2 skipped") == [
        ("go test ./...", "2 skipped")
    ]


def test_clipped_output_cannot_establish_counts():
    long = (HEADER + RESULT.replace("2 passed", "2 passed " + "x" * 100))[: archive.ARCHIVE_RESULT_CHARS]
    assert _check(CALL, long) == [("pytest tests/test_api.py", "exit 1")]
    assert not _check(RAW, (HEADER + "10 passed " + "x" * 200)[: archive.ARCHIVE_RESULT_CHARS])
    assert not _check(RAW, HEADER + "Warning: truncated output (original token count: 1000) 10 passed")
    assert _check(CALL, HEADER + '{"exit_code":1,"output":"Warning: truncated output 2 passed"}') == [
        ("pytest tests/test_api.py", "exit 1")
    ]
    assert not _check(CALL, HEADER + RESULT[:-1])
    assert not _check(CALL.ljust(200), HEADER + RESULT)


def test_dynamic_ambiguous_or_unrelated_scripts_are_ignored():
    for script in (
        "// " + CALL,
        "if (false) " + CALL,
        CALL + "; " + CALL,
        RAW + '; text("99 passed")',
        RAW.replace("r.output", "other.output"),
        RAW.replace("r.output", '"99 passed"'),
        RAW.replace("r.output", 'r.output + "99 passed"'),
        RAW.replace('"npm test"', "cmd"),
        RAW.replace('"npm test"', "`npm test ${target}`"),
        RAW.replace('"npm test"', '"npm " + "test"'),
        RAW.replace("npm test", "pytest && echo 99 passed"),
        RAW.replace("npm test", "pytest; true"),
        RAW.replace("npm test", "pytest | cat"),
        RAW.replace("npm test", "pytest $ARGS"),
        RAW.replace("npm test", "cat tests/test_api.py"),
        RAW.replace("cmd:", 'cmd:"ls", "cmd":'),
        RAW.replace("cmd:", "...opts, cmd:"),
        RAW.replace("cmd:", "workdir: dir, cmd:"),
        RAW.replace("cmd:", 'shell: "/repo/fake", cmd:'),
    ):
        assert not _check(script, HEADER + RESULT), script
        assert not _check(script, HEADER + "99 passed"), script


def test_async_incomplete_or_malformed_results_are_ignored():
    for value in (
        "Script running with cell ID 42 Wall time 0.2 seconds Output: 99 passed",
        "Script failed Output: 99 passed",
        "Script completed Wall time 0.1 seconds",
        HEADER + '{"session_id":123,"output":"1 failed"}',
        HEADER + '{"exit_code":0,"session_id":123,"output":"1 failed"}',
        HEADER + '{"exit_code":false,"output":"1 failed"}',
        HEADER + '{"exit_code":1,"exit_code":0,"output":"1 failed"}',
        HEADER + '{"exit_code":1,"output":["1 failed"]}',
        HEADER + '{"message":"1 failed"}',
        HEADER + '["1 failed"]',
    ):
        assert not _check(CALL, value), value
    assert not _check(RAW, HEADER + "Process running with session ID 123 Output: 1 failed")


def test_calls_are_paired_by_id_and_retries_by_command_and_directory():
    tool = [5, "T", "exec " + CALL]
    other = [4, "T", "exec " + CALL.replace("{cmd", "{workdir:'lib',cmd")]
    result = [3, "R", HEADER + RESULT]
    assert not evidence.checks([tool, result], ["a", "b"])
    assert not evidence.checks([tool, result], ["", ""])
    assert not evidence.checks([tool, result, result], ["a"] * 3)
    assert not evidence.checks([tool, other, result], ["a"] * 3)
    green = [1, "R", HEADER + json.dumps({"exit_code": 0, "output": "3 passed"})]
    checks = evidence.checks([tool, other, result, green, tool, green], ["a", "b", "a", "b", "c", "c"])
    assert checks == [
        (other, green, "pytest tests/test_api.py", "3 passed, exit 0"),
        (tool, green, "pytest tests/test_api.py", "3 passed, exit 0"),
    ], checks


def test_latest_invocation_supersedes_even_a_late_success_or_an_unresolved_retry():
    older = [100, "T", "exec " + CALL]
    newer = [80, "T", "exec " + CALL]
    failure = [50, "R", HEADER + RESULT]
    success = [20, "R", HEADER + '{"exit_code":0,"output":"3 passed"}']
    checks = evidence.checks([older, newer, failure, success], ["a", "b", "b", "a"])
    assert checks == [(newer, failure, "pytest tests/test_api.py", "1 failed, 2 passed, exit 1")], checks
    for key in ("b", "", "a"):
        assert not evidence.checks([older, success, newer], ["a", "a", key])
    assert not evidence.checks([older, success, newer, failure, success], ["a", "a", "b", "b", "b"])
    assert not evidence.checks([older, success, newer, [10, "R", "Script running"]], ["a", "a", "b", "b"])
    direct = [10, "T", 'exec_command {"cmd":"pytest tests/test_api.py"}']
    assert not evidence.checks([older, success, direct], ["a", "a", "b"])


def test_stdout_counts_must_look_like_a_current_summary_and_keep_failures_visible():
    pytest = RAW.replace("npm test", "pytest")
    for old in (
        "previous run: 17 passed. ERROR: cannot open test file",
        "previous run: 17 passed",
        "previous run = 17 passed",
        "17 passed yesterday",
        "Tests: 17 passed. ERROR: cannot open test file",
    ):
        assert not _check(pytest, HEADER + old), old
    assert _check(pytest, HEADER + ".. [100%] 2 passed in 0.01s") == [("pytest", "2 passed")]
    assert _check(pytest, HEADER + "[100%] 1 failed, 1 warning in 0.02s") == [("pytest", "1 failed")]
    assert _check(pytest, HEADER + "===== 1 failed, 2 passed in 1.05s =====") == [("pytest", "1 failed, 2 passed")]
    assert _check(RAW, HEADER + "Tests: 2 failed, 5 passed, 7 total") == [("npm test", "2 failed, 5 passed")]
    jest = "Test Suites: 1 failed, 1 total Tests: 2 failed, 5 passed, 7 total Snapshots: 0 total Time: 0.2 s"
    assert _check(RAW, HEADER + jest) == [("npm test", "2 failed, 5 passed")]
    assert _check(CALL, HEADER + '{"exit_code":1,"output":"previous run: 17 passed"}') == [
        ("pytest tests/test_api.py", "exit 1")
    ]
    counts = "11 passed, 1 skipped, 2 xfailed, 3 xpassed, 4 failed"
    assert "4 failed" in _check(pytest, HEADER + counts)[0][1]
    assert "4 failed" in evidence.checks([[2, "T", "Bash pytest"], [1, "R", counts]], ["a", "a"])[0][3]
