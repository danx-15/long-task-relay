"""Where things live, the project config, and small file helpers."""
import functools
import json
import os
import pathlib
import re
import shutil
import time

HOME = pathlib.Path(".claude") / "long-task-relay"
SKILL_DIR = pathlib.Path(__file__).resolve().parents[2]
LANGUAGES = ("en", "zh")
DEFAULTS = {
    "remind_at": [0.83, 0.93],  # share of the point where auto-compaction runs, not of the model's window
    "auto_compact_window": None,  # None: work it out from Claude Code's settings
    "transcripts_dir": None,  # None: ~/.claude/projects/<project>
    "resume_model": "haiku",
    "tasks": {},
}


class ConfigError(Exception):
    """Something in config.json has to be corrected by hand."""


def find_root(explicit=None):
    """The project folder: the nearest parent that holds .claude/long-task-relay/config.json."""
    own = SKILL_DIR if SKILL_DIR.parts[-3:] == (*HOME.parts, "skill") else None  # this is the project's own copy
    for start in filter(None, [explicit] if explicit else [own, os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd()]):
        here = pathlib.Path(start).resolve()
        for folder in (here, *here.parents):
            if (folder / HOME / "config.json").is_file():
                return folder
    return None


@functools.lru_cache(maxsize=None)
def norm(path):
    """One spelling for a path, also when it is reached through a link."""
    return os.path.normcase(os.path.realpath(str(path)))


def replace_file(path, data):
    """Write bytes through a temporary file, so that a reader never sees half a file."""
    path = pathlib.Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    if path.exists():
        shutil.copymode(path, tmp)
    for attempt in range(8):  # on Windows this fails while another process has the file open
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02 * 2 ** attempt)
    os.chmod(tmp, 0o600)
    tmp.unlink()
    raise PermissionError(f"Cannot write {path}: it is read-only, or another program is using it. Nothing was changed in it.")


def write_text(path, text):
    replace_file(path, text.encode("utf-8"))


def read_json(path, default):
    """The JSON in a file, or default when the file is missing, damaged, or holds another kind of value."""
    try:
        value = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default
    return value if default is None or isinstance(value, type(default)) else default


def log(home, text):
    """Add a line to the log, unless it only repeats the last one."""
    path = home / "logs" / "relay.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_text(encoding="utf-8", errors="replace").rstrip("\n").endswith("\t" + text):
            return
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{text}\n")
    except OSError:
        pass


def tokens_setting(value):
    """A number of tokens, written the way /autocompact takes it: 400000, 400k, 1M, or 400 for thousands."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmM]?)", str(value).strip()) if value else None
    if not match:
        return None
    tokens = float(match.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[match.group(2).lower()]
    return int(tokens * 1000 if tokens <= 1000 else tokens)


class Config:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.home = self.root / HOME
        self.path = self.home / "config.json"
        self.state = self.home / "state"
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            raise ConfigError(f"{self.path} is not valid JSON: {error}") from None
        self.data = {**DEFAULTS, **(loaded if isinstance(loaded, dict) else {})}
        self.check()

    def check(self):
        shares = self.data["remind_at"]
        numbers = isinstance(shares, list) and shares and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in shares)
        if numbers and all(1 < x < 100 for x in shares):
            shares = [x / 100 for x in shares]  # 83 can only mean 83%
        if not (numbers and all(0 < x < 1 for x in shares)):
            raise ConfigError(f"{self.path}: remind_at has to be a list of shares such as [0.83, 0.93]")
        self.data["remind_at"] = sorted(shares)
        window = self.data["auto_compact_window"]
        if window is not None and (tokens_setting(window) or 0) < 100_000:
            raise ConfigError(f"{self.path}: auto_compact_window has to be null or at least 100000 tokens, as in /autocompact")
        if not isinstance(self.data["tasks"], dict):
            raise ConfigError(f"{self.path}: tasks has to be an object")
        for name, spec in self.data["tasks"].items():
            if not isinstance(spec, dict) or not spec.get("index") or spec.get("language", "en") not in LANGUAGES:
                raise ConfigError(f"{self.path}: task \"{name}\" needs an index and a language ({' or '.join(LANGUAGES)})")

    def save(self):
        write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=2) + "\n")

    def windows(self, task=None):
        """Every session this project looks after: the main window of each task, then its monitor."""
        for name, spec in self.data["tasks"].items():
            if task and name != task:
                continue
            yield Window(self, name, "main", spec)
            if spec.get("monitor"):
                yield Window(self, name, "monitor", {"language": spec.get("language"), **spec["monitor"]})

    def window(self, task=None, role="main"):
        found = [w for w in self.windows(task) if w.role == role]
        if len(found) == 1:
            return found[0]
        names = ", ".join(self.data["tasks"]) or "none"
        raise SystemExit(f"Say which task with --task (configured: {names})." if found else f"No {role} window for {task or 'this project'} (configured tasks: {names}).")

    def log(self, text):
        log(self.home, text)


class Window:
    """One session of a task: the main window that does the work, or the monitor that watches it."""

    def __init__(self, cfg, task, role, spec):
        self.cfg, self.task, self.role = cfg, task, role
        self.language = spec.get("language") or "en"
        self.title = spec.get("title") or ""
        self.sessions = list(spec.get("sessions") or [])
        self.earlier = list(spec.get("earlier") or [])  # sessions it has moved on from
        self.since = spec.get("since")  # when the relay was set up; what was compacted before is not its business
        self.index = self._path(spec.get("index"))
        self.rules = self._path(spec.get("rules"))
        self.decisions = self._path(spec.get("decisions"))
        self.also_read = [self._path(p) for p in spec.get("also_read") or []]
        self.task_dir = self._path(spec.get("task_dir"))

    def _path(self, value):
        return self.cfg.root / value if value else None  # an absolute value wins over root

    @property
    def configured(self):
        return [p for p in (self.index, self.rules, self.decisions, *self.also_read) if p]

    @property
    def missing(self):
        """Handoff files that have been deleted or emptied."""
        return [p for p in self.configured if not p.is_file() or not p.stat().st_size]

    @property
    def must_read(self):
        missing = self.missing
        return [p for p in self.configured if p not in missing]

    @property
    def task_files(self):
        return sorted(self.task_dir.glob("*.md")) if self.task_dir and self.task_dir.is_dir() else []

    def handoff_mtime(self):
        return max((p.stat().st_mtime for p in [*self.must_read, *self.task_files]), default=0.0)

    def title_matches(self, title):
        """The title itself, or the title with one or more " (fork)" added by Claude Code."""
        return bool(self.title and title) and re.fullmatch(re.escape(self.title) + r"( \(fork\))*", title) is not None

    def message(self, which, /, **values):
        """A text from messages.json. Lines that mention something this task does not have (None) are left out."""
        lines = read_json(SKILL_DIR / "assets" / "messages.json", {})[self.language][which]
        text = "\n".join(line for line in lines if not any(value is None and "{" + name + "}" in line for name, value in values.items()))
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        return text
