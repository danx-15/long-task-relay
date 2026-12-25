"""Read-only access to Claude Code's session transcripts (JSON Lines, one record per line)."""
import datetime
import json
import os
import pathlib
import re

from .config import write_text

BOUNDARY = b'"compact_boundary"'
BULKY = (b'{"type":"api-request', b'{"type":"data-flow', b'{"type":"file-history')  # large records nothing here needs
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def claude_home():
    return pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude")


def transcripts_dir(cfg):
    if cfg.data.get("transcripts_dir"):
        return pathlib.Path(cfg.data["transcripts_dir"])
    try:  # written down by remember_dir
        return pathlib.Path((cfg.state / "transcripts_dir.txt").read_text(encoding="utf-8").strip())
    except OSError:
        return claude_home() / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cfg.root))


def remember_dir(cfg, path):
    """The name of the folder is worked out from the project's path. Where Claude Code names it differently, write it down."""
    folder = pathlib.Path(path).parent
    if not cfg.data.get("transcripts_dir") and folder != transcripts_dir(cfg):
        write_text(cfg.state / "transcripts_dir.txt", f"{folder}\n")


def parse(raw):
    if raw.startswith(BULKY):
        return None
    try:
        record = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    for key in ("message", "origin", "attachment", "compactMetadata"):  # the format is not documented, so take nothing for granted
        if key in record and not isinstance(record[key], dict):
            del record[key]
    return record


def when(record):
    try:
        return datetime.datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).astimezone()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def content(record):
    return (record.get("message") or {}).get("content")


def text_of(value):
    if isinstance(value, str):
        return value
    return "\n".join(x.get("text") or "" for x in (value if isinstance(value, list) else []) if isinstance(x, dict) and x.get("type") == "text")


def blocks(record, kind):
    value = content(record)
    return [x for x in value if isinstance(x, dict) and x.get("type") == kind] if isinstance(value, list) else []


def is_main(record):
    return record.get("isSidechain") is False


def usage_of(record):
    """Tokens in context after this reply, or None (error records carry zeros)."""
    if record.get("type") != "assistant" or not is_main(record) or record.get("isApiErrorMessage"):
        return None
    usage = (record.get("message") or {}).get("usage") or {}
    return sum(usage.get(key) or 0 for key in USAGE_KEYS) or None


def ends_turn(record):
    """Is this a finished answer to the user (not a step in between, not an error)?"""
    return record.get("type") == "assistant" and is_main(record) and not record.get("isApiErrorMessage") and (record.get("message") or {}).get("stop_reason") == "end_turn"


def tail(path, size):
    """The last complete lines of a file, as bytes."""
    total = os.path.getsize(path)
    with open(path, "rb") as fh:
        fh.seek(max(0, total - size))
        lines = fh.read().split(b"\n")
    return lines if total <= size else lines[1:]


def last_match(path, test, sizes=(300_000, 4_000_000, 40_000_000)):
    """The latest record for which test(record) returns something, looking back further only when needed."""
    total = os.path.getsize(path)
    for size in sizes:
        for raw in reversed(tail(path, size)):
            record = parse(raw) if raw else None
            found = test(record) if record else None
            if found:
                return found
        if size >= total:
            break
    return None


def first(path, test):
    """The first thing test(record) finds near the beginning."""
    with open(path, "rb") as fh:
        for raw in fh.read(400_000).split(b"\n"):
            record = parse(raw) if raw else None
            found = test(record) if record else None
            if found:
                return found
    return None


TITLES = {}  # (path, size, time of the last change) -> title: the watcher asks for all of them again and again


def title_of(path):
    stat = os.stat(path)
    key = (str(path), stat.st_size, stat.st_mtime)
    if key not in TITLES:
        TITLES[key] = read_title(path)
    return TITLES[key]


def read_title(path):
    """The name the user gave the session; empty when it was never named."""
    for size in (300_000, 4_000_000):
        for raw in reversed(tail(path, size)):
            if b'"customTitle"' in raw:
                record = parse(raw)
                if record and record.get("customTitle"):
                    return record["customTitle"]
        if size >= os.path.getsize(path):
            break
    return ""


def parent_of(path):
    """The session this one was forked from, if any."""
    return first(path, lambda r: isinstance(r.get("forkedFrom"), dict) and r["forkedFrom"].get("sessionId"))


def ancestors(path):
    """Ids of the sessions this one goes back to through forks, nearest first."""
    out, folder = [], pathlib.Path(path).parent
    parent = parent_of(path)
    while parent and parent not in out:
        out.append(parent)
        older = folder / f"{parent}.jsonl"
        parent = parent_of(older) if older.exists() else None
    return out


def last_talk(path):
    """When someone last really spoke in the session. The file's own date will not do: closing a window also writes to it."""
    return last_match(path, lambda r: when(r) if r.get("type") in ("user", "assistant") and is_main(r) else None)


def last_boundary_offset(path):
    """Byte offset of the line that records the latest compaction, 0 when there is none."""
    step, overlap = 16_000_000, len(BOUNDARY)
    size = end = os.path.getsize(path)
    with open(path, "rb") as fh:
        while end > 0:
            start = max(0, end - step)
            fh.seek(start)
            block = fh.read(min(size, end + overlap) - start)
            at = block.rfind(BOUNDARY)
            while at >= 0:  # the words can also appear inside a tool result, so check the record itself
                line = line_start(fh, start + at)
                fh.seek(line)
                record = parse(fh.readline())
                if record and is_boundary(record):
                    return line
                at = block.rfind(BOUNDARY, 0, at)
            end = start
    return 0


def line_start(fh, position):
    while position > 0:
        start = max(0, position - 65_536)
        fh.seek(start)
        found = fh.read(position - start).rfind(b"\n")
        if found >= 0:
            return start + found + 1
        position = start
    return 0


def is_boundary(record):
    return record.get("type") == "system" and record.get("subtype") == "compact_boundary" and is_main(record)


def family(window, folder, earlier=False):
    """Every transcript that belongs to a window: listed by id, named like it, or forked from one of those.

    earlier: also the sessions it has moved on from, to look things up in."""
    ids = {*window.sessions, *(window.earlier if earlier else ())}
    known, rest = {}, {}
    for path in pathlib.Path(folder).glob("*.jsonl"):
        if path.stem in ids or (path.stem not in window.earlier and window.title_matches(title_of(path))):
            known[path.stem] = path
        else:
            rest[path.stem] = path
    parents = {sid: parent_of(path) for sid, path in rest.items()} if window.sessions and not window.title else {}
    grew = True
    while grew:
        grew = False
        for sid, parent in list(parents.items()):
            if parent in known:
                known[sid] = rest[sid]
                del parents[sid]
                grew = True
    return list(known.values())


def current(window, folder):
    """The transcript that is in use now: the one of the family in which someone spoke last."""
    paths = sorted(family(window, folder), key=lambda p: p.stat().st_mtime, reverse=True)
    best, best_time = None, None
    for path in paths:
        changed = datetime.datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        if best_time and changed < best_time:
            break  # nobody can have spoken in it after the file was last written
        spoke = last_talk(path)
        if spoke and (best_time is None or spoke > best_time):
            best, best_time = path, spoke
    return best
