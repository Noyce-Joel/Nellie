"""How much a background job may do: its deadline, its calls per run, and back-off after a failure."""

import contextlib
import datetime as dt
import re
import time

from nellie import config, llm, schedule, transcripts

CALLS_PER_RUN = 6
BACKOFF_S = 15 * 60
MAX_FAILS = 3
JOB_TIMEOUT_S = 600
CALL_RESERVE_S = 120  # a call needs >= 120 s left
MAX_PAUSE_S = 4 * 3600
# Model-call failures that say nothing about the text being distilled: pause every call instead of striking the span.
# Our own 90 s timeout isn't one: a span that always times out must be struck, not pause everything forever.
SYSTEMIC = re.compile(
    r"(?i)usage limit|rate.?limit|overloaded|API Error: (?:401|403|429|5\d\d)\b|not logged in|/login|"
    r"invalid api key|connection error|unable to connect|ENOTFOUND|ECONN|ETIMEDOUT|EAI_AGAIN|"
    # codex exec: no or expired login, an outage, or a model your plan doesn't have
    r"unexpected status (?:401|403|429|5\d\d)|stream disconnected|codex login|"
    r"is not supported when using Codex"
)
START = time.time()


def pause(state, now, msg):
    """Pause every model call: 15 min, doubling up to 4 h, or until a usage limit's reset time if that is later."""
    state["backoff_s"] = min(MAX_PAUSE_S, max(BACKOFF_S, state.get("backoff_s", 0) * 2))
    reset = re.search(r"(?i)usage limit reached\|(\d{10})\b", msg)
    state["pause_until"] = max(int(reset.group(1)) if reset else 0, now + state["backoff_s"])


def failed(state, path, ex, prep, status, stage):
    """Record a failure at `stage`: "prepare" (no call yet), "call" (the model call raised), "commit" (a call answered
    but recording it failed) or "done". Only a failed call says anything about the service or the span:
    - the binary can't run, or the error is systemic: pause every call, no strike;
    - otherwise strike the span. 3 different spans failing in a row (an outage nobody recognised) also pause every
      call, so one probe goes per pause, sessions with fewer strikes first. A span is skipped at its third strike
      once some call has succeeded since its first (so the service works), or after a day; its text stays in the
      archive, and the skip ends where the span first failed.
    Anything else is this session's own files: it waits 4 h (or `retry`) with a warning, and nothing is struck."""
    now, e = time.time(), state["sessions"][path]
    if failure(state, e, ex, prep, status, stage):
        e["next_attempt"] = state["pause_until"] + BACKOFF_S  # after the pause, other sessions go first
    elif stage == "call":
        msg = e["last_error"]
        start = prep["distilled"]
        if state.get("last_failed") != [path, start]:  # one span failing again and again is the span, not an outage
            state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
        state["last_failed"] = [path, start]
        if state["consecutive_failures"] >= MAX_FAILS:
            pause(state, now, msg)
        e["fails"] = e.get("fails", 0) + 1
        e["strike_to"] = e.get("strike_to") or start + prep["pending"][1]  # text added later never failed
        e["first_fail_at"] = e.get("first_fail_at") or now
        e["next_attempt"] = now + BACKOFF_S * 2 ** (e["fails"] - 1)
        if e["fails"] >= MAX_FAILS and (
            state.get("last_ok", 0) > e["first_fail_at"] or now - e["first_fail_at"] >= config.DAY_S
        ):
            spans = (
                e["skipped"] if isinstance(e.get("skipped"), list) else []
            )  # ponytail: never retried; still searchable
            e["skipped"] = spans + [[start, e["strike_to"], msg[:120]]]
            e.update(
                distilled=e["strike_to"], fails=0, next_attempt=0, strike_to=None, first_fail_at=None, last_error=None
            )
    else:
        e["next_attempt"] = now + MAX_PAUSE_S


def failure(state, e, ex, prep, status, stage, sid=None):
    """What every failed distill or consolidation records: the error in `e` and status.json, a ledger row if a model
    call ran (stage "call" or "commit"), and a pause of every call if the call failed for a reason that says nothing
    about its input: the binary can't run, or a SYSTEMIC error. Returns True if it paused."""
    # redacted: a helper or gateway may echo one
    e["last_error"] = msg = transcripts.cut(f"{type(ex).__name__}: {ex}", 300)
    status.update(last_error_at=dt.datetime.utcnow().isoformat(), last_error=msg)
    if stage == "commit" or (stage == "call" and not isinstance(ex, OSError)):  # a model call ran: it counts
        with contextlib.suppress(OSError):
            llm.log_call(config.LEDGER, {"sid": sid or e.get("sid")}, {}, prep, 0, 0, "error")
    if stage == "call" and (isinstance(ex, OSError) or SYSTEMIC.search(msg)):
        pause(state, time.time(), msg)
        return True
    return False


def can_call(state, made):
    """A model call may go now: the job has calls and time left, calls aren't paused, and today's cap isn't reached."""
    now = time.time()
    return (
        made < CALLS_PER_RUN
        and state.get("pause_until", 0) <= now <= START + JOB_TIMEOUT_S - CALL_RESERVE_S
        and config.calls_today() < config.opt("daily_call_cap", 80)
    )


def ok(state):
    """A call answered and was committed: the service works, so every pause and back-off ends."""
    state.update(pause_until=0, backoff_s=0, consecutive_failures=0, last_ok=time.time())


def run_failed(k, ex, prep, status, stage):
    """A consolidation (state.consolidated[k]) raised: committed and logged with only the state save
    failed ("done") is a run; any other failure retries the next day, on schedule again after MAX_FAILS; a systemic one
    pauses every call (failure())."""
    with schedule.lock():
        state, now = schedule.load(), time.time()
        st = state.setdefault("consolidated", {}).setdefault(k, {})
        if stage == "done":
            st.update(at=now, last_error=f"{type(ex).__name__}: {ex}"[:300])
        elif not failure(state, st, ex, prep, status, stage, "consolidate:" + k):
            st.update(fails=st.get("fails", 0) + 1, next=now + config.DAY_S)
            if st["fails"] >= MAX_FAILS:  # back to weekly
                st.update(at=now, next=0, fails=0)
        config.save(config.STATE2, state)
