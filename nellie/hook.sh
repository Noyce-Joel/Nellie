#!/bin/sh
# Nellie hooks. Check current settings in Python before returning any project context. Only `start`, `allow`, `edit` and
# `prompt` print anything.
#   start: print this repo's ready-made digest (inject.json), written again first if you edited a memory file since;
#          then start the background job (catch-up, distill)
#   stop:  start a background capture of the turn that just ended into the session's archive (no model call)
#   end:   capture the session's tail now, inside the hook, before Claude Code exits and the app can delete the
#          transcript; then start the background job (distill)
#   allow: PreToolUse on Read (only for files in ~/.nellie): approve reads that stay there (no job)
#   bash:  PreToolUse on every Bash call: a rule you wrote with `ask:`/`deny:` (gates.tsv) asks or denies first; else,
#          for a call that names ~/.nellie, allow's read approval. No gates.tsv anywhere: no Python, no lookup
#   edit:  PreToolUse on Edit|Write|MultiEdit: the facts recall.tsv lists for that file, once per file and fact a
#          session (file matching in sh, Python only on a hit)
#   prompt: UserPromptSubmit: the facts sharing the prompt's rare identifiers (recall.py), once per fact a session
# hooks.json adds `|| true`: under dash a missing or broken script exits 2, and a Stop hook exiting 2 continues the turn.
[ -n "$NELLIE_CHILD" ] && exit 0          # Nellie's own `claude -p` child: do nothing
umask 077
M="$HOME/.nellie"
case $0 in */*) D=${0%/*} ;; *) D=. ;; esac
mkdir -p "$M" 2>/dev/null || exit 0
[ "$1" = --key ] || input=$(cat)         # an async list's stdin would be /dev/null, so read it here

gated=  # a Bash call needs this project's gates only if some folder has a gates.tsv (a glob: no fork)
if [ "$1" = bash ]; then
  for x in "$M/gates.tsv" "$M"/projects/*/gates.tsv; do [ -s "$x" ] && { gated=1; break; }; done
  [ -n "$gated" ] || case $input in *.nellie*) ;; *) exit 0 ;; esac  # no gate, not about memory: nothing to do
fi
case $1$gated in start|--key|edit|prompt|bash1)
  # Repo = git common dir's root (worktrees map to their main repo); outside git, the cwd. No git spawn.
  d=$(pwd -P)  # recall: the session's project (Claude Code's CLAUDE_PROJECT_DIR), wherever the agent has cd'd to
  case $1 in edit|prompt|bash) [ -n "$CLAUDE_PROJECT_DIR" ] && d=$(cd "$CLAUDE_PROJECT_DIR" 2>/dev/null && pwd -P) ;; esac
  root=$d; here=$d
  while [ "$d" != "/" ]; do
    if [ -d "$d/.git" ]; then root=$d; break; fi
    if [ -f "$d/.git" ]; then
      IFS= read -r line < "$d/.git"; line=${line%[[:cntrl:]]}; g=${line#gitdir: }  # a CRLF file too, as git reads it
      case $g in /*) ;; *) g=$d/$g;; esac
      # no git dir (its repo moved), a submodule or a --separate-git-dir repo (no commondir): the folder holding .git
      [ -d "$g" ] && [ -f "$g/commondir" ] || { root=$d; break; }
      IFS= read -r c < "$g/commondir"; c=${c%[[:cntrl:]]}; case $c in /*) g=$c;; *) g=$g/$c;; esac
      g=$(cd "$g" 2>/dev/null && pwd -P) || break; root=${g%/.git}; break
    fi
    d=${d%/*}; [ -z "$d" ] && d=/
  done
  # The project folder is looked up, not built from the path: a second clone of a repo shares its memory
  # (projects.project_dir writes paths.tsv: "<folder><tab><project folder>" a line). sh builtins, no fork.
  lookup() {
    key=
    if [ -f "$M/paths.tsv" ]; then
      while IFS='	' read -r p k; do
        [ "$p" = "$root" ] && [ -n "$k" ] || continue
        case "$p:$k" in /:-[0-9]*) continue ;; esac  # legacy numbered folders for /
        key=$k; break
      done < "$M/paths.tsv"
    else key=$(printf %s "${root#/}" | tr / -)  # an older store before its first job: the name it had then
    fi
    p="$M/projects/$key"; f="$p/inject.json"
  }
  lookup
  [ "$1" = --key ] && { printf '%s\n%s\n' "$root" "$key"; exit 0; } ;;
esac

# Start Python only if it can run: on a Mac without the developer tools, /usr/bin/python3 offers to install them,
# a dialog that would come back after every turn. Builtin tests; xcode-select runs only off the standard paths.
why=
if [ -x /usr/bin/xcode-select ]; then
  if ! [ -x /Library/Developer/CommandLineTools/usr/bin/python3 ] && ! [ -x /Applications/Xcode.app/Contents/Developer/usr/bin/python3 ]; then
    dev=; [ -f "$M/.py-dev" ] && IFS= read -r dev < "$M/.py-dev"
    if [ -z "$dev" ] || ! [ -x "$dev/usr/bin/python3" ]; then
      dev=$(/usr/bin/xcode-select -p 2>/dev/null) && printf '%s\n' "$dev" > "$M/.py-dev"
    fi
    [ -n "$dev" ] && [ -x "$dev/usr/bin/python3" ] ||
      why='install the Xcode command line tools (run xcode-select --install); Nellie needs their python3'
  fi
elif ! [ -x /usr/bin/python3 ]; then
  why='install Python 3.9 or later as /usr/bin/python3'
fi
# prompt, gate and allow: the interpreter itself, not the /usr/bin shim, with no site and with compiled stdlib kept in .pyc:
# Apple's Python ships no .pyc, so `import json` compiles json and re again every run (~35 ms) without it
pyf=/usr/bin/python3
for x in "$dev" /Library/Developer/CommandLineTools /Applications/Xcode.app/Contents/Developer; do
  [ -n "$x" ] && [ -x "$x/usr/bin/python3" ] && { pyf=$x/usr/bin/python3; break; }
done

if [ "$1" = edit ]; then
  # recall.tsv: "<path suffix><tab><fact id><tab><JSON-escaped line>", written with the digest. The edited file's
  # path, relative to this folder or the repo, ends with a suffix: its lines, up to 3. A field of the JSON payload is
  # read with parameter expansion, spaced or not ("k":"v" or "k": "v"); a path with a quote in it matches nothing.
  t="$M/projects/$key/recall.tsv"; [ -n "$key" ] && [ -s "$t" ] || exit 0
  field() { v=${input#*\"$1\":}; [ "$v" = "$input" ] && v= ; v=${v# }; v=${v#\"}; v=${v%%\"*}; }
  field session_id; sid=$v; field file_path; fp=$v
  case $sid in ''|*[!A-Za-z0-9_-]*) exit 0 ;; esac
  case $fp in "$here"/*) rel=${fp#"$here"/} ;; "$root"/*) rel=${fp#"$root"/} ;; *) exit 0 ;; esac
  # and its path in the nearest repo below the project, for a key made in another clone or worktree of that repo
  top=${fp%/*}; while [ -n "$top" ] && [ "$top" != "$here" ] && ! [ -e "$top/.git" ]; do top=${top%/*}; done
  in=; [ -n "$top" ] && [ "$top" != "$here" ] && in=${fp#"$top"/}
  s="$M/recall/$sid"; seen=" "
  if [ -f "$s" ]; then while IFS= read -r x; do seen="$seen$x "; done < "$s"; fi
  case $seen in *" f:$rel "*) exit 0 ;; esac
  out=; ids=; n=0
  while IFS='	' read -r k id line; do
    case "/$rel" in */"$k") ;; *) [ -n "$in" ] && case "/$k" in */"$in") ;; *) false ;; esac || continue ;; esac
    case "$seen$ids " in *" $id "*) continue ;; esac
    out="$out\\n$line"; ids="$ids $id"; n=$((n + 1)); [ $n -lt 3 ] || break
  done < "$t"
  [ -n "$out" ] && [ -z "$why" ] && [ ! "$D/nellie/recall.py" -nt "$t" ] || exit 0
  printf '%s' "$input" | "$pyf" -I -S -X pycache_prefix="$M/.pyc" "$D/nellie/__main__.py" edit "$key" 2>>"$M/nellie.log" || exit 0
  mkdir -p "$M/recall" && { printf 'f:%s\n' "$rel"; printf '%s\n' $ids; } >> "$s"
  printf '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "%s%s"}}\n' \
    'Notes from past sessions that name this file (Nellie). Check them before you edit it:' "$out"
  exit 0
fi

if [ "$1" = start ] && [ -z "$why" ]; then
  # A memory file saved after the digest was written: you edited it. Or a newer Nellie (digest.py): its wording. Make the edit stick and write the digest again
  # first (nellie show --render: 2 s at most, no model call). find, not
  # [ -nt ]: sh compares whole seconds, and an edit can follow a digest within one.
  # A folder paths.tsv doesn't list may be a second clone of a known repo: the same run
  # matches it (a new, temp or excluded folder costs that run at each start until a session registers it).
  s=$f; [ -f "$s" ] || s="$M/inject.global.json"
  # SessionEnd may have saved the tail just before this start, with its background job still to run.
  if [ -z "$key" ] || [ -f "$p/.needs-render" ] || { [ -f "$s" ] && [ -n "$(find "$M/rules.md" "$M/profile.md" "$p/rules.md" "$p/memory.md" "$p/topics" "$D/nellie/digest.py" "$D/nellie/recall.py" -newer "$s" 2>/dev/null)" ]; }; then
    /usr/bin/python3 -I "$D/nellie/__main__.py" show --render >/dev/null 2>>"$M/nellie.log" </dev/null
    [ -n "$key" ] || lookup
  fi
  # A pending render that timed out leaves its marker for a retry. Never serve the stale digest in that case.
  # No project digest (a temp folder, or a new one before its first): the rules and profile every folder gets
  if [ ! -f "$p/.needs-render" ]; then
    printf '%s' "$input" | "$pyf" -I -S -X pycache_prefix="$M/.pyc" "$D/nellie/__main__.py" start "$key" 2>>"$M/nellie.log"
  fi
elif [ "$1" = start ]; then  # without Python we cannot verify that the cached digest is still allowed
  printf '{"systemMessage": "nellie: memory is not being updated; %s."}\n' "$why"
fi

if [ "$1" = bash ]; then
  # gates.tsv: "<ask|deny><tab><words><tab><reason>", this project's (global rules too) or, with no project
  # digest, the global one. Python (recall.gate) only when every word of a gate is somewhere in the payload.
  # ponytail: a word with a quote or backslash in it is JSON-escaped in the payload, so its gate never fires
  g="$M/projects/$key/gates.tsv"; [ -n "$key" ] && [ -f "$f" ] || g="$M/gates.tsv"
  if [ -n "$gated" ] && [ -s "$g" ] && [ -z "$why" ]; then
    hit=; set -f
    while IFS='	' read -r d w r; do
      hit=1; for x in $w; do case $input in *"$x"*) ;; *) hit=; break ;; esac; done; [ -n "$hit" ] && break
    done < "$g"; set +f
    if [ -n "$hit" ]; then
      out=$(printf '%s' "$input" | "$pyf" -I -S -X pycache_prefix="$M/.pyc" "$D/nellie/__main__.py" gate "$g" 2>>"$M/nellie.log")
      [ -n "$out" ] && { printf '%s\n' "$out"; exit 0; }  # a gate wins over the read approval
    fi
  fi
  case $input in *.nellie*) ;; *) exit 0 ;; esac
  set -- allow
fi
[ -z "$why" ] || exit 0

# Every pipe is redirected, so Claude Code sees this hook finish at once (a 70 KB Stop payload held them ~1 s).
# The package's __main__.py, run as a file: running the folder loads runpy and importlib first, 15 ms on every hook.
py() { printf '%s' "$input" | /usr/bin/python3 -I "$D/nellie/__main__.py" "$@"; }
case $1 in
  allow) printf '%s' "$input" | "$pyf" -I -S -X pycache_prefix="$M/.pyc" "$D/nellie/__main__.py" allow 2>>"$M/nellie.log"; exit 0 ;;
  prompt)
    [ -n "$key" ] && printf '%s' "$input" | "$pyf" -I -S -X pycache_prefix="$M/.pyc" "$D/nellie/__main__.py" recall "$key" 2>>"$M/nellie.log"
    exit 0 ;;
  stop) ( py capture ) >>"$M/nellie.log" 2>&1 </dev/null & exit 0 ;;
  end) py capture --sync >>"$M/nellie.log" 2>&1 </dev/null ;;
esac
( py hook ) >>"$M/nellie.log" 2>&1 </dev/null &
exit 0
