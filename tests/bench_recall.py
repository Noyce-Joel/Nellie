"""Offline medians in milliseconds. Run /usr/bin/python3 -I -B tests/bench_recall.py [checkout] [trials]."""

import hashlib
import json
import os
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def git_index(size):
    """A v2 Git index. No working files or Git installation needed."""
    data = bytearray(struct.pack(">4sII", b"DIRC", 2, size))
    for path in sorted(f"src/module_{i}.py".encode() for i in range(size)):
        entry = bytes(60) + struct.pack(">H", len(path)) + path
        data.extend(entry + bytes(8 - len(entry) % 8))
    return data + hashlib.sha1(data).digest()


def main(home):
    checkout = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    plugin = checkout / "nellie"
    sys.path.insert(0, str(plugin))
    os.environ.clear()
    os.environ.update(
        HOME=str(home), PATH="/usr/bin:/bin", NELLIE_INCLUDE_PATHS=str(home), CLAUDE_PLUGIN_OPTION_MODEL="none"
    )
    from nellie import config, projects, recall

    root = home / "repo"
    (root / ".git").mkdir(parents=True)
    project = Path(projects.project_dir(str(root)))
    (project / "topics").mkdir(parents=True)
    facts = [
        dict(id=f"d{i}", date="2026-01-01", type="decision", text=f"Update module_{i}.py for TEST-{1000 + i}.")
        for i in range(200)
    ]
    for i in range(0, len(facts), 40):
        (project / "topics" / f"area-{i}.md").write_text(
            "## Decisions\n" + "".join("- [{id}] {date} · {text}\n".format(**f) for f in facts[i : i + 40])
        )

    print(f"200 facts, {trials} trials after warmup. Median ms for recall.build and capture --sync")
    for size in (1000, 10000, 20000):
        (root / ".git" / "index").write_bytes(git_index(size))
        builds, captures = [], []
        for i in range(trials + 1):
            start = time.perf_counter()
            recall.build(str(project), str(root), facts)
            builds.append(1000 * (time.perf_counter() - start))
            assert len((project / "recall.tsv").read_text().splitlines()) == len(facts)

            sid = f"{size:05d}{i:03d}"
            log = home / f"{sid}.jsonl"
            turn = dict(type="user", sessionId=sid, cwd=str(root), message=dict(content="Please finish this task."))
            log.write_text(json.dumps(turn) + "\n")
            event = dict(session_id=sid, transcript_path=str(log), cwd=str(root), hook_event_name="SessionEnd")
            start = time.perf_counter()
            subprocess.run(
                [sys.executable, "-I", "-B", str(plugin / "nellie" / "__main__.py"), "capture", "--sync"],
                input=json.dumps(event).encode(),
                cwd=root,
                check=True,
            )
            captures.append(1000 * (time.perf_counter() - start))
            saved = json.loads(Path(config.STATE2).read_bytes())["sessions"][str(log)]
            assert saved["cap_offset"] == log.stat().st_size and saved["conv_len"] > 0
        print(
            f"{size:5} files  {statistics.median(builds[1:]):8.1f}  {statistics.median(captures[1:]):8.1f}", flush=True
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        main(Path(directory).resolve())
