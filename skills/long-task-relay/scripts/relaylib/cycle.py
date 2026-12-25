"""What happened in a session since its last compaction.

Both the hooks and the monitor keep one of these per session. It is advanced by reading only the bytes
added to the transcript since the last look, and starts over whenever a compaction is recorded.
"""
import datetime
import json
import os
import re

from . import __version__, transcript as tr
from .config import norm, read_json, write_text

TAG = re.compile(r"\[relay:([a-z0-9-]+)\]")  # every message this skill sends starts with one of these
NUMBERED = re.compile(r"^\s*\d+(?:\t|:|→|\s*\|)\s?")  # line numbers as printed by cat -n, grep -n and the like
RUN = 3
NEUTRAL = ("ToolSearch", "ListAgents")
RECENT = 3
JUST_BEFORE = 180  # seconds: files brought up to date right before a reminder need not change once more


def iso(moment):
    return moment.isoformat(timespec="milliseconds") if moment else None


def seconds(moment):
    return datetime.datetime.fromisoformat(moment).timestamp()


def merge(ranges, start, end):
    """Add lines start..end to a list of [start, end] ranges, joining what overlaps or touches."""
    merged = []
    for a, b in sorted([*ranges, [start, end]]):
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def gaps(ranges, total):
    """The lines of 1..total that are in none of the ranges."""
    out, expected = [], 1
    for a, b in [*ranges, [total + 1, total + 1]]:
        end = min(a - 1, total)
        if end >= expected:
            out.append([expected, end])
        expected = max(expected, b + 1)
    return out


class Cycle:
    def __init__(self, store, path, window):
        """store: where the state is kept; path: the transcript."""
        self.store, self.path, self.window = store, path, window
        self.contents = {}
        folder = window.task_dir
        inside = folder and folder.is_relative_to(window.cfg.root)
        parts = folder.relative_to(window.cfg.root).parts if inside else folder.parts[-2:] if folder else ()
        self.task_places = [sep.join([*parts, ""]) for sep in "/\\"] if parts else []  # how a shell command would name it
        self.data = read_json(store, {})
        if self.data.get("version") != __version__ or self.data.get("transcript") != str(path) or self.data.get("pos", 0) > os.path.getsize(path):
            self.data = {"version": __version__, "transcript": str(path), "pos": tr.last_boundary_offset(path), "previous": None, "model": None, "size": None, "takeover": self.is_takeover()}
            self._start(None)

    def is_takeover(self):
        """A session that continues the work of another one without having its conversation has to read the files too."""
        known = self.path_id in self.window.sessions
        return bool(self.window.earlier if known else self.window.sessions) and tr.parent_of(self.path) is None

    @property
    def path_id(self):
        return os.path.splitext(os.path.basename(self.path))[0]

    def _start(self, record):
        meta = (record or {}).get("compactMetadata") or {}
        self.data.update(
            boundary=iso(tr.when(record)) if record else None, trigger=meta.get("trigger"), before=meta.get("preTokens"),
            usage=None, floor=None, reads={}, recent=[], called=None, read_all=False, opened=False, worked=0, sent={}, points={}, updated=[],
        )
        self.data["before_setup"] = bool(self["boundary"] and self.window.since and seconds(self["boundary"]) < seconds(self.window.since))

    def __getitem__(self, key):
        return self.data.get(key)

    @property
    def has_to_read(self):
        return bool(self["boundary"] or self["takeover"]) and not self["read_all"] and not self["before_setup"]

    def save(self):
        write_text(self.store, json.dumps(self.data, ensure_ascii=False))

    def advance(self, need):
        """Take in everything written since the last call. need() returns the files that have to be read in full."""
        self.need = need
        with open(self.path, "rb") as fh:
            fh.seek(self.data["pos"])
            chunk = fh.read()
        done = chunk.rfind(b"\n") + 1  # the last line may still be being written
        self.data["pos"] += done
        targets = {norm(p) for p in self.window.must_read}
        for raw in chunk[:done].split(b"\n"):
            record = tr.parse(raw) if raw else None
            if record:
                try:
                    self.feed(record, targets)
                except (AttributeError, KeyError, TypeError, ValueError):
                    pass  # one record in an unknown form must not switch everything off
        self.note_updates()

    def feed(self, record, targets):
        if tr.is_boundary(record):
            self.close(tr.when(record))
            self._start(record)
            return
        self.note_messages(record)
        if not tr.is_main(record):
            return
        usage = tr.usage_of(record)
        if usage:
            self.data["usage"] = usage
            self.data["floor"] = self.data["floor"] or usage
            self.data["model"] = (record.get("message") or {}).get("model")
        if record.get("type") == "user":
            self.add_read(record.get("toolUseResult"), targets)
            if self.has_to_read:
                for block in tr.blocks(record, "tool_result"):
                    self.add_output(tr.text_of(block.get("content")))
        elif record.get("type") == "assistant":
            for call in tr.blocks(record, "tool_use"):
                self.data["called"] = iso(tr.when(record))
                self.add_call(call.get("name") or "", call.get("input") or {}, targets)

    def close(self, compacted):
        """Keep of the round that ends here whether its last reminder had an effect; None when that cannot be told any more."""
        last = self.last_reminder()
        effect = None
        if last:
            changed = self.window.handoff_mtime()
            effect = last in self.data["updated"] or (None if compacted and changed > compacted.timestamp() else changed > seconds(self.data["sent"][last]) - JUST_BEFORE)
        self.data["previous"] = {"reminded": bool(last), "updated": effect}

    def note_messages(self, record):
        """Remember which of our messages reached the session, and when."""
        kind, origin = record.get("type"), record.get("origin") or {}
        if kind == "queue-operation" and record.get("operation") == "enqueue":
            text = tr.text_of(record.get("content"))
        elif kind == "user" and origin.get("kind") == "peer":
            text = tr.text_of(tr.content(record))
        elif kind == "attachment" and str((record.get("attachment") or {}).get("type")).startswith("hook_"):
            value = record["attachment"].get("content")
            text = value if isinstance(value, str) else "\n".join(str(x) for x in value or [])
        else:
            return
        moment = iso(tr.when(record))
        for key in TAG.findall(text) if moment else ():
            self.data["sent"].setdefault(key, moment)

    def add_read(self, result, targets):
        """Count the lines a Read call returned, when the file is one that has to be read in full."""
        info = result.get("file") if isinstance(result, dict) else None
        if not isinstance(info, dict) or norm(info.get("filePath")) not in targets:
            return
        first, count, total = info.get("startLine"), info.get("numLines"), info.get("totalLines")
        if not all(isinstance(x, int) for x in (first, count, total)):
            return
        seen = self.data["reads"].setdefault(norm(info["filePath"]), {"ranges": [], "total": 0})
        if total < seen["total"]:
            seen["ranges"] = []  # the file was condensed in the meantime: the old line numbers mean nothing now
        seen["total"] = total
        if count > 0:
            seen["ranges"] = merge(seen["ranges"], first, first + count - 1)
        self.check_all_read()

    def add_output(self, text):
        """Count lines that reached the session through a shell command (cat, sed, a script) instead of Read."""
        printed = text.splitlines()
        if len(printed) < RUN:
            return
        shown = {line.strip() for line in printed} | {NUMBERED.sub("", line).strip() for line in printed}
        for path in self.window.must_read:
            lines = self.lines_of(path)
            start, filled = None, 0
            for number, line in enumerate([*lines, None], 1):
                if line is not None and (not line.strip() or line.strip() in shown):
                    start = start or number
                    filled += bool(line.strip())
                    continue
                if start and filled >= RUN:  # a few equal lines in a row are no coincidence, a single one may be
                    seen = self.data["reads"].setdefault(norm(path), {"ranges": [], "total": len(lines)})
                    seen["ranges"] = merge(seen["ranges"], start, number - 1)
                start, filled = None, 0
        self.check_all_read()

    def lines_of(self, path):
        if path not in self.contents:
            self.contents[path] = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        return self.contents[path]

    def check_all_read(self):
        if not self.data["read_all"] and not self.unread(self.need()):
            self.data["read_all"] = True  # decided now: the files keep growing, and later partial reads must not undo it

    def add_call(self, name, args, targets):
        path = norm(args.get("file_path")) if args.get("file_path") else ""
        folder = self.window.task_dir
        command = str(args.get("command") or "")
        if name == "Read" and path in targets:
            kind = "must"
        elif folder and (path.startswith(norm(folder) + os.sep) or any(place in command for place in self.task_places)):
            kind = "task"
            self.data["opened"] = True
        else:
            kind = "neutral" if name in NEUTRAL or path in targets else "other"
        if kind != "neutral":
            self.data["recent"] = [*self.data["recent"], kind][-RECENT:]
        if kind == "other" and self.data["read_all"]:
            self.data["worked"] += 1

    def unread(self, paths):
        """[(path, missing line ranges, lines in the file)] for files not read in full since the last compaction.

        One or two lines more or less do not matter: files grow while they are read."""
        out = []
        for path in paths:
            seen = self.data["reads"].get(norm(path)) or {"ranges": [], "total": 0}
            total = seen["total"]
            if not total:
                body = path.read_bytes()
                total = body.count(b"\n") + (not body.endswith(b"\n") and bool(body))
            missing = gaps(seen["ranges"], total)
            count = sum(b - a + 1 for a, b in missing)
            if count > 2 or (count and not seen["ranges"]):
                out.append((path, missing, total))
        return out

    # ---------- reminders and what came of them ----------

    def last_reminder(self):
        """The key of the latest reminder in this round. (remind-2 after remind-1; idle-... whenever it came.)"""
        sent = {key: moment for key, moment in self.data["sent"].items() if key.startswith(("remind-", "idle-"))}
        return max(sent, key=lambda key: seconds(sent[key])) if sent else None

    def note_updates(self):
        """Remember for which reminders the handoff files were changed, afterwards or just before."""
        changed = self.window.handoff_mtime()
        for key, moment in self.data["sent"].items():
            if key not in self.data["updated"] and changed > seconds(moment) - JUST_BEFORE:
                self.data["updated"].append(key)

    def minutes_since(self, moment):
        return (datetime.datetime.now().timestamp() - seconds(moment)) / 60 if moment else None
