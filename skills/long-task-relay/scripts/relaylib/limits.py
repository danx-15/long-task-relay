"""Token arithmetic: where auto-compaction will run, when to remind, how to read long files in batches."""
import os
import re

from . import transcript as tr
from .config import read_json, tokens_setting

RESERVE = 33_000  # Claude Code compacts this far below the auto-compact window (1M: about 967K, 400K: about 367K)
IDLE = 200_000  # from this size on, a conversation left alone for about an hour is compacted as well
BATCH = 16_000  # estimated tokens per Read call; the tool returns about 25,000 by default
FLOOR = 60_000  # what a session holds right after a compaction: instructions, tools, the summary
CROWDED = 0.6  # the must-read files may take up to this share of the room between there and the next compaction


def base(model):
    """The name under which settings are kept: without [1m], a date, or a provider's prefix."""
    match = re.search(r"claude-[a-z]+-\d{1,2}(?:-\d{1,2})?(?!\d)", model or "")
    return match.group(0) if match else (model or "").split("[")[0]


def native_1m(model):
    """Models that have a 1M window by themselves; on these Claude Code's default ("auto") compacts near 400K."""
    model = model or ""
    version = re.search(r"-(\d+)(?:-(\d{1,2}))?(?!\d)", model)
    number = (int(version.group(1)), int(version.group(2) or 0)) if version else (0, 0)
    return "fable" in model or ("opus" in model and number >= (4, 7)) or ("sonnet" in model and number >= (5, 0)) or ("haiku" in model and number >= (5, 5))


def setting(cfg, name, model=None):
    """A value from Claude Code's settings files, the project's before the user's; for a model, its own value first."""
    for path in (cfg.root / ".claude/settings.local.json", cfg.root / ".claude/settings.json", tr.claude_home() / "settings.json"):
        settings = read_json(path, {})
        own = settings.get("modelSettings")
        own = own.get(base(model)) if model and isinstance(own, dict) else None
        for source in (own if isinstance(own, dict) else {}, settings):
            if source.get(name) is not None:
                return source[name]
    return None


def compacts_by_itself(cfg):
    off = str(os.environ.get("DISABLE_AUTO_COMPACT") or "").lower() in ("1", "true", "yes")
    return not off and setting(cfg, "autoCompactEnabled") is not False


def compact_window(cfg, model):
    """The auto-compact window someone set for this model, or None when it is left on automatic."""
    return (
        tokens_setting(cfg.data["auto_compact_window"])
        or tokens_setting(os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"))
        or tokens_setting(setting(cfg, "autoCompactWindow", model))
    )


def compact_point(cfg, model=None, usage=0, size=None):
    """About how many tokens the context holds when it is compacted. size: the model's window, where it is known."""
    if not model:
        return 400_000 - RESERVE
    if not size:
        small = str(os.environ.get("CLAUDE_CODE_DISABLE_1M_CONTEXT") or "") == "1" or not (native_1m(model) or "[1m]" in model)
        size = 200_000 if small else 1_000_000
    if not compacts_by_itself(cfg):
        return size - RESERVE  # about where it is full, and the user has to compact it
    window = min(compact_window(cfg, model) or (400_000 if size >= 1_000_000 and native_1m(model) else size), size)
    point = window - RESERVE
    return point if (usage or 0) <= point else size - RESERVE  # already past it, so it was not the limit


def point_of(cfg, cycle):
    return compact_point(cfg, cycle["model"], cycle["usage"], cycle["size"])


def hook_state(cfg, sid):
    """What the hooks have noted about a session. Only they are told the size of the model's window."""
    return read_json(cfg.state / "hooks" / f"{sid}.json", {})


def reminders(cfg, cycle, point):
    """[(key, tokens)], the first one first. In a small window much is taken from the start, so not before half of the rest is used."""
    floor = min(cycle["floor"] or FLOOR, 100_000)
    return [(f"remind-{i}", int(max(point * share, (floor + point) / 2))) for i, share in enumerate(cfg.data["remind_at"], 1)]


def due_reminder(cfg, cycle, point):
    """The reminder that should go out now, if any. When usage jumps past several, only the last one does."""
    usage, due = cycle["usage"] or 0, None
    for key, line in reminders(cfg, cycle, point):
        if usage >= line:
            due = key
    # A reminder counts for the compaction point it was sent for; when that point turns out to be further off, there are new ones.
    sent = [k for k in cycle["sent"] if k.startswith("remind-") and cycle["points"].get(k, point) == point]
    return due if due and not any(int(k[7:]) >= int(due[7:]) for k in sent) else None


def estimate(text):
    """Tokens in a text, roughly: letters come cheap, Chinese and the like cost about one each."""
    plain = len(text.encode("ascii", "ignore"))
    return int(plain / 3.6 + (len(text) - plain) * 1.05)


def batches(path):
    """[(first line, last line, estimated tokens)] so that each batch fits one Read call."""
    lines = path.read_text(encoding="utf-8-sig", errors="replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    out, start, total = [], 1, 0
    for number, line in enumerate(lines, 1):
        cost = estimate(line) + 4  # line number and newline
        if total and total + cost > BATCH:
            out.append((start, number - 1, total))
            start, total = number, 0
        total += cost
    if lines:
        out.append((start, len(lines), total))
    return out


def required(cfg, window, point):
    """(files to read in full after a compaction, files left out because reading them would fill the context again)."""
    keep, left, total = [], [], 0
    for path in window.must_read:
        cost = sum(b[2] for b in batches(path))
        if total + cost > max(0, point - FLOOR) * CROWDED:
            left.append((path, cost))
        else:
            keep.append(path)
            total += cost
    return keep, left


def needed(cfg, window, cycle):
    """A function that lists the files to read in full, worked out at most once: it has to read them."""
    found = []

    def need():
        if not found:
            found.append(required(cfg, window, point_of(cfg, cycle))[0])
        return found[0]
    return need


def plan(paths, room=6_000):
    """One line per file: how long it is and which line ranges to read."""
    out = []
    for path in paths:
        parts = batches(path)
        ranges = ", ".join(f"{a}-{b}" + (" (allow_large)" if cost > 22_000 else "") for a, b, cost in parts)
        out.append(f"- {path} ({parts[-1][1] if parts else 0} lines): {ranges}")
    text = "\n".join(out)
    return text if len(text) <= room else "\n".join(line.split("): ")[0] + ")" for line in out)


def too_big(left):
    """One line per file that is left out, with the part that is worth reading all the same: its beginning."""
    return "\n".join(f"- {path} (~{cost // 1000}K tokens; read at least lines {batches(path)[0][0]}-{batches(path)[0][1]})" for path, cost in left)
