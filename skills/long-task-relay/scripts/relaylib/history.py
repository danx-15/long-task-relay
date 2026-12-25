"""Looking things up in the full transcripts: search, a day's digest, and the prompts subagents were given."""
import datetime
import json
import re
import sys

from . import transcript as tr
from .config import write_text

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"  # user:password in an address
    r"|(?<=[Bb]earer )[A-Za-z0-9._~+/=-]{16,}"
    r"|(?i:(?<=password=)|(?<=password: )|(?<=passwd=)|(?<=secret=)|(?<=token=)|(?<=api_key=))[^\s\"',;]{6,}"
    r"|(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_.\-]{16,}|[rs]k_(?:live|test)_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{16,}"
    r"|npm_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_\-]{30,}|AKIA[A-Z0-9]{12,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+)",
    re.S,
)
WRAPPER = re.compile(r"<(agent-message|cross-session-message)\b[^>]*>\n?(.*?)\n?</\1>", re.S)
COMMAND = re.compile(r"<command-name>(.*?)</command-name>.*?<command-args>(.*?)</command-args>", re.S)
LEFTOVER = ("<command-", "<local-command-", "[Request interrupted")  # from slash commands and from Esc
KINDS = ("user", "claude", "dispatch", "sent", "handback", "agent", "session", "compaction")


def clean(text):
    return SECRET.sub("[secret removed]", text)


def typed(text):
    """What the user typed; for a slash command its name and what followed it, if anything did."""
    command = COMMAND.search(text)
    if command and command.group(2).strip():
        return f"{command.group(1).strip()} {command.group(2).strip()}"
    return "" if text.startswith(LEFTOVER) else text


def guess_origin(record):
    """Headless runs and older versions do not say where a prompt came from."""
    generated = record.get("isMeta") or record.get("isCompactSummary") or record.get("toolUseResult") or tr.blocks(record, "tool_result")
    return {} if generated else {"kind": "human"}


def events(path, names):
    """(time, kind, who, text) for everything worth keeping: no tool results, no thinking, no system reminders."""
    with open(path, "rb") as fh:
        for raw in fh:
            if b'"forkedFrom"' in raw or not (b'"assistant"' in raw or b'"user"' in raw or b'"queued_command"' in raw or b"compact_boundary" in raw):
                continue  # forked lines are copies of lines in another transcript
            record = tr.parse(raw)
            if not record or not tr.is_main(record):
                continue
            result = record.get("toolUseResult")
            if isinstance(result, dict) and result.get("agentId"):
                names[result["agentId"]] = result.get("description") or ""
            moment = tr.when(record)
            if not moment:
                continue
            if tr.is_boundary(record):
                meta = record.get("compactMetadata") or {}
                yield moment, "compaction", str(meta.get("trigger")), f"{meta.get('trigger')}, at {meta.get('preTokens')} tokens"
                continue
            if record.get("type") == "assistant":
                for part in tr.blocks(record, "text"):
                    yield moment, "claude", "", part.get("text") or ""
                for call in tr.blocks(record, "tool_use"):
                    args = call.get("input") or {}
                    if call.get("name") in ("Agent", "Task"):
                        yield moment, "dispatch", str(args.get("description") or ""), str(args.get("prompt") or "")
                    elif call.get("name") == "SendMessage":
                        yield moment, "sent", str(args.get("to") or ""), str(args.get("message") or "")
                continue
            attached = record.get("attachment") or {}
            if record.get("type") == "user":
                origin, text = record.get("origin") or guess_origin(record), tr.text_of(tr.content(record))
            elif attached.get("type") == "queued_command":  # typed or delivered while Claude was busy
                origin, text = attached.get("origin") or {}, tr.text_of(attached.get("prompt"))
            else:
                continue
            if origin.get("kind") == "human":
                yield moment, "user", "", typed(text)
            elif origin.get("kind") == "peer":
                inner = WRAPPER.search(text)
                kind = "handback" if origin.get("handback") or "[Subagent hand-back]" in text else "session" if inner and inner.group(1).startswith("cross") else "agent"
                body = origin.get("handbackReportText") or origin.get("body") or (inner.group(2) if inner else text)
                yield moment, kind, str(origin.get("from") or origin.get("name") or ""), str(body)


def transcripts(cfg, window):
    """Every session this window has had, and those they were forked from."""
    folder = tr.transcripts_dir(cfg)
    found = {path.stem: path for path in tr.family(window, folder, earlier=True)}
    for path in list(found.values()):
        for sid in tr.ancestors(path):
            if (folder / f"{sid}.jsonl").exists():
                found[sid] = folder / f"{sid}.jsonl"
    return list(found.values())


def collect(cfg, window, since, until, only=None):
    """Events of every session this window has had, in order, each once."""
    names, seen, found = {}, set(), []
    for path in transcripts(cfg, window):
        if path.stat().st_mtime < since.timestamp():
            continue
        for moment, kind, who, text in events(path, names):
            key = (moment, kind, text)
            if since <= moment < until and text.strip() and (not only or kind in only) and key not in seen:
                seen.add(key)
                found.append((moment, kind, who, clean(text.strip()), path.stem[:8]))
    found.sort(key=lambda x: x[0])
    return [(t, kind, f"{names[who]} ({who})" if names.get(who) else who, text, sid) for t, kind, who, text, sid in found]


def moment(text, fallback):
    """"14:30", "2026-01-31" or "2026-01-31 14:30", in local time. A time of day is the last time the clock showed it."""
    if not text:
        return fallback
    now = datetime.datetime.now()
    for form in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%H:%M"):
        try:
            value = datetime.datetime.strptime(text, form)
        except ValueError:
            continue
        if form == "%H:%M":
            value = value.replace(year=now.year, month=now.month, day=now.day)
            value -= datetime.timedelta(days=value > now)
        return value.astimezone()
    raise SystemExit(f"Cannot read the time \"{text}\". Use HH:MM, YYYY-MM-DD or \"YYYY-MM-DD HH:MM\".")


def digest(cfg, window, since, until, only, out, max_chars):
    now = datetime.datetime.now().astimezone()
    start, end = moment(since, now.replace(hour=0, minute=0, second=0, microsecond=0)), moment(until, now)
    rows = collect(cfg, window, start, end, only)
    print(f"From {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}:" + ("" if rows else " nothing."))
    parts = [f"### {t:%Y-%m-%d %H:%M:%S} | {kind}{': ' + who if who else ''} | {sid}\n\n{text}\n" for t, kind, who, text, sid in rows]
    if not out:
        print("\n" + "\n".join(parts))
        return
    chunks, size = [[]], 0
    for part in parts:
        if size and size + len(part) > max_chars:
            chunks.append([])
            size = 0
        chunks[-1].append(part)
        size += len(part)
    name = f"digest_{start:%Y-%m-%d_%H%M}"
    folder = cfg.root / out
    for old in folder.glob(f"{name}*.md"):  # an earlier run for the same time, perhaps with more parts
        old.unlink()
    for number, chunk in enumerate(chunks, 1):
        path = folder / (name + (f"_part{number}" if len(chunks) > 1 else "") + ".md")
        write_text(path, "\n".join(chunk))
        print(f"{path}  {sum(map(len, chunk)):,} characters")
    print(", ".join(f"{kind} {n}" for kind in KINDS for n in [sum(r[1] == kind for r in rows)] if n))


def search(cfg, window, words, limit):
    """What the user or Claude said that contains all the words, newest first."""
    # Looking at the raw bytes first is fast, but bytes.lower() only knows ASCII letters.
    needles = [json.dumps(w.lower(), ensure_ascii=False)[1:-1].encode() for w in words if all(c.isascii() or c.upper() == c.lower() for c in w)]
    words = [w.lower() for w in words]
    hits, paths = set(), transcripts(cfg, window)
    for path in paths:
        with open(path, "rb") as fh:
            for raw in fh:
                if b'"forkedFrom"' in raw or not (b'"assistant"' in raw or b'"user"' in raw or b'"queued_command"' in raw):
                    continue
                low = raw.lower()
                if not all(n in low for n in needles):
                    continue
                record = tr.parse(raw)
                if not record or not tr.is_main(record) or not tr.when(record):
                    continue
                attached = record.get("attachment") or {}
                if record.get("type") == "assistant":
                    who, text = "claude", "\n".join(p.get("text") or "" for p in tr.blocks(record, "text"))
                elif (record.get("origin") or attached.get("origin") or (guess_origin(record) if record.get("type") == "user" else {})).get("kind") == "human":
                    who, text = "user", typed(tr.text_of(tr.content(record) or attached.get("prompt")))
                else:
                    continue
                if all(w in text.lower() for w in words):
                    hits.add((tr.when(record), who, clean(text)))
    for t, who, text in sorted(hits, reverse=True)[:limit]:
        at = max(0, min(text.lower().find(w) for w in words) - 150)
        print(f"{t:%Y-%m-%d %H:%M} | {who} | {text[at:at + 400]}".replace("\n", " "))
    print(f"{len(hits)} places in {len(paths)} transcripts" + (f", newest {limit} shown" if len(hits) > limit else ""), file=sys.stderr)


def prompts(cfg, window, since, session, out):
    """Write one file per subagent: the prompt it was given, what was sent to it later, and whether it reported back."""
    now = datetime.datetime.now().astimezone()
    start = moment(since, now - datetime.timedelta(days=1))
    folder = tr.transcripts_dir(cfg)
    path = folder / f"{session}.jsonl" if session else tr.current(window, folder)
    if not path or not path.exists():
        raise SystemExit("No transcript found for that session.")
    agents, by_call = {}, {}
    with open(path, "rb") as fh:
        for raw in fh:
            if not (b'"Agent"' in raw or b'"Task"' in raw or b'"SendMessage"' in raw or b'"agentId"' in raw or b"handback" in raw or b"hand-back" in raw):
                continue
            record = tr.parse(raw)
            if not record or not tr.is_main(record) or not tr.when(record) or tr.when(record) < start:
                continue
            for call in tr.blocks(record, "tool_use"):
                args = call.get("input") or {}
                if call.get("name") in ("Agent", "Task"):
                    by_call[call.get("id")] = {"when": tr.when(record), "args": args, "later": [], "back": None}
                elif call.get("name") == "SendMessage" and args.get("to") in agents:
                    agents[args["to"]]["later"].append((tr.when(record), str(args.get("message") or "")))
            result = record.get("toolUseResult")
            if isinstance(result, dict) and result.get("agentId"):
                for block in tr.blocks(record, "tool_result"):
                    if block.get("tool_use_id") in by_call:
                        agents[result["agentId"]] = by_call[block["tool_use_id"]]
                        if result.get("status") == "completed":  # it ran in the foreground, and this is its report
                            agents[result["agentId"]]["back"] = tr.when(record)
            origin = record.get("origin") or (record.get("attachment") or {}).get("origin") or {}
            if origin.get("from") in agents and (origin.get("handback") or b"[Subagent hand-back]" in raw):
                agents[origin["from"]]["back"] = tr.when(record)
    target = cfg.root / out
    for agent, job in agents.items():
        name = str(job["args"].get("description") or agent)
        later = "".join(f"\n\n---\n\n## Sent to it later ({t:%Y-%m-%d %H:%M})\n\n{text}" for t, text in job["later"])
        back = f"reported back {job['back']:%Y-%m-%d %H:%M}" if job["back"] else "has not reported back"
        head = f"# {name}\n\nid {agent}, started {job['when']:%Y-%m-%d %H:%M}, model {job['args'].get('model') or 'default'}, {back}\n\n## Prompt\n\n"
        file = target / (re.sub(r'[\\/:*?"<>|\s]+', "_", name)[:60] + f"_{agent[:6]}.md")
        write_text(file, clean(head + str(job["args"].get("prompt") or "") + later) + "\n")
        print(f"{'done   ' if job['back'] else 'OPEN   '} {file.name}")
    print(f"{len(agents)} subagents, {sum(not a['back'] for a in agents.values())} have not reported back; written to {target}")
