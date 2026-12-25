#!/usr/bin/env python3
"""Keep a long Claude Code task on course across context compactions. Run with --help, or read SKILL.md."""
import argparse
import os
import sys

from relaylib import config, history, limits, monitor, resume, setup


def parser():
    top = argparse.ArgumentParser(prog="relay.py", description=__doc__)
    top.add_argument("--root", help="project folder (default: found from this script's place or the current folder)")
    commands = top.add_subparsers(dest="command", required=True, metavar="command")

    def add(name, text, task=True):
        sub = commands.add_parser(name, help=text, description=text)
        if task:
            sub.add_argument("--task", help="name of the task; may be left out when there is only one")
        return sub

    sub = add("init", "create the handoff files, the config and the hooks for a task", task=False)
    sub.add_argument("--task", default="main", help="short name of the task")
    sub.add_argument("--lang", choices=("en", "zh"), default="en", help="language of the files and messages (default: en)")
    sub.add_argument("--dir", help="folder for the new handoff files, inside the project (default: handoff, for a further task handoff-NAME)")
    sub.add_argument("--small", action="store_true", help="only INDEX.md and DECISIONS.md, for a task without parts")
    sub.add_argument("--title", help="name of the main window, exactly as it is shown")
    sub.add_argument("--session", help="session id of the main window (default: the session this runs in)")
    existing = sub.add_argument_group("use files that exist already, instead of creating new ones")
    existing.add_argument("--index")
    existing.add_argument("--rules")
    existing.add_argument("--decisions")
    existing.add_argument("--also-read", nargs="*")
    existing.add_argument("--task-dir")

    sub = add("bind", "say which session is the main window or the monitor (default: this one)", task=False)
    sub.add_argument("--task", default=None)
    sub.add_argument("--role", choices=("main", "monitor"), required=True)
    sub.add_argument("--title")
    sub.add_argument("--session")

    add("install", "copy the skill into the project again and repair the hooks (after an update)", task=False)
    add("uninstall", "remove the hooks and the scheduled task; keeps the handoff files", task=False)
    add("plan", "print which line ranges to read, to take over a task in a new session")
    add("status", "check the main window once; prints ACTION lines or OK")
    sub = add("watch", "run in the background until something needs attention")
    sub.add_argument("--wake-after", type=int, default=0, metavar="SECONDS", help="also stop after this time (it looks every 15 seconds)")
    sub = add("schedule", "system task that continues work after the 5-hour usage limit has reset", task=False)
    sub.add_argument("action", choices=("on", "off", "status"))
    sub = add("resume", "what the system task runs", task=False)
    sub.add_argument("--dry-run", action="store_true", help="only say what would happen")
    sub = add("digest", "what was said, dispatched and reported, in order, from the transcripts")
    sub.add_argument("--since", help='HH:MM, YYYY-MM-DD or "YYYY-MM-DD HH:MM" (default: today 00:00)')
    sub.add_argument("--until")
    sub.add_argument("--only", nargs="*", choices=("user", "claude", "dispatch", "sent", "handback", "agent", "session", "compaction"))
    sub.add_argument("--out", help="folder to write to (default: print)")
    sub.add_argument("--max-chars", type=int, default=300_000, help="start a new file after this many characters")
    sub = add("search", "find what the user or Claude said, in all sessions of the task")
    sub.add_argument("words", nargs="+", help="all of them have to occur")
    sub.add_argument("--max", type=int, default=20)
    sub = add("prompts", "write out the prompts of all subagents of a session, to start replacements")
    sub.add_argument("--since", help="as in digest (default: the last 24 hours)")
    sub.add_argument("--session", help="session id (default: the main window)")
    sub.add_argument("--out", default=".claude/long-task-relay/prompts", help="folder to write to (default: %(default)s, which git ignores)")
    return top


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:  # pythonw has none
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    if args.command == "init":
        return setup.init(args.root or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(), args)
    root = config.find_root(args.root)
    if not root:
        raise SystemExit("This project has no .claude/long-task-relay/config.json yet. Run init first.")
    if args.command == "resume":
        return run_resume(root, args.dry_run)
    cfg = config.Config(root)
    if args.command == "bind":
        return setup.bind(cfg, args.task or cfg.window().task, args.role, args.title, args.session)
    if args.command == "install":
        return setup.install(cfg)
    if args.command == "uninstall":
        return setup.uninstall(cfg)
    if args.command == "schedule":
        return setup.schedule(cfg, args.action)
    window = cfg.window(args.task)
    if args.command == "plan":
        show_plan(cfg, window)
    elif args.command == "status":
        monitor.status(cfg, window)
    elif args.command == "watch":
        monitor.watch(cfg, window, args.wake_after)
    elif args.command == "digest":
        history.digest(cfg, window, args.since, args.until, args.only, args.out, args.max_chars)
    elif args.command == "search":
        history.search(cfg, window, args.words, args.max)
    elif args.command == "prompts":
        history.prompts(cfg, window, args.since, args.session, args.out)


def show_plan(cfg, window):
    files, left = limits.required(cfg, window, limits.compact_point(cfg))
    print("Read in full:\n" + limits.plan(files) if files else "There is nothing to read in full.")
    if left:
        print("Too long to read in full; read the beginning, and the rest when you need it:\n" + limits.too_big(left))
    if window.missing:
        print("Missing or empty, tell the user:\n" + "\n".join(f"- {p}" for p in window.missing))


def run_resume(root, dry_run):
    """Nobody sees the output of a scheduled task, so what goes wrong has to be in the log."""
    try:
        resume.resume(config.Config(root), dry_run)
    except Exception as error:
        config.log(root / config.HOME, f"resume failed: {type(error).__name__}: {error}")
        raise


if __name__ == "__main__":
    try:
        main()
    except (config.ConfigError, PermissionError) as error:
        raise SystemExit(str(error))
