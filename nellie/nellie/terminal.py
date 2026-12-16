"""Human views for the local CLI. Only loaded on a terminal, never on the hooks' output path."""

import os
import re
import shutil
import time
import unicodedata

from nellie import digest, memory

BOLD, DIM, ACCENT, WARN, GOOD, BAD = "1", "2", "36", "33", "32", "31"


def _clean(value):
    # Filenames, errors and memory lines are data. Only our own styling can control the terminal.
    return "".join(c if c.isprintable() else " " for c in str(value))


def _cells(c):
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def _width(text):
    return sum(map(_cells, text))


def _wrap(text, width):
    """Wrap on spaces where possible, splitting even a long path without dropping its tail."""
    text = _clean(text)
    while text:
        used = 0
        for i, c in enumerate(text):
            used += _cells(c)
            if used > width:
                cut = text.rfind(" ", 1, i + 1)
                cut = cut if cut > 0 else max(i, 1)
                yield text[:cut].rstrip()
                text = text[cut:].lstrip()
                break
        else:
            yield text
            break


class View:
    def __init__(self):
        # Python 3.9 can return zero for a pseudo-terminal before its first resize.
        self.width = min(shutil.get_terminal_size().columns or 80, 112) - 2
        self.color = not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"

    def paint(self, text, style):
        return f"\033[{style}m{text}\033[0m" if self.color and style and text else text

    def line(self, value, style="", indent=2):
        for row in _wrap(value, self.width - indent):
            print(" " * indent + self.paint(row, style))

    def heading(self, title, detail=""):
        detail = _clean(detail)
        print()
        lead = self.paint("Nellie", "1;33") + self.paint("  /  ", DIM) + self.paint(title, BOLD)
        room = self.width - 2 - len("Nellie  /  ") - len(title)
        if room < 0:
            self.line("Nellie / " + title, BOLD)
        else:
            if detail and _width(detail) + 8 <= room:
                lead += self.paint("  " + "─" * (room - _width(detail) - 4) + "  ", DIM) + detail
                detail = ""
            elif room > 5:
                lead += self.paint("  " + "─" * (room - 2), DIM)
            print("  " + lead)
        if detail:
            self.line(detail)
        print()

    def section(self, title):
        print()
        self.line(title, BOLD)

    def field(self, label, value, style=ACCENT, size=16):
        """Keep a common left edge for values, stacking in a narrow pane."""
        label = _clean(label)
        if (size > 7 and self.width < size + 24) or _width(label) + 1 > size:
            if label:
                self.line(label, style)
            self.line(value, indent=4)
            return
        for row in _wrap(value, self.width - size - 2):
            print("  " + self.paint(label, style) + " " * (size - _width(label)) + row)
            label = ""

    def message(self, title, text):
        self.heading(title)
        self.line(text)

    def adoption(self, path, *, root=None, reason=None):
        self.field("Adopted" if root else "Skipped", memory.home(path), GOOD if root else WARN)
        self.field("", memory.home(root) if root else reason)

    def projects(self, rows, root):
        if not rows:
            return self.message("Projects", "No projects yet. Start a session in a project to add it here.")
        states = {"live": GOOD, "orphan": WARN, "ignored": DIM}
        counts = [f"{n} {s}" for s in states if (n := sum(row[0] == s for row in rows))]
        self.heading("Projects", "  ·  ".join(counts))
        # Put the current checkout first without registering unknown folders in paths.tsv.
        rows.sort(key=lambda r: (root not in r[3], list(states).index(r[0]), -r[1], r[2]))
        # The two numeric/status columns move below the folder on narrow terminals.
        compact = self.width < 52
        room = self.width - (4 if compact else 24)
        if not compact:
            self.line("  " + "Folder".ljust(room) + "  Sessions   State", DIM)
        for state, count, key, paths in rows:
            here = root in paths
            mark = self.paint("› ", "1;33") if here else "  "
            folder, *others = [memory.home(p) for p in sorted(paths, key=lambda p: p != root)] or ["(folder unknown)"]
            # The usual live key just repeats the path. Keep other keys, especially for orphaned stores.
            extra = "" if state == "live" and any(p.lstrip("/").replace("/", "-") == key for p in paths) else key
            if extra and _width(folder + "  ·  key " + extra) <= room:
                folder += "  ·  key " + extra
                extra = ""
            lines = list(_wrap(folder, room))
            for i, row in enumerate(lines):
                suffix = ""
                if i == len(lines) - 1 and not compact:
                    suffix = " " * (room - _width(row)) + f"  {count:8,}   " + self.paint(state, states[state])
                print("  " + (mark if not i else "  ") + self.paint(row, BOLD if here else "") + suffix)
            for clone in others:
                self.line("↳ " + clone, indent=6)
            if extra:
                self.field("key", extra, DIM, size=7)
            if compact:
                self.line(f"{state}  ·  {count:,} session{'s' if count != 1 else ''}", indent=4)
                print()
        if not compact:
            print()
        self.line("nellie projects --plain  ·  All memory keys and full paths", DIM)

    def doctor(self, verdict, fields, issues):
        self.heading("Doctor", verdict)
        for label, value in fields:
            self.field(label, value, size=18)
        if issues:
            self.section("Next steps")
            for issue in issues:
                self.field("•", issue, WARN, size=2)

    def status(self, data):
        calls, cap = data["calls_today"], data["daily_call_cap"]
        until = data["paused_until"]
        skipped = sum(map(len, data["skipped"].values()))
        self.heading("Status", f"{len(data['failing'])} failing  ·  {skipped} skipped")
        self.field("Calls today", f"{calls:,} / {cap:,}", WARN if calls >= cap else ACCENT)
        self.field("Pending", f"{data['pending_chars']:,} characters")
        self.field("Profile", "nellie profile  ·  Optional background for both clients")
        if "backlog" in data:
            self.field("Backlog", f"{data['backlog']} session{'s' if data['backlog'] != 1 else ''}")
        if until and until > time.time():
            self.field("Paused until", time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(until)), WARN)
        if data.get("note"):
            self.field("Note", data["note"], WARN)
        self.section("History")
        for name, label in (("last_success", "Last success"), ("last_error", "Last error")):
            stamp, value = data.get(name + "_at"), data.get(name)
            if stamp:
                self.field(label, stamp[:19].replace("T", " ") + " UTC")
            if value or not stamp:
                self.field("" if stamp else label, memory.home(value) if value else "None recorded")
        if data["failing"]:
            self.section("Failing sessions")
            for path, error in data["failing"].items():
                self.line(memory.home(path), BOLD)
                self.line(error, BAD, 4)
        if data["skipped"]:
            self.section("Skipped text")
            for path, spans in data["skipped"].items():
                self.line(memory.home(path), BOLD)
                for start, end, error in spans:
                    self.field(f"{start}–{end}", error, WARN)

    def summary(self, block):
        """Use only the lines kept in the handoff. The digest never reads the extra evidence."""
        title, *lines = block.split("\n")
        scope, _, ref = title.removeprefix("Resume · ").rpartition(" · nellie why ")
        self.line(scope or title, BOLD)
        print()
        for line in lines:
            label, sep, text = line.partition(" · ")
            if not sep:
                self.line(line, DIM)
            else:
                label = (
                    label.replace("Decision note", "Decision")
                    .replace("Proposed next", "Next")
                    .replace("Test output", "Tests")
                )
                self.field(label, text, WARN if label == "Since capture" else ACCENT, 18)
        return ref

    def handoff(self, item, tree, archive, caution):
        self.heading("Handoff", item["ref"])
        self.summary(item["block"])
        print()
        self.field("Checkout", tree, DIM, 18)
        self.field("Archive", archive, DIM, 18)
        self.line(caution, DIM)
        self.section("Evidence")

    def source(self, number, role, text):
        roles = {"U": "User", "A": "Agent", "T": "Tool", "R": "Result", "E": "Error"}
        self.field(f"L{number}  {roles.get(role, role)}", text, BAD if role == "E" else ACCENT, 18)

    def digest(self, text):
        self.heading("Digest")
        # A session gets the entire search guide. Here, keep its folder and let the facts lead.
        folder, first = "", True
        for block in text.split("\n\n"):
            title, *rows = block.split("\n")
            if not rows and title.startswith("Nellie's memory of this repo: ") and " (memory.md," in title:
                folder = title.partition(": ")[2].partition(" (memory.md,")[0]
                continue
            if not first:
                print()
            first = False
            if title.startswith("Resume · "):
                ref = self.summary(block)
                if ref:
                    self.line("nellie why " + ref, DIM)
                continue
            heading = {
                digest.RECENT: "Decisions and gotchas",
                digest.AGENT: "Open work for the agent",
                digest.PROFILE_HEADING: "About you",
            }.get(title, title)
            if title.startswith("Rules from your user."):
                heading = "Rules"
            if title.startswith("The user's to-dos: "):
                heading = title.replace("The user's to-dos: ", "Your to-dos  ·  ").removesuffix(
                    " (theirs to do, not yours)"
                )
            self.line(heading, BOLD if rows else "")
            for row in rows:
                self.digest_row(title, row)
        if folder:
            if not first:
                print()
            self.line(folder, DIM)
            self.line("nellie show --plain  ·  Full digest with search instructions", DIM)

    def digest_row(self, title, row):
        if not row.startswith("- "):
            return self.line(row, WARN if row.startswith("(+") else DIM)
        fact = row[2:]
        if title == digest.SESSIONS and ": " in fact:
            session, _, summary = fact.partition(": ")
            self.line(session, ACCENT)
            self.line(summary, indent=4)
        elif age := re.search(r" \((\d+d)\)$", fact):
            self.field(age[1], fact[: age.start()], size=7)
        else:
            self.field("•", fact, size=2)

    def help(self, usage):
        self.heading("Commands")
        first, *commands = usage.splitlines()
        self.line(first)
        print()
        for row in commands:
            cmd, description = row.strip().split(None, 1)
            self.field(cmd, description, size=12)
        self.section("Output")
        self.field("--plain", "Original output, also used for pipes and files", size=12)
        self.field("--json", "JSON for nellie status and doctor", size=12)
