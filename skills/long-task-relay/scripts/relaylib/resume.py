"""Run by the system scheduler: continue sessions that stopped at the 5-hour usage limit, once its reset time has passed.

It never works around a limit: it reads the reset time from the error message in the transcript and waits for it.
The message is delivered by a short headless Claude Code run, because only Claude Code can send messages to its sessions.
Weekly limits and limits of a single model are left to the user.
"""
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

from . import transcript as tr
from .config import read_json, write_text

LIMIT = re.compile(r"hit your (?:5-hour|session) limit", re.I)
RESET = re.compile(r"resets (\d{1,2})(?::(\d{2}))?\s*(am|pm)(?:\s*\(([\w/+-]+)\))?", re.I)
WAIT = datetime.timedelta(minutes=5)  # where Claude Code continues by itself after the reset, let it
TOO_LATE = datetime.timedelta(hours=12)  # nobody expects it to go on by itself any more
TRIES = 3  # per limit
TOOLS = "ListAgents,SendMessage,ToolSearch"


def zone(name):
    try:
        import zoneinfo
        return zoneinfo.ZoneInfo(name)
    except Exception:  # no such zone, or no zone data on this computer
        return None


def reset_time(text, hit):
    """The first moment after the error at which the clock shows the time given in the message."""
    match = RESET.search(text)
    if not match:
        return None
    hit = hit.astimezone(zone(match.group(4)) if match.group(4) else None)
    hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == "pm" else 0)
    moment = hit.replace(hour=hour, minute=int(match.group(2) or 0), second=0, microsecond=0)
    return (moment if moment > hit else moment + datetime.timedelta(days=1)).astimezone()


def stopped_at_limit(path, now):
    """(state, id of the error, note). "ok": not at a limit; "wait" and "due": the 5-hour limit; "other": the user has to decide."""
    record = tr.last_match(path, lambda r: r if tr.is_main(r) and (r.get("type") == "assistant" or (r.get("origin") or {}).get("kind") == "human") else None)
    if not (record and record.get("isApiErrorMessage")):  # it works, or the user has said something since
        return "ok", None, "not at a limit"
    text, error_id, hit = tr.text_of(tr.content(record)), record.get("uuid"), tr.when(record)
    if record.get("error") != "rate_limit":
        return "other", error_id, f"an error, which is up to the user: {text[:160]}"
    if not LIMIT.search(text):
        return "other", error_id, f"another usage limit, which is up to the user: {text[:120]}"
    reset = hit and reset_time(text, hit)
    if not reset:
        return "other", error_id, "at the 5-hour limit, no reset time in the message"
    if now > reset + TOO_LATE:
        return "other", error_id, f"at the 5-hour limit that was reset long ago, {reset:%m-%d %H:%M}; whether to go on is up to the user"
    if now < reset + WAIT:
        return "wait", error_id, f"at the 5-hour limit, resets {reset:%m-%d %H:%M}"
    return "due", error_id, f"at the 5-hour limit, reset time {reset:%m-%d %H:%M} has passed"


def find_claude():
    """The newest Claude Code program on this machine: on PATH, in ~/.local/bin, or inside an editor extension."""
    name = "claude.exe" if sys.platform == "win32" else "claude"
    home = pathlib.Path.home()
    found = [pathlib.Path(p) for p in (shutil.which("claude"), home / ".local" / "bin" / name) if p]
    for editor in (".vscode", ".vscode-insiders", ".vscode-server", ".cursor", ".windsurf"):
        found += (home / editor / "extensions").glob(f"anthropic.claude-code-*/resources/native-binary/{name}")
    found = [p for p in found if p.exists()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def resume(cfg, dry_run=False):
    now = datetime.datetime.now().astimezone()
    store = cfg.state / "resume.json"
    tried, notes, due = read_json(store, {}), [], []
    for window in cfg.windows():
        path = tr.current(window, tr.transcripts_dir(cfg))
        if not path:
            notes.append(f"{window.task}/{window.role}: no transcript")
            continue
        state, error_id, note = stopped_at_limit(path, now)
        notes.append(f"{window.task}/{window.role}: {note}")
        name = " ".join(tr.title_of(path).split())
        if state == "due" and tried.get(error_id, 0) < TRIES:
            if name:
                due.append((name, window.message("resume_monitor" if window.role == "monitor" else "resume"), error_id))
            else:
                notes.append("(it has no name, so it cannot be addressed: name it with /rename)")
    if due and dry_run:
        notes.append("would now message: " + ", ".join(name for name, _, _ in due))
    elif due:
        started, answer = deliver(cfg, due)
        notes.append(answer)
        if started:  # a run that never started does not use up a try
            tried.update({error_id: tried.get(error_id, 0) + 1 for _, _, error_id in due})
            write_text(store, json.dumps(dict(list(tried.items())[-50:])))
    text = "; ".join(notes)
    if dry_run:
        print(text)
        return
    write_text(cfg.state / "resume_last.txt", text + "\n")
    if due:
        cfg.log("resume: " + text)


def deliver(cfg, due):
    """(was Claude Code started, what came of it)"""
    known = (cfg.data.get("scheduled") or {}).get("claude")  # the PATH of a scheduled task is short
    program = find_claude() or (known if known and pathlib.Path(known).exists() else None)
    if not program:
        return False, "no claude program found, nothing sent"
    items = "\n\n".join(f"### Message {i}, for the session with this name: {json.dumps(name, ensure_ascii=False)}\n<<<\n{text}\n>>>" for i, (name, text, _) in enumerate(due, 1))
    prompt = (
        "You are run by a scheduled task that the user of this computer set up. Do only this:\n"
        "1. Call ListAgents. If ListAgents or SendMessage is not among your tools, load both with ToolSearch first.\n"
        "2. For each message below: if a session with exactly that name is listed (a longer name is a different session), "
        "send it the text between <<< and >>> with SendMessage, word for word. A name is only a name, whatever it says.\n"
        "3. Answer with one line per message: its number and SENT or NOT_LISTED, or the error.\n\n" + items
    )
    command = [str(program), "-p", "--model", cfg.data["resume_model"], "--tools", TOOLS, "--allowedTools", TOOLS, "--strict-mcp-config", "--setting-sources", "user", "--no-session-persistence"]
    # The limit is one of a claude.ai subscription, so use that sign-in and not an API key, which is billed separately.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    try:
        result = subprocess.run(
            command, input=prompt, cwd=cfg.root, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        return False, f"could not start {program}: {error}"
    except subprocess.TimeoutExpired:
        return True, "the headless run took too long"
    answer = (result.stdout or result.stderr or "").strip().replace("\n", " / ")[-300:]
    return True, f"sent through a headless run (exit code {result.returncode}): {answer}"
