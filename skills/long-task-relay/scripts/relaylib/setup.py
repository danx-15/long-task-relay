"""Setting up and taking down: handoff files, config, hooks in .claude/settings.local.json, the scheduled task."""
import base64
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

from . import transcript as tr
from .config import DEFAULTS, HOME, SKILL_DIR, Config, read_json, replace_file, write_text
from .hooks import SELF_TEST, command_line

EVENTS = {"PreCompact": None, "PostCompact": None, "SessionStart": "compact", "PostToolUse": None, "Stop": None}
SCRIPTS = f"{HOME.as_posix()}/skill/scripts"
# Not simply "python relay.py": when the file is gone, Python exits with 2, and to Claude Code 2 means "block this".
FLAGS = ["-I", "-S", "-c"]  # -I: nothing from the folder Claude is in at the moment, which may hold a json.py of its own
LAUNCH = "import sys\nsys.path.insert(0, sys.argv[1])\ntry:\n    from relaylib.hooks import main\nexcept Exception:\n    sys.exit(0)\nmain()"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------- a new task ----------

def init(root, args):
    root = pathlib.Path(root).resolve()
    cfg_data = Config(root).data if (root / HOME / "config.json").exists() else {**DEFAULTS, "tasks": {}}
    tasks = cfg_data["tasks"]
    session = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")

    # Everything that can go wrong is looked at before the first file is written.
    if not re.fullmatch(r"[\w.-]+", args.task):
        raise SystemExit("The name of a task may contain letters, digits, dots, hyphens and underscores.")
    if args.task in tasks:
        raise SystemExit(f"Task \"{args.task}\" exists already. If its setup was interrupted: run install, then bind --role main. To change it, edit {root / HOME / 'config.json'}. For a new task, use another name.")
    load_settings(root)
    if not (session or args.title):
        raise SystemExit("Run this inside the session that does the work, or give --title, the name of that session.")
    if session and not args.session and not args.root:
        check_place(root, session)
    for name, spec in tasks.items():
        if session and session in spec.get("sessions", []):
            raise SystemExit(f"This session is the main window of task \"{name}\" already. One session looks after one task.")
    if args.index:  # the project already keeps handoff files: use them where they are
        spec = {"index": args.index, "rules": args.rules, "decisions": args.decisions, "also_read": args.also_read or [], "task_dir": args.task_dir}
        absent = [p for p in (args.index, args.rules, args.decisions, *(args.also_read or [])) if p and not (root / p).is_file()]
        absent += [args.task_dir] if args.task_dir and not (root / args.task_dir).is_dir() else []
        if absent:
            raise SystemExit("These do not exist: " + ", ".join(absent))
    else:
        base = args.dir or ("handoff" if not tasks else f"handoff-{args.task}")
        spec = {"index": f"{base}/INDEX.md", "decisions": f"{base}/DECISIONS.md", "also_read": []}
        if not args.small:
            spec.update(rules=f"{base}/RULES.md", task_dir=f"{base}/tasks/active")
    for name, other in tasks.items():
        if (root / other["index"]).resolve() == (root / spec["index"]).resolve():
            raise SystemExit(f"{spec['index']} belongs to task \"{name}\". Give this task files of its own, for example with --dir handoff-{args.task}")

    home = root / HOME
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitignore").write_text("*\n", encoding="utf-8")  # session ids, summaries and logs stay on this machine
    tasks[args.task] = {"language": args.lang, "title": "", "sessions": [], "since": now(), **{k: v for k, v in spec.items() if v is not None}}
    write_text(home / "config.json", json.dumps(cfg_data, ensure_ascii=False, indent=2) + "\n")
    cfg = Config(root)
    if not args.index:
        create_files(cfg, args.task, args.small)
    install(cfg)
    register(cfg, args.task, "main", session, args.title)
    print(f"\nThe tools, from the project folder:\n  {command_line()} status --task {args.task}")
    print("To run them without being asked each time, the user can allow this under /permissions:")
    for tool in ("Bash", "PowerShell") if sys.platform == "win32" else ("Bash",):
        print(f"  {tool}({command_line()} *)")


def check_place(root, session):
    """Hooks work only in the folder the session was opened in, and a shell may have moved on from there."""
    for path in (tr.claude_home() / "projects").glob(f"*/{session}.jsonl"):
        opened = tr.first(path, lambda r: r.get("cwd"))
        if opened and pathlib.Path(opened).resolve() != root:
            raise SystemExit(f"This session was opened in {opened}, not in {root}. Run init there, or name the folder with --root.")


def create_files(cfg, task, small):
    window = cfg.window(task)
    source = SKILL_DIR / "assets" / window.language
    templates = {window.index: "INDEX.small.md" if small else "INDEX.md", window.decisions: "DECISIONS.md", window.rules: "RULES.md"}
    for path, template in templates.items():
        if path:
            create(path, source / template, task)
    if not small:
        for name in ("active", "done"):
            (window.task_dir.parent / name).mkdir(parents=True, exist_ok=True)
        create(window.task_dir.parent / "TEMPLATE.md", source / "TASK.md", task)


def create(path, template, task):
    if path.exists():
        print(f"kept    {path}")
        return
    text = template.read_text(encoding="utf-8")
    for name, value in {"command": command_line(), "task": task, "manual": f"{HOME.as_posix()}/skill/references/monitor.md"}.items():
        text = text.replace("{" + name + "}", value)
    write_text(path, text)
    print(f"created {path}")


def bind(cfg, task, role, title=None, session=None):
    """Say which session is the main window or the monitor: the one with this name, or this id, or else the one this runs in."""
    if title and not session:
        named = [path for path in tr.transcripts_dir(cfg).glob("*.jsonl") if tr.title_of(path) == title and tr.last_talk(path)]
        if not named:
            raise SystemExit(f"No session with the name \"{title}\" was found. Nothing was changed.")
        session = max(named, key=tr.last_talk).stem
    session = session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        raise SystemExit("Run this inside the session, or give --title (its name) or --session (its id).")
    register(cfg, task, role, session, title)


def register(cfg, task, role, session, title):
    if task not in cfg.data["tasks"]:
        raise SystemExit(f"No task \"{task}\" in {cfg.path}")
    for other in cfg.windows():
        if session and session in other.sessions and (other.task, other.role) != (task, role):
            raise SystemExit(f"This session is the {other.role} window of task \"{other.task}\". " + ("The monitor has to be a second session: ask the user to open one, and run this there." if role == "monitor" else "One session has one job."))
    main = cfg.data["tasks"][task]
    spec = main
    if role == "monitor":
        notes = (cfg.root / main["index"]).parent / "MONITOR.md"
        create(notes, SKILL_DIR / "assets" / main.get("language", "en") / "MONITOR.md", task)
        spec = main.setdefault("monitor", {"title": "", "sessions": [], "since": now(), "index": os.path.relpath(notes, cfg.root).replace("\\", "/") if notes.is_relative_to(cfg.root) else str(notes)})
    own = title
    if session:
        path = next((tr.claude_home() / "projects").glob(f"*/{session}.jsonl"), tr.transcripts_dir(cfg) / f"{session}.jsonl")
        if path.exists():
            tr.remember_dir(cfg, path)
            own = tr.title_of(path)
        title = title or own
        spec["earlier"] = [s for s in [*spec.get("earlier", []), *spec["sessions"]] if s != session][-50:]
        spec["sessions"] = [session]
    if title:
        spec["title"] = title
    cfg.save()
    (cfg.state / "bindings.json").unlink() if (cfg.state / "bindings.json").exists() else None
    print(f"{role} window of \"{task}\": title \"{spec['title']}\", session {session or '-'}")
    if not own:
        print(f"This session has no name yet. Name it with /rename{' (' + spec['title'] + ')' if spec['title'] else ''} and run bind again: then it is still recognised after a restart or a fork, and other sessions can send it messages.")


# ---------- hooks ----------

def ours(hook):
    return SCRIPTS in json.dumps(hook).replace("\\\\", "/")


def without_ours(settings):
    hooks = {}
    for event, groups in (settings.get("hooks") or {}).items():
        kept = [{**g, "hooks": [h for h in g.get("hooks", []) if not ours(h)]} if any(ours(h) for h in g.get("hooks", [])) else g for g in groups]
        kept = [g for g in kept if g.get("hooks")]
        if kept:
            hooks[event] = kept
    rest = {k: v for k, v in settings.items() if k != "hooks"}
    return {**rest, "hooks": hooks} if hooks else rest


def settings_path(root):
    return root / ".claude" / "settings.local.json"


def load_settings(root):
    path = settings_path(root)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as error:
        raise SystemExit(f"{path} is not valid JSON ({error}). Nothing was changed.") from None


def save_settings(cfg, settings):
    path = settings_path(cfg.root)
    if path.exists():
        backup = cfg.home / "backups" / f"settings.local_{datetime.datetime.now():%Y%m%d_%H%M%S_%f}.json"  # no two alike
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        print(f"backup  {backup}")
    write_text(path, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    print(f"changed {path}")


def copy_skill(target):
    """File by file, because hooks of open sessions go on using the old copy in the meantime."""
    files = [p.relative_to(SKILL_DIR) for p in SKILL_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    for name in files:
        replace_file(target / name, (SKILL_DIR / name).read_bytes())
    for path in target.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.relative_to(target) not in files:
            path.unlink()


def install(cfg):
    """Copy the skill into the project and point the hooks at that copy, so that updating or removing the skill breaks nothing."""
    target = cfg.home / "skill"
    settings = without_ours(load_settings(cfg.root))
    if SKILL_DIR != target.resolve():
        copy_skill(target)
        print(f"copied  {target}")
    hook = {"type": "command", "command": sys.executable, "args": [*FLAGS, LAUNCH, "${CLAUDE_PROJECT_DIR}/" + SCRIPTS], "timeout": 30}
    hooks = settings.setdefault("hooks", {})
    for event, matcher in EVENTS.items():
        hooks.setdefault(event, []).append({**({"matcher": matcher} if matcher else {}), "hooks": [hook]})
    save_settings(cfg, settings)
    self_test(cfg)
    if (cfg.root / ".git").exists() and shutil.which("git"):
        ignored = subprocess.run(["git", "-C", str(cfg.root), "check-ignore", "-q", ".claude/settings.local.json"], capture_output=True, creationflags=HIDDEN)
        if ignored.returncode == 1:
            print("NOTE: git does not ignore .claude/settings.local.json here. It holds paths of this computer; add it to .gitignore.")


def self_test(cfg):
    started = time.time()
    problem = hooks_problem(cfg)
    if problem:
        raise SystemExit(f"The hooks do not run as they should: {problem}")
    print(f"hooks run ({(time.time() - started) * 1000:.0f} ms)")


def hooks_problem(cfg):
    """What is wrong with the installed hooks, or an empty string. Ends with running one, the way Claude Code would."""
    hooks = read_json(settings_path(cfg.root), {}).get("hooks") or {}
    for event in EVENTS:
        found = [h for g in hooks.get(event) or [] for h in g.get("hooks", []) if ours(h)]
        if not found:
            return f"the {event} hook is missing from .claude/settings.local.json"
    command = [found[0].get("command") or "", *(a.replace("${CLAUDE_PROJECT_DIR}", str(cfg.root)) for a in found[0].get("args") or [])]
    try:
        result = subprocess.run(command, input='{"hook_event_name": "relay-self-test"}', cwd=cfg.root, capture_output=True, encoding="utf-8", errors="replace", timeout=60, creationflags=HIDDEN)
    except OSError:
        return f"the Python program the hooks use is gone: {command[0]}"
    if result.stdout.strip() != SELF_TEST:
        return f"a hook does not start (exit code {result.returncode}) {result.stderr.strip()[-300:]}".strip()
    return "" if (cfg.home / "skill" / "assets" / "messages.json").is_file() else f"files are missing from {cfg.home / 'skill'}"


def uninstall(cfg):
    settings = load_settings(cfg.root)
    if without_ours(settings) != settings:
        save_settings(cfg, without_ours(settings))
    if cfg.data.get("scheduled"):
        schedule(cfg, "off")
    print(f"The hooks are removed. Your handoff files are untouched. {cfg.home} still holds summaries, logs and copies of your settings; delete it when no session uses it any more.")


# ---------- scheduled task ----------

def task_name(cfg):
    """The name it was registered under, also when the project has been moved since."""
    return (cfg.data.get("scheduled") or {}).get("name") or f"LongTaskRelay-{hashlib.sha256(str(cfg.root).lower().encode()).hexdigest()[:8]}"


def schedule(cfg, action):
    from .resume import find_claude
    done, text = (schedule_windows if sys.platform == "win32" else schedule_cron)(cfg, action, task_name(cfg))
    if done and action == "on":
        claude = find_claude()
        cfg.data["scheduled"] = {"name": task_name(cfg), "since": time.time(), "claude": str(claude) if claude else None}
        text += "" if claude else " But no claude program was found, so it cannot send anything yet."
        cfg.save()
    elif done and action == "off":
        cfg.data.pop("scheduled", None)
        cfg.save()
    print(text)
    if not done:
        raise SystemExit(1)


def quoted(value):
    """A PowerShell string. PowerShell takes curly quotes for straight ones."""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(value)) + "'"


def powershell(text):
    """(worked, what it printed). Encoded, so that paths in any language arrive intact."""
    text = f"$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;try{{{text}}}catch{{$_.Exception.Message;exit 1}}"
    encoded = base64.b64encode(text.encode("utf-16-le")).decode()
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], capture_output=True, encoding="utf-8", errors="replace", creationflags=HIDDEN)
    return result.returncode == 0, result.stdout.strip()


def schedule_windows(cfg, action, name):
    find = f"$t=Get-ScheduledTask | Where-Object TaskName -eq {quoted(name)};"
    if action == "on":
        program = pathlib.Path(sys.executable).with_name("pythonw.exe")  # no console window
        arguments = f'"{cfg.root / SCRIPTS / "relay.py"}" resume'
        done, text = powershell(
            f"$a=New-ScheduledTaskAction -Execute {quoted(program if program.exists() else sys.executable)} -Argument {quoted(arguments)} -WorkingDirectory {quoted(cfg.root)};"
            "$r=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 30);"
            "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;"
            f"Register-ScheduledTask -TaskName {quoted(name)} -Action $a -Trigger $r -Settings $s -Force | Out-Null"
        )
        return done, f"Scheduled task {name} runs every 30 minutes." if done else f"Could not create the scheduled task: {text}"
    if action == "off":
        done, text = powershell(find + "if($t){$t | Unregister-ScheduledTask -Confirm:$false;'removed'}else{'was not there'}")
    else:
        done, text = powershell(find + "if($t){$i=$t | Get-ScheduledTaskInfo;\"$($t.State), last run $($i.LastRunTime), next run $($i.NextRunTime)\"}else{'not set up'}")
    return done, f"Scheduled task {name}: {text}"


def schedule_cron(cfg, action, name):
    if not shutil.which("crontab"):
        return action == "off", "This computer has no crontab."
    listed = subprocess.run(["crontab", "-l"], capture_output=True, encoding="utf-8", errors="surrogateescape", env={**os.environ, "LC_ALL": "C"})
    if listed.returncode and "no crontab" not in listed.stderr.lower():
        return False, f"Could not read the crontab, so nothing was changed: {listed.stderr.strip()}"
    before = listed.stdout.splitlines() if listed.returncode == 0 else []
    others = [line for line in before if not line.endswith(f"# {name}")]
    if action == "status":
        return True, f"crontab entry {name}: {'yes' if others != before else 'not set up'}"
    if action == "off" and others == before:
        return True, f"crontab entry {name}: was not there"
    entry = [f"7,37 * * * * cd {sh(cfg.root)} && {sh(sys.executable)} {sh(SCRIPTS + '/relay.py')} resume >/dev/null 2>&1 # {name}"] if action == "on" else []
    result = subprocess.run(["crontab", "-"], input="\n".join([*others, *entry]) + "\n", capture_output=True, encoding="utf-8", errors="surrogateescape")
    return result.returncode == 0, f"crontab entry {name}: {'runs every 30 minutes' if action == 'on' else 'removed'}" if result.returncode == 0 else f"crontab failed: {result.stderr.strip()}"


def sh(value):
    return "'" + str(value).replace("'", "'\\''").replace("%", "\\%") + "'"
