"""For the monitor session: a one-off check (status) and a background watcher (watch).

The hooks inside the main window do the reminding. The monitor is the second pair of eyes: it notices when a
reminder never arrived, was not acted on, or the files were not read after a compaction, and it tells the user
about things a session cannot see about itself. Both commands only read the transcript and the handoff files.
"""
import datetime
import json
import os
import re
import sys
import time

from . import limits, setup, transcript as tr
from .config import Config, norm, read_json, write_text
from .cycle import Cycle
from .hooks import NUDGES, UPDATE_MINUTES, command_line, list_unread, overdue, remind_text
from .resume import stopped_at_limit

SETTLE_MINUTES = 5  # after a compaction, give the session this long to read its files
INTERVAL = 15  # seconds between two looks
GRACE = 60  # seconds a problem has to last: the hooks inside the session go first
SCHEDULE_MINUTES = 75  # the scheduled task runs every 30 minutes
LONG = {"en": (900, 9_000), "zh": (350, 3_000)}  # characters: one row of the index table, one status section
STAMP = "%m-%d %H:%M"


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


def read_cycle(cfg, window, path):
    cycle = Cycle(cfg.state / "monitor" / f"{path.stem}.json", path, window)
    cycle.data["size"] = limits.hook_state(cfg, path.stem).get("size") or cycle["size"]
    cycle.advance(limits.needed(cfg, window, cycle))
    cycle.save()
    return cycle


def session_problems(cfg, window, cycle):
    """[(code, action)] about the session itself. The watcher wakes the monitor for these."""
    out = []
    point = limits.point_of(cfg, cycle)
    sent = cycle["sent"]

    def send(text):
        monitor = next((w.title for w in cfg.windows(window.task) if w.role == "monitor"), "monitor")
        return f"SEND this message to the main window:\n<<<\n{text}\n{window.message('monitor_note', monitor=monitor)}\n>>>"

    unread = cycle.unread(cycle.need()) if cycle.has_to_read and cycle["usage"] else []
    if unread:
        nudges = [moment for key, moment in sent.items() if key.startswith("reread")]
        if len(nudges) > NUDGES:
            out.append(("unread", f"TELL_USER the main window was reminded {len(nudges)} times and has still not read these lines of its handoff files:\n{list_unread(unread)}"))
        else:
            waited = min([cycle.minutes_since(moment) for moment in nudges] + ([cycle.minutes_since(cycle["boundary"])] if cycle["boundary"] else []), default=SETTLE_MINUTES)
            reading = "must" in cycle["recent"] and (cycle.minutes_since(cycle["called"]) or 0) < SETTLE_MINUTES
            if waited >= SETTLE_MINUTES and not reading:
                out.append(("unread", send(window.message("reread", n=len(nudges) + 1, files=list_unread(unread)))))
            return out  # nothing else matters before it has read them

    due = limits.due_reminder(cfg, cycle, point)
    if due:
        out.append(("reminder-missing", send(remind_text(cfg, window, cycle, point, due))))
    late = None if due else overdue(cycle)
    if late and cycle.minutes_since(sent[late]) >= UPDATE_MINUTES:
        nudged = sent.get(f"late-{late}")
        if not nudged:
            out.append(("not-updated", send(window.message("late", key=late, index=window.index))))
        elif cycle.minutes_since(nudged) >= UPDATE_MINUTES:
            out.append(("still-not-updated", "TELL_USER the main window was reminded twice and still has not updated its handoff files; what is not in them is lost at the next compaction."))
    return out


def file_problems(cfg, window, cycle):
    """[(key, size, text)] about the handoff files and settings."""
    out = []
    row_limit, status_limit = LONG[window.language]
    if window.missing:
        out.append(("missing", len(window.missing), "these handoff files are missing or empty: " + ", ".join(str(p) for p in window.missing) + ". Look for a copy before anyone writes new ones"))
    index = window.index.read_text(encoding="utf-8-sig", errors="replace") if window.index not in window.missing else ""
    rows = sorted(((len(line), line.split("|")[1].strip()[:40]) for line in index.splitlines() if line.startswith("|") and len(line) > row_limit), reverse=True)
    if rows:
        names = ", ".join(f"\"{name}\" ({size})" for size, name in rows[:5])
        out.append(("rows", sum(size for size, _ in rows), f"{len(rows)} table rows in {window.index.name} are over {row_limit} characters; details belong in the file of that task: {names}"))
    long = sorted(((len(status_section(p)), p.name) for p in window.task_files), reverse=True)
    long = [(size, name) for size, name in long if size > status_limit]
    if long:
        names = ", ".join(f"{name} ({size})" for size, name in long[:5])
        out.append(("status", sum(size for size, _ in long), f"{len(long)} task files have a status section over {status_limit} characters, probably because a log has started to pile up there. The longest: {names}"))
    point = limits.point_of(cfg, cycle)
    left = limits.required(cfg, window, point)[1]
    if left:
        names = ", ".join(f"{p.name} (~{cost // 1000}K tokens)" for p, cost in left)
        out.append(("crowded", sum(c for _, c in left), f"too long to be read in full after every compaction, so only their beginning is asked for: {names}. They should be split or condensed"))
    if cycle["trigger"] == "auto" and (cycle["before"] or point) < point * 0.8:
        out.append(("early", 1, f"the last compaction ran at {cycle['before']:,} tokens although about {point:,} was expected. Either the session was left alone for an hour (idle compaction), or this model has its own auto-compact window: check it with /autocompact"))
    return out


def status_section(path):
    """The first second-level section of a task file."""
    parts = re.split(r"(?m)^## [^\n]*\n", path.read_text(encoding="utf-8-sig", errors="replace"))
    return parts[1] if len(parts) > 1 else ""


def compare_sizes(window, store):
    """Files that must not shrink by accident, or grow without the user deciding so."""
    out, sizes = [], store.setdefault("sizes", {})
    for path in window.must_read:
        size, before = path.stat().st_size, sizes.get(norm(path))
        if before and size < before * 0.7:
            out.append(f"{path.name} shrank from {before // 1024} KB to {size // 1024} KB. Fine if it was condensed on purpose; otherwise it may be damaged: check the encoding and the headings")
        if before and path == window.rules and size > before:
            out.append(f"{path.name} grew by {size - before} bytes. Only the user adds rules: check that every new one is really the user's")
        sizes[norm(path)] = size
    return out


def status(cfg, window):
    say, actions = [], []
    now = datetime.datetime.now().astimezone()
    path = tr.current(window, tr.transcripts_dir(cfg))
    if not path:
        print(f"No transcript found for \"{window.title or window.sessions}\" in {tr.transcripts_dir(cfg)}")
        print("ACTION: TELL_USER the main window cannot be found. If it was renamed or replaced, run in it: bind --role main")
        return
    cycle = read_cycle(cfg, window, path)
    point = limits.point_of(cfg, cycle)
    lines = ", ".join(f"{tokens // 1000}K" for _, tokens in limits.reminders(cfg, cycle, point))
    spoke, title = tr.last_talk(path), tr.title_of(path)
    say.append(f"{now:{STAMP}}  session {path.stem}  \"{title}\"" + (f"  last active {spoke:{STAMP}}" if spoke else ""))
    if title and not window.title_matches(title):
        actions.append(f"TELL_USER the main window is now called \"{title}\", but it is registered as \"{window.title}\", and after a restart it would not be recognised. Run in it: bind --role main")
    state, _, note = stopped_at_limit(path, now)
    if state != "ok":
        actions.append(f"TELL_USER the main window has stopped: {note}")
    say.append(f"context: {(cycle['usage'] or 0) // 1000}K tokens ({cycle['model'] or 'no reply yet'}); full near {point // 1000}K; reminders at {lines}" + ("" if limits.compacts_by_itself(cfg) else "; auto-compaction is switched off"))
    if cycle["boundary"]:
        say.append(f"last compaction: {local(cycle['boundary'])} ({cycle['trigger']}, at {(cycle['before'] or 0) // 1000}K), {cycle.minutes_since(cycle['boundary']):.0f} min ago")
    else:
        say.append("no compaction in this session yet" + ("; it took over from another session" if cycle["takeover"] else ""))
    if cycle["before_setup"]:
        say.append("  that was before the relay was set up, so what was read then is not checked")
    elif cycle.has_to_read:
        unread = cycle.unread(cycle.need())
        say.append("  handoff files not read yet:\n" + list_unread(unread) if unread else "  handoff files read in full: yes")
    elif cycle["boundary"] or cycle["takeover"]:
        say.append("  handoff files read in full since then: yes")
    for key, moment in cycle["sent"].items():
        done = f"; handoff files changed afterwards: {'yes' if key in cycle['updated'] else 'no'}" if key.startswith(("remind", "idle", "late")) else ""
        say.append(f"sent this round: {key} at {local(moment)}{done}")
    if (cycle["previous"] or {}).get("reminded") and cycle["previous"]["updated"] is False:
        say.append("previous round: reminded, but the handoff files were not changed before the compaction")

    actions += [text for _, text in session_problems(cfg, window, cycle)]
    store_path = cfg.state / f"told-{window.task}.json"
    store = read_json(store_path, {})
    told = store.setdefault("told", {})
    for key, size, text in file_problems(cfg, window, cycle):  # an action once, and again when it got a fifth worse
        if size > told.get(key, 0) * 1.2:
            told[key] = size
            actions.append(f"TELL_USER {text}")
        else:
            say.append(f"reported before: {text}")
    actions += [f"TELL_USER {text}" for text in compare_sizes(window, store)]
    write_text(store_path, dump(store))

    problem = setup.hooks_problem(cfg)
    if problem:
        actions.append(f"REPAIR {problem}; run: install")
    if any(w.role == "monitor" for w in cfg.windows(window.task)):
        running = time.time() - read_json(watch_store(cfg, window), {}).get("beat", 0) < 90
        say.append(f"watcher: {'running' if running else 'not running'}")
        if not running:
            actions.append("START the watcher in the background: watch")
    if cfg.data.get("scheduled"):
        last_run = cfg.state / "resume_last.txt"
        since = last_run.stat().st_mtime if last_run.exists() else cfg.data["scheduled"].get("since", 0)
        age = (time.time() - since) / 60
        say.append(f"scheduled resume: ran {age:.0f} min ago: {last_run.read_text(encoding='utf-8').strip()}" if last_run.exists() else "scheduled resume: has not run yet")
        if age > SCHEDULE_MINUTES:
            actions.append("TELL_USER the scheduled task that resumes work after a usage limit has not run for over an hour; check it with: schedule status")
    print("\n".join(say))
    for action in actions:
        print("ACTION:", action)
    if not actions:
        print("OK")


def local(moment):
    return datetime.datetime.fromisoformat(moment).astimezone().strftime(STAMP) if moment else "?"


def watch_store(cfg, window):
    return cfg.state / f"watch-{window.task}.json"


def starter():
    """A function that tells whether the Claude Code process that started this program is still there.

    When the monitor session is closed, the watcher lives on: it would look as if somebody were watching."""
    pid = int(os.environ.get("CLAUDE_PID") or os.getppid())
    if sys.platform != "win32":
        def running():
            try:
                os.kill(pid, 0)  # signal 0 only asks
            except ProcessLookupError:
                return False
            except PermissionError:
                pass
            return True
        return running
    import ctypes
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE: enough to see whether it has ended
    return lambda: not handle or kernel.WaitForSingleObject(handle, 0) != 0


def watch(cfg, window, wake_after=0, hours=24):
    """Run in the background. Exits, and thereby wakes the monitor session, only when there is something to do."""
    store, me, started = watch_store(cfg, window), f"{os.getpid()}-{time.time()}", time.time()
    owner = store.with_suffix(".owner")  # a file of its own, written once by each watcher: the last one to come stays
    write_text(owner, me)
    kept = read_json(store, {})
    reported, first_seen, session = kept.get("reported", []), {}, kept.get("session")
    wanted = starter()

    def leave(event, text):
        if event != "REPLACED":
            write_text(store, dump({"beat": 0, "session": session, "reported": reported}))
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} EVENT={event} {text}")
        if event != "REPLACED":
            print(f"NEXT: run `{command_line()} status --task {window.task}`, follow its ACTION lines, then start `watch` again.")
        sys.stdout.flush()

    while True:
        cfg = Config(cfg.root)  # the task may have got another main window in the meantime
        window = cfg.window(window.task)
        path = tr.current(window, tr.transcripts_dir(cfg))
        moved = path and session and session != path.stem
        session = path.stem if path else session
        cycle = read_cycle(cfg, window, path) if path else None
        problems = {f"{session}/{cycle['boundary']}/{code}/{len(cycle['sent'])}" for code, _ in session_problems(cfg, window, cycle)} if path else set()
        first_seen = {key: first_seen.get(key, time.time()) for key in problems}
        fresh = [k for k, seen in first_seen.items() if k not in reported and time.time() - seen >= GRACE]
        if owner.read_text(encoding="utf-8") != me:
            return leave("REPLACED", "a newer watcher took over; nothing to do")
        if not wanted():
            return leave("CLOSED", "the session that started this watcher is gone")
        if moved:
            return leave("SWITCHED", f"the main window continues in another session: {session}")
        if fresh:
            reported = [*reported, *fresh][-50:]
            return leave("ATTENTION", ", ".join(k.split("/")[2] for k in fresh))
        if wake_after and time.time() - started >= wake_after:
            return leave("WAKE", "the time you asked for is up")
        if time.time() - started >= hours * 3600:
            return leave("TIMEOUT", "nothing happened for a long time")
        write_text(store, dump({"beat": int(time.time()), "session": session, "reported": reported}))
        time.sleep(INTERVAL)
