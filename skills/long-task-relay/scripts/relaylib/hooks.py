"""The hooks. Claude Code runs main() with a JSON object on standard input (setup.py writes the command into the settings).

  PreCompact               what the compaction summary has to contain
  PostCompact              keep a copy of the summary
  SessionStart (compact)   read the handoff files in full before anything else
  PostToolUse, Stop        remind before the context fills up; check that the files really were read

A hook must never get in the way of the session: whatever goes wrong is logged, and the exit code is 0.
"""
import datetime
import json
import os
import sys
import time

from . import limits, transcript as tr
from .config import HOME, Config, find_root, log, norm, read_json, write_text
from .cycle import Cycle, iso, seconds

RECHECK_UNBOUND = 300  # seconds before a session that belongs to no task is looked at again
UPDATE_MINUTES = 10  # this long after the last reminder the handoff files should have changed
IDLE_MINUTES = 60  # how old the handoff files may be when the user is about to leave a long conversation alone
SELF_TEST = "relay hooks work"  # the answer to relay-self-test
NUDGES = 2  # at most this many "you have not read everything" messages per compaction


def main():
    root = None
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        data = json.loads(sys.stdin.read() or "{}")
        root = find_root()
        if root and isinstance(data, dict):
            out = run(Config(root), data)
            if out:
                print(out)
    except Exception as error:
        if root:
            log(root / HOME, f"hook failed: {type(error).__name__}: {error}")


def run(cfg, data):
    event = data.get("hook_event_name")
    if event == "relay-self-test":
        return SELF_TEST
    if data.get("agent_id"):
        return None  # a subagent: it carries the main window's session id, but these files are not its business
    window = bind(cfg, data)
    if not window:
        return None
    if data.get("transcript_path"):
        tr.remember_dir(cfg, data["transcript_path"])
    if event == "PreCompact":
        cfg.log(f"{window.task}/{window.role}: compaction starts ({data.get('trigger')})")
        return window.message("precompact", index=window.index, task_dir=window.task_dir, decisions=window.decisions or window.index)
    if event == "PostCompact":
        return keep_summary(cfg, window, data)
    if event == "SessionStart":
        return after_compaction(cfg, window, data) if data.get("source") == "compact" else None
    if event in ("PostToolUse", "Stop"):
        return guard(cfg, window, data)
    return None


def bind(cfg, data):
    """Which window is this session? Matched by id, then by title, then by the sessions it was forked from."""
    sid, path = data.get("session_id") or "", data.get("transcript_path") or ""
    windows = {f"{w.task}/{w.role}": w for w in cfg.windows()}
    for window in windows.values():
        if sid in window.sessions:
            return window
    if any(sid in window.earlier for window in windows.values()):
        return None  # the task has moved on from this session, whatever its name is
    store = cfg.state / "bindings.json"
    seen = read_json(store, {})
    known = seen.get(sid) if isinstance(seen.get(sid), dict) else {}
    if known.get("window") in windows:
        return windows[known["window"]]
    if known and time.time() - known.get("checked", 0) < RECHECK_UNBOUND:
        return None
    found = None
    if path and os.path.exists(path):
        title = data.get("session_title") or tr.title_of(path)
        found = next((k for k, w in windows.items() if w.title_matches(title)), None)
        if not found and any(w.sessions and not w.title for w in windows.values()):
            older = set(tr.ancestors(path))
            found = next((k for k, w in windows.items() if older & set(w.sessions) and not w.title), None)
    seen[sid] = {"window": found, "checked": int(time.time())}
    write_text(store, json.dumps(dict(list(seen.items())[-200:]), indent=1))
    if found:
        cfg.log(f"{found}: session {sid} recognised")
    return windows.get(found)


def keep_summary(cfg, window, data):
    summary = data.get("compact_summary")
    if summary:
        name = f"{window.task}_{window.role}_{time.strftime('%Y%m%d_%H%M%S')}_{data.get('trigger')}.md"
        write_text(cfg.home / "summaries" / name, f"session {data.get('session_id')}\n\n{summary}\n")


def after_compaction(cfg, window, data):
    path = data.get("transcript_path") or ""
    exists = os.path.exists(path)
    model = data.get("model") or (exists and tr.last_match(path, lambda r: tr.usage_of(r) and r["message"].get("model")))
    size = limits.hook_state(cfg, data.get("session_id")).get("size")
    files, left = limits.required(cfg, window, limits.compact_point(cfg, model, size=size))
    replied = exists and tr.last_match(path, lambda r: tr.when(r) if tr.ends_turn(r) else None)
    parts = [window.message("compacted", plan=limits.plan(files)) if files else window.message("compacted_nothing")]
    if left:
        parts.append(window.message("too_big", files=limits.too_big(left)))
    if window.missing:
        parts.append(window.message("missing", files="\n".join(f"- {p}" for p in window.missing)))
    parts.append(window.message(
        "compacted_then", task_dir=window.task_dir if window.task_files else None,
        command=f'{command_line()} digest --task {window.task} --only user' + (f' --since "{replied:%Y-%m-%d %H:%M}"' if replied else ""),
    ))
    cfg.log(f"{window.task}/{window.role}: compacted, asked to read {len(files)} files" + (f"; missing: {', '.join(p.name for p in window.missing)}" if window.missing else ""))
    for old in (cfg.state / "claims").glob("*"):
        if time.time() - old.stat().st_mtime > 7 * 86400:
            old.unlink()
    return "\n\n".join(parts)


def command_line():
    """How Claude calls the tools, from the project folder."""
    return f"{'python' if sys.platform == 'win32' else 'python3'} {HOME.as_posix()}/skill/scripts/relay.py"


def guard(cfg, window, data):
    path = data.get("transcript_path") or ""
    if data.get("stop_hook_active") or not os.path.exists(path):  # stop_hook_active: it already continues because of us
        return None
    cycle = Cycle(cfg.state / "hooks" / f"{data['session_id']}.json", path, window)
    cycle.data["size"] = (data.get("context_window") or {}).get("context_window_size") or cycle["size"]
    cycle.advance(limits.needed(cfg, window, cycle))
    if data.get("tool_name") == "Read":  # the transcript lags a little, the hook input does not
        cycle.add_read(data.get("tool_response"), {norm(p) for p in window.must_read})
    cycle.data["model"] = data.get("model") or cycle["model"]
    key, text = next_message(cfg, window, cycle, data.get("hook_event_name") == "Stop") or (None, None)
    if key and claim(cfg, data["session_id"], cycle, key):
        cycle.data["sent"][key] = iso(datetime.datetime.now().astimezone())
        cfg.log(f"{window.task}/{window.role}: {key} at {cycle['usage']} tokens")
    else:
        text = None
    try:
        cycle.save()
    except OSError as error:
        cfg.log(f"could not save the state: {error}")  # the next hook reads the same records again
    return text and json.dumps({"hookSpecificOutput": {"hookEventName": data["hook_event_name"], "additionalContext": text}}, ensure_ascii=False)


def next_message(cfg, window, cycle, stopping):
    """The one thing worth saying now, as (key, text), or None."""
    nudges = [moment for key, moment in cycle["sent"].items() if key.startswith("reread")]
    nudged = len(nudges)
    if cycle.has_to_read and nudged < NUDGES:
        missing = cycle.unread(cycle.need())
        # Calls made in one go end one after another; only what was called after the last message shows what it led to.
        heard = not nudges or seconds(cycle["called"] or nudges[-1]) > seconds(nudges[-1])
        if missing and (stopping or (heard and len(cycle["recent"]) >= 3 and "must" not in cycle["recent"])):
            return f"reread-{nudged + 1}", window.message("reread", n=nudged + 1, files=list_unread(missing))
        if missing:
            return None  # let it finish reading before anything else is said
        cycle.data["read_all"] = True
    point = limits.point_of(cfg, cycle)
    due = limits.due_reminder(cfg, cycle, point)
    if due:
        cycle.data["points"][due] = point
        return due, remind_text(cfg, window, cycle, point, due)
    late = overdue(cycle)
    if late and (stopping or cycle.minutes_since(cycle["sent"][late]) >= UPDATE_MINUTES) and f"late-{late}" not in cycle["sent"]:
        return f"late-{late}", window.message("late", key=late, index=window.index)
    if stopping and left_alone_would_hurt(cfg, window, cycle):
        key = f"idle-{sum(k.startswith('idle-') for k in cycle['sent']) + 1}"
        return key, window.message("idle", key=key, usage=f"{cycle['usage'] // 1000}K", index=window.index)
    if window.task_files and cycle["read_all"] and not cycle["opened"] and cycle["worked"] >= 3 and "open-task" not in cycle["sent"]:
        return "open-task", window.message("open_task", task_dir=window.task_dir)
    return None


def list_unread(missing):
    return "\n".join(f"- {path}: " + ", ".join(f"{a}-{b}" for a, b in ranges[:8]) + (", ..." if len(ranges) > 8 else "") + f" (of {total})" for path, ranges, total in missing)


def overdue(cycle):
    """The latest reminder, if it had no effect so far."""
    last = cycle.last_reminder()
    return last if last and last not in cycle["updated"] else None


def left_alone_would_hurt(cfg, window, cycle):
    """At the end of a turn: long enough to be compacted while the user is away, and nothing written down for an hour."""
    threshold = max(limits.tokens_setting(os.environ.get("CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS")) or limits.IDLE, 100_000)
    if (cycle["usage"] or 0) < threshold * 0.9 or not limits.compacts_by_itself(cfg) or limits.setting(cfg, "idleCompaction") is False:
        return False
    last = cycle.last_reminder()
    fresh = max(window.handoff_mtime(), seconds(cycle["sent"][last]) if last else 0)
    return time.time() - fresh > IDLE_MINUTES * 60


def remind_text(cfg, window, cycle, point, key):
    usage, keys = cycle["usage"] or 0, [k for k, _ in limits.reminders(cfg, cycle, point)]
    text = window.message(
        "remind", key=key, usage=f"{usage // 1000}K", point=f"{point // 1000}K", left=f"{max(0, point - usage) // 1000}K",
        index=window.index, decisions=window.decisions or window.index, task_dir=window.task_dir,
    )
    return text + ("\n" + window.message("remind_last") if key == keys[-1] and any(k in cycle["sent"] for k in keys[:-1]) else "")


def claim(cfg, sid, cycle, key):
    """Hooks of parallel tool calls run at the same time; only the first one to claim a message sends it."""
    folder = cfg.state / "claims"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = "".join(c for c in f"{cycle['boundary'] or 'start'}-{cycle['points'].get(key, '')}" if c.isalnum())
    try:
        os.close(os.open(folder / f"{sid}-{stamp}-{key}", os.O_CREAT | os.O_EXCL))
        return True
    except FileExistsError:
        return False
