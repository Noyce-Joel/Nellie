"""The PreToolUse hook: which reads of memory it approves."""

import json
import os
import time

from harness import T, env, nellie, run_hook


def test_allow_approves_only_reads_inside_memory():
    """No setup step. The PreToolUse hook approves a Read inside ~/.nellie, or a Bash command that can
    only read there; anything else gets no answer, so Claude Code's own rules decide."""
    home = os.path.join(T, "home-allow")
    mem, outside = os.path.join(home, ".nellie"), os.path.join(T, "outside-allow")
    os.makedirs(os.path.join(mem, "projects"))
    os.makedirs(outside)
    os.symlink(outside, os.path.join(mem, "link"))
    os.makedirs(os.path.join(mem, "projects", "k", "x", "y"))  # a link deeper into the store: cd walks .. as typed
    os.symlink(os.path.join(mem, "projects", "k", "x", "y"), os.path.join(mem, "deep"))
    e = env(home=home)
    ask = lambda tool, **ti: nellie(
        "allow", json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": ti}), e, cwd=home
    )
    yes = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "nellie: reads only inside ~/.nellie",
        }
    }
    for f in (os.path.join(mem, "status.json"), mem, "~/.nellie/projects/k/memory.md", mem + "/projects/../x"):
        assert json.loads(ask("Read", file_path=f) or "null") == yes, f
    for f in (
        os.path.join(outside, "x"),
        os.path.join(mem, "link", "x"),
        mem + "/../outside-allow/x",
        mem + "-other/x",
        "~",
        mem + "/pro*",
        ".nellie/x",
    ):
        assert ask("Read", file_path=f) == "", f
    for cmd in (
        "grep -rn digest ~/.nellie/projects",
        f"grep -rl digest {mem}/projects | head -2",
        "grep -i 'two words' ~/.nellie/projects/k/memory.md",
        "find ~/.nellie/projects -name '*.md'",
        "ls -la ~/.nellie/projects",
        "cat ~/.nellie/projects/k/memory.md | wc -l",
        "tail -n 20 ~/.nellie/nellie.log",
        "grep -c x ~/.nellie/ledger.tsv | head -n 1 | tail -1",
        # how agents search: an alternation in quotes, stderr silenced, a glob in the last part of a path
        "grep 'a|b' ~/.nellie",
        'grep -rniE "x|y" --include=*.md ~/.nellie/projects/ | head -40',
        "grep -rn x ~/.nellie/projects 2>/dev/null",
        "grep -rln x ~/.nellie/projects 2>/dev/null | head -5",
        "grep -n x ~/.nellie/projects/k/sessions/*.md",
        "ls ~/.nellie/projects/*",
        # agents chain searches with ; or && and an echo separator: every part must read memory, or be a plain echo
        "grep -rni 'importer' ~/.nellie/projects/k/ 2>/dev/null | head -40; ls ~/.nellie/projects/k/topics 2>/dev/null",
        "grep -rn x ~/.nellie/projects && grep -rn y ~/.nellie/projects",
        "grep -rn x ~/.nellie/projects | head -30; echo ---; grep -rn y ~/.nellie/projects",
        # in quotes the shell acts on nothing but $ and ` (and \ in "…"): grep's \| and a quoted ; are plain text
        'grep -ril "focus pane\\|sources" ~/.nellie/projects/k/memory.md',
        "grep -rn 'a;b' ~/.nellie/projects",
        "grep -rn 'a\\|b' ~/.nellie/projects",
        "grep -rn 'a*' ~/.nellie/projects",
        "find ~/.nellie/projects -name '*.md'",
        # 2>&1 only joins errors to the output (a live run's refused search)
        "grep -ni 'billing job' ~/.nellie/projects/k/memory.md | head -30; ls ~/.nellie/projects/k/topics/ 2>&1 | head",
        # the digest's own lead command, and how agents narrow a search: cut, and cd into memory
        "grep -rni --include='*.md' 'x' ~/.nellie/projects/k/memory.md ~/.nellie/projects/k/topics/",
        "grep -ni 'review' ~/.nellie/projects/k/topics/x.md | cut -c1-400 | head -40",
        "grep -rniI --exclude=recall.json -i 'a\\|b' ~/.nellie/projects/ | cut -c1-400 | head -30",
        "grep -n x ~/.nellie/projects/k/memory.md | cut -c 1-200",
        "cd ~/.nellie/projects/ && grep -rniE 'a.?b' --include=*.md . | cut -c1-400 | head -20",
        "cd ~/.nellie/projects && cat k/memory.md; grep -rli 'deploy' . | head",
        "cd ~/.nellie/projects && head -60 k/a.md k/b.md",
        "cd ~/.nellie/projects && grep -n x 2026-11-16-*.md",
        "cd ~/.nellie/projects && grep -rn x",
        "cd ~/.nellie/projects && grep -rn x ..",
        "cd ~/.nellie/projects && grep -n x k/*.md",
        "cd ~/.nellie/projects && find . -name '*.md'",
        "cd ~/.nellie/projects && find -s k -name x",
        "find -x ~/.nellie -name x",
    ):
        assert json.loads(ask("Bash", command=cmd) or "null") == yes, cmd
    for cmd in (  # a list is approved only when every part is
        "grep x ~/.nellie; cat .env",
        "ls; grep x ~/.nellie",
        "echo ---",
        "echo ---; echo x",
        "; grep x ~/.nellie",
        "grep x ~/.nellie;",
        "grep x ~/.nellie;; ls",
        "grep x ~/.nellie; ; grep y ~/.nellie",
        "echo $(id); grep x ~/.nellie",
        "echo `id`; grep x ~/.nellie",
        "echo x > ~/.nellie/y; grep x ~/.nellie",
        "grep x ~/.nellie &&& ls",
        "grep 'x' ~/.nellie; grep 'y' /etc/hosts",
        'grep "$(id)" ~/.nellie/x',
        'grep "`id`" ~/.nellie/x',
        'grep "a\\$b" ~/.nellie/x',
        "grep 'a' ~/.nellie/x '; cat /etc/hosts",
        "grep \"a' ~/.nellie/x; cat /etc/hosts",
        # quotes of one kind inside the other must not hide a substitution, and echo must not glob
        'grep "\'" ~/.nellie/$(id) ~/.nellie/"\'"',
        'grep "\'" ~/.nellie/`id` ~/.nellie/"\'"',
        "grep '\"' ~/.nellie/$(id) ~/.nellie/'\"'",
        "cat ~/.nellie/a; echo ~/*",
        "cat ~/.nellie/a; echo /etc/*",
        "cat ~/.nellie/a; echo ~",
        # an unquoted glob that isn't a checked path is expanded in the cwd: grep's pattern, a count, find's expression
        "grep .* ~/.nellie/a",
        "grep -h .e* ~/.nellie/a",
        "grep * ~/.nellie/a",
        "grep -i [a-z]* ~/.nellie/a",
        "head -n * ~/.nellie/a",
        "find ~/.nellie -name * -newer x",
        # cut only filters the pipe; cd only into an existing folder inside memory, given absolutely, and only first
        "grep x ~/.nellie | cut -c1-4 /etc/hosts",
        "grep x ~/.nellie | cut -c 1-4 notes.txt",
        "grep x ~/.nellie | cut -d: -f1",
        "cd ~/.nellie/projects && cat ../../.ssh/id_rsa",
        "cd ~/.nellie && cat ../x",
        "cd ~/.nellie && grep -rn x ..",
        "cd ~/.nellie/nope; cat x",
        "cd /etc && cat hosts",
        "cd ~/.nellie/link && cat x",
        "cd .nellie && cat x",
        "cd ~/.nellie/projects && cat .*",
        "cd ~/.nellie/projects && grep x ../*",
        "cd ~/.nellie/projects && rm x",
        "cd ~/.nellie/projects && cd /etc && cat hosts",
        "cat ~/.nellie/x; cd ~/.nellie/projects",
        "cd ~/.nellie/projects && cat $(id)",
        "cd '~/.nellie/projects' && cat x",
        "cd ~/.nellie/* && cat x",
        "cd ~/.nellie/projects",
        # cd's traps: other whitespace, .. through a symlink, find's options, globs that expand to - names, ;
        "cd\n~/.nellie/projects; cat .ssh/id_rsa",
        "cd\t~/.nellie/projects && cat x",
        "cd\x0b~/.nellie/projects && cat x",
        "cd ~/.nellie/projects &&\tcat x",
        "cd ~/.nellie/projects/../projects && cat x",
        "cd ~/.nellie/deep/../../.. && cat x",
        "cd ~/.nellie && find -s -x .. -name id_rsa",
        "find -x .. ~/.nellie -name x",
        "find -f .. ~/.nellie -name x",
        "find ~/.nellie -f .. -name x",
        "cd ~/.nellie/projects && find -f .. -name x",
        "cd ~/.nellie/projects && find *",
        "cd ~/.nellie/projects && grep x -*",
        "cd ~/.nellie/projects && grep x *.md",
        "cd ~/.nellie/projects; cat k/memory.md",
        "cd ~/.nellie/projects ; cat k/memory.md",
        "cd  ~/.nellie/projects && cat k/memory.md",
    ):
        assert ask("Bash", command=cmd) == "", cmd
    for cmd in (
        "cat ~/.nellie/x; rm -rf ~",
        "cat ~/.nellie/x && rm ~/.nellie/y",
        "cat ~/.nellie/x || ls /etc",
        "cat ~/.nellie/x & cat /etc/hosts",
        "cat ~/.nellie/x > ~/.nellie/y",
        "cat < /etc/hosts ~/.nellie/x",
        "cat ~/.nellie/x | tee ~/.nellie/y",
        "grep -l x ~/.nellie/p | xargs rm",
        "cat ~/.nellie/x | sh",
        "find ~/.nellie -delete",
        "find ~/.nellie -exec rm {} +",
        "find ~/.nellie -name x -fprint ~/.nellie/out",
        "cat ~/.nellie/{x,../.ssh/id_rsa}",
        "cat $(echo ~/.ssh/id_rsa) ~/.nellie/x",
        "cat `echo /etc/hosts` ~/.nellie/x",
        "cat ~/.nellie/x\nrm -rf ~",
        "cat ~/.nellie/x \\; ls",
        "( cat ~/.nellie/x )",
        "cat ~/.nellie/x /etc/hosts",
        "cat ~/.nellie/link/x",
        "cat ~/.nellie/../.ssh/id_rsa",
        "cat ~/.nellie-other/x",
        "cat ~/.nellie/*/../../.ssh/id_rsa",
        "cat ~other/.nellie/x",
        "grep -f /etc/hosts x ~/.nellie",
        "grep --file=/etc/hosts x ~/.nellie",
        "grep x ~/.nellie | head ~/.ssh/id_rsa",
        "grep x ~/.nellie | head -n 5 /etc/hosts",
        "grep x ~/.nellie | head notes.txt",
        "sed -n 1p ~/.nellie/x",
        "rg x ~/.nellie",
        "/usr/bin/grep x ~/.nellie",
        "FOO=1 grep x ~/.nellie",
        "grep x",
        "cat ~/.nellie/*/x",
        "cat ~/.nellie/p/*/../../y",
        "cat ~/.nellie/p/*/..",
        "grep 'a' ~/.nellie || ls",
        'grep "$(id)" ~/.nellie',
        "grep x ~/.nellie 2>/tmp/e",
        "grep x ~/.nellie 2>/dev/nullx",
        "grep x ~/.nellie 2>&1x",
        "grep x ~/.nellie 2>&2",
        "grep x ~/.nellie 1>&2",
        "grep x ~/.nellie 2>&1 > ~/.nellie/y",
        "grep x ~/.nellie 2>&1 & ls /etc",
        "grep x ~/.nellie/../* ",
        "cat ~/.nellie/link/*",
        "cat /etc/* ~/.nellie/x",
        "grep 'a ~/.nellie",
        "grep x ~/.nellie | head 2>/dev/null | sh",
        "grep x ~/.nellie |",
        "| grep x ~/.nellie",
        "",
        "cat .nellie/x",
        "cat ../.nellie/x ~/.nellie/y",
        # a bare word is a file too: the session's folder, its parent, or a file an option hides
        "cat .env ~/.nellie/x",
        "head -50 notes.txt ~/.nellie/x",
        "grep -r word .. ~/.nellie",
        "ls .. ~/.nellie",
        "find ~/.nellie .. -name x",
        "grep -efoo .env ~/.nellie",
        "grep --regexp=foo .env ~/.nellie",
        "grep -f .env ~/.nellie/x",
        "cat -- -x ~/.nellie/y",
        "wc --files0-from=list ~/.nellie/x",
        "grep x ~/.nellie | head 5",
        # each with only one thing wrong, every path inside memory
        "cat ~/.nellie/x; rm ~/.nellie/y",
        "cat ~/.nellie/x\nrm ~/.nellie/y",
        "cat ~/.nellie/$X/id_rsa",
        "cat ~/.nellie/`pwd`",
        "cat < ~/.nellie/x",
        "cat ~/.nellie/x (y)",
        "cat ~/.nellie/x\rrm ~/.nellie/y",
        "cat ~/.nellie/a\\ b",
    ):
        assert ask("Bash", command=cmd) == "", cmd
    for ev in (
        "not json",
        "{}",
        '{"tool_name": "Bash", "tool_input": {}}',
        '{"tool_name": "Read", "tool_input": {"file_path": 3}}',
        json.dumps({"tool_name": "Edit", "tool_input": {"file_path": mem + "/x", "command": "ls ~/.nellie"}}),
    ):
        assert nellie("allow", ev, e, cwd=home) == "", ev
    out = run_hook(
        "allow",
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls ~/.nellie"}},
        e,
        cwd=home,
        wait=False,
    )
    assert json.loads(out or "null") == yes, ("hook.sh prints the answer", out)
    time.sleep(1)
    assert "state.v2.json" not in os.listdir(mem), "a permission check starts no job"


def test_excluded_memory_reads_are_left_to_the_host():
    home, private, public = (os.path.realpath(os.path.join(T, x)) for x in ("allow-scope", "private", "public"))
    mem = os.path.join(home, ".nellie")
    os.makedirs(mem)
    with open(os.path.join(mem, "paths.tsv"), "w") as f:
        f.write(f"{private}\tprivate\n{public}\tpublic\n")
    e = env(home=home, exclude_paths=private)
    for read in ("private/memory.md", "public/memory.md", ""):
        ev = {"tool_name": "Read", "tool_input": {"file_path": f"~/.nellie/projects/{read}"}}
        assert bool(nellie("allow", json.dumps(ev), e, cwd=home)) == read.startswith("public/"), read


def test_generated_search_quotes_a_literal_folder_and_leaves_tilde_expandable():
    from harness import drive

    out = drive(r"""
        import subprocess
        name = "Alex's App $(no_substitution) & tools"
        folder = os.path.join(nellie.config.M, "projects", name)
        mp = os.path.join(folder, "memory.md")
        nellie.disk.atomic_write(mp, "# Memory: literal-folder\n")
        os.makedirs(os.path.join(folder, "topics"))
        lead = nellie.digest.render(nellie.memory.empty("r"), mp, 1500)["hookSpecificOutput"]["additionalContext"]
        cmd = lead.split("run ", 1)[1].split(" topics/", 1)[0].replace("<term>", "literal-folder") + " topics/"
        assert cmd.startswith("cd ~/"), cmd
        got = subprocess.run(["/bin/sh", "-c", cmd], cwd=W, capture_output=True, text=True)
        assert got.returncode == 0 and "literal-folder" in got.stdout and not got.stderr, (cmd, got)
        def permits(shell):
            ev = {"tool_name": "Bash", "tool_input": {"command": shell}}
            return bool(subprocess.run(["/usr/bin/python3", "-I", os.path.dirname(nellie.__file__), "allow"],
                cwd=W, input=json.dumps(ev), capture_output=True, text=True).stdout)
        print(json.dumps([permits(c) for c in (cmd, cmd.replace("$(no_substitution)", "'$(no_substitution)'"),
            cmd.replace("cd ~/", "cd '~/"), cmd.replace("topics/", "../../../outside"), cmd + "; touch x")]))
    """)
    assert out == [True, False, False, False, False], out
