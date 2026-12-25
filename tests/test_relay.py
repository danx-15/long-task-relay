"""Run with: python -B -m unittest discover -s tests

No network, no Claude Code: the tests write transcripts of their own and run the hooks the way Claude Code would.
"""
import contextlib
import datetime
import io
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "skills" / "long-task-relay" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True  # compiled files contain local paths and do not belong in the repository
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
from relaylib import config, cycle, history, hooks, limits, monitor, resume, setup, transcript as tr  # noqa: E402

HOOK = [sys.executable, "-B", *setup.FLAGS, setup.LAUNCH, str(SCRIPTS)]  # what install writes into the settings, except for -B
SID = "11111111-1111-4111-8111-111111111111"
MODEL = "claude-opus-5-6"
NOW = datetime.datetime.now(datetime.timezone.utc)


def stamp(minutes_ago=0.0):
    return (NOW - datetime.timedelta(minutes=minutes_ago)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def says(text, tokens=1000, ago=0.0, **more):
    return {"type": "assistant", "isSidechain": False, "timestamp": stamp(ago), "message": {"model": MODEL, "content": [{"type": "text", "text": text}], "usage": {"input_tokens": tokens}}, **more}


def calls(name, ago=0.0, tokens=1000, call_id="t1", **args):
    record = says("", tokens, ago)
    record["message"]["content"] = [{"type": "tool_use", "id": call_id, "name": name, "input": args}]
    return record


def read(path, start, count, total, ago=0.0):
    return {"type": "user", "isSidechain": False, "timestamp": stamp(ago), "message": {"content": []},
            "toolUseResult": {"type": "text", "file": {"filePath": str(path), "numLines": count, "startLine": start, "totalLines": total}}}


def shell_output(text, ago=0.0):
    return {"type": "user", "isSidechain": False, "timestamp": stamp(ago), "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": text}]}, "toolUseResult": {"stdout": text}}


def compacted(ago=0.0, trigger="auto", before=966_000):
    return {"type": "system", "subtype": "compact_boundary", "isSidechain": False, "timestamp": stamp(ago), "compactMetadata": {"trigger": trigger, "preTokens": before}}


def user(text, ago=0.0, **more):
    return {"type": "user", "isSidechain": False, "timestamp": stamp(ago), "origin": {"kind": "human"}, "message": {"content": text}, **more}


def titled(title):
    return {"type": "custom-title", "sessionId": SID, "customTitle": title}


def from_monitor(text, ago=0.0):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(ago), "content": f'<cross-session-message from="x">\n{text}\n</cross-session-message>'}


class Project(unittest.TestCase):
    """A project with a full set of handoff files, a config, and an empty transcript folder."""

    lang = "en"
    sizes = (("INDEX.md", 40), ("RULES.md", 10), ("DECISIONS.md", 300))

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="relay test 项目 ")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name).resolve()
        self.logs = self.root / "transcripts"
        self.logs.mkdir()
        base = self.root / "handoff"
        (base / "tasks" / "active").mkdir(parents=True)
        for name, lines in self.sizes:
            (base / name).write_text("".join(f"{name} line {i}\n" for i in range(1, lines + 1)), encoding="utf-8")
        (base / "tasks" / "active" / "paint.md").write_text("# paint\n\n## Status\n\n- fine\n\n## Log\n", encoding="utf-8")
        old = time.time() - 3600
        for path in base.rglob("*.md"):
            os.utime(path, (old, old))
        home = self.root / config.HOME
        home.mkdir(parents=True)
        spec = {"language": self.lang, "title": "Big job", "sessions": [SID], "index": "handoff/INDEX.md", "rules": "handoff/RULES.md", "decisions": "handoff/DECISIONS.md", "also_read": [], "task_dir": "handoff/tasks/active"}
        (home / "config.json").write_text(json.dumps({"transcripts_dir": str(self.logs), "auto_compact_window": 1_000_000, "tasks": {"job": spec}}), encoding="utf-8")
        # Nothing of the computer the tests run on may play a part.
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "DISABLE_"))}
        clean["CLAUDE_CONFIG_DIR"] = str(self.root / "claude home")
        patch = mock.patch.dict(os.environ, clean, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.reload()
        self.index, self.rules, self.decisions = self.window.must_read

    def reload(self, **changes):
        """Read the config again, after changing the task."""
        path = self.root / config.HOME / "config.json"
        if changes:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["tasks"]["job"].update(changes)
            path.write_text(json.dumps(data), encoding="utf-8")
        self.cfg = config.Config(self.root)
        self.window = self.cfg.window()

    def user_settings(self, **values):
        path = self.root / "claude home" / "settings.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")

    def age_files(self, minutes):
        when = time.time() - minutes * 60
        for path in (self.root / "handoff").rglob("*.md"):
            os.utime(path, (when, when))

    def run_hook(self, data, **more):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        return subprocess.run(HOOK, input=data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), capture_output=True, encoding="utf-8", env=env, timeout=60, **more)

    def relay(self, *args):
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / "relay.py"), "--root", str(self.root), *args], capture_output=True, encoding="utf-8", timeout=60)

    def transcript(self, *records, sid=SID):
        path = self.logs / f"{sid}.jsonl"
        with open(path, "ab") as fh:
            for record in records:
                fh.write(record if isinstance(record, bytes) else json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
        return path

    def fire(self, event, sid=SID, **more):
        """What the hook answers: plain text, or the context it adds."""
        data = {"hook_event_name": event, "session_id": sid, "transcript_path": str(self.logs / f"{sid}.jsonl"), **more}
        out = hooks.run(config.Config(self.root), data)
        if out and out.startswith("{"):
            answer = json.loads(out)["hookSpecificOutput"]
            self.assertEqual(answer["hookEventName"], event)
            return answer["additionalContext"]
        return out

    def read_everything(self, ago=0.0):
        return [read(self.index, 1, 40, 40, ago), read(self.rules, 1, 10, 10, ago), read(self.decisions, 1, 150, 300, ago), read(self.decisions, 151, 150, 300, ago)]

    def problems(self):
        path = tr.current(self.window, self.logs)
        return dict(monitor.session_problems(self.cfg, self.window, monitor.read_cycle(self.cfg, self.window, path)))


class Reminders(Project):
    def test_first_and_last_reminder_once_each(self):
        self.transcript(says("hi", 700_000))
        self.assertIsNone(self.fire("PostToolUse", tool_name="Bash"))
        self.transcript(says("more", 810_000))
        first = self.fire("PostToolUse", tool_name="Bash")
        self.assertIn("[relay:remind-1]", first)
        self.assertIn("810K", first)
        self.assertIn(str(self.index), first)
        self.assertIsNone(self.fire("PostToolUse", tool_name="Bash"))
        self.index.write_text("changed\n", encoding="utf-8")
        self.transcript(says("more", 905_000))
        last = self.fire("PostToolUse", tool_name="Bash")
        self.assertIn("[relay:remind-2]", last)
        self.assertIn("last reminder", last)
        self.assertIsNone(self.fire("PostToolUse", tool_name="Bash"))

    def test_only_the_last_one_when_usage_jumps(self):
        self.transcript(says("hi", 950_000))
        only = self.fire("PostToolUse")
        self.assertIn("[relay:remind-2]", only)
        self.assertNotIn("the earlier reminder", only, "there was none")
        self.assertIsNone(self.fire("PostToolUse"))

    def test_small_window(self):
        """Right after a compaction much of it is full already; that alone is no reason for a reminder."""
        config.write_text(self.cfg.path, json.dumps({**self.cfg.data, "auto_compact_window": 100_000}))
        self.transcript(compacted(), says("back", 57_000), *self.read_everything(), says("on", 61_000))
        self.assertIsNone(self.fire("PostToolUse"))
        self.transcript(says("on", 63_000))
        self.assertIn("remind-2", self.fire("PostToolUse"))

    def test_parallel_hooks_send_one_message(self):
        self.transcript(says("hi", 810_000))
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        data = json.dumps({"hook_event_name": "PostToolUse", "session_id": SID, "transcript_path": str(self.logs / f"{SID}.jsonl"), "tool_name": "Bash"})
        for _ in range(2):
            running = [subprocess.Popen(HOOK, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8", env=env) for _ in range(8)]
            time.sleep(0.5)  # all of them have started and wait for their input
            for process in running:
                process.stdin.write(data)
            for process in running:
                process.stdin.close()
            answers = [process.stdout.read() for process in running]
            for process in running:
                process.stdout.close()
                process.wait(timeout=60)
            self.assertEqual(sum("remind-1" in a for a in answers), 1 if _ == 0 else 0, answers)

    def test_ignored_reminder_comes_back_at_the_end_of_the_turn(self):
        self.transcript(says("hi", 810_000))
        self.fire("PostToolUse")
        self.assertIsNone(self.fire("Stop", stop_hook_active=True))
        self.assertIn("[relay:late-remind-1]", self.fire("Stop"))
        self.assertIsNone(self.fire("Stop"))

    def test_no_complaint_when_the_files_were_updated_just_before(self):
        self.age_files(1)
        self.transcript(says("hi", 810_000))
        self.assertIn("remind-1", self.fire("PostToolUse"))
        self.assertIsNone(self.fire("Stop"))

    def test_nothing_more_once_the_files_were_updated(self):
        self.transcript(says("hi", 810_000))
        self.fire("PostToolUse")
        self.index.write_text("changed\n", encoding="utf-8")
        later = time.time() + 2
        os.utime(self.index, (later, later))
        self.assertIsNone(self.fire("Stop"))

    def test_new_round_after_a_compaction(self):
        self.transcript(says("hi", 950_000))
        self.fire("PostToolUse")
        self.transcript(compacted(), says("back", 60_000), *self.read_everything())
        self.assertIsNone(self.fire("PostToolUse"))
        self.transcript(says("working", 815_000))
        self.assertIn("[relay:remind-1]", self.fire("PostToolUse"))

    def test_subagents_and_strangers_are_left_alone(self):
        self.transcript(says("hi", 950_000))
        self.assertIsNone(self.fire("PostToolUse", agent_id="a1"))
        self.transcript(says("hi", 950_000), sid="other")
        self.assertIsNone(self.fire("PostToolUse", sid="other"))
        self.assertIsNone(self.fire("PreCompact", sid="other", trigger="auto"))


    def test_before_the_user_leaves_a_long_conversation_alone(self):
        self.age_files(30)
        self.transcript(says("hi", 250_000))
        self.assertIsNone(self.fire("Stop"), "the files are fresh enough")
        self.age_files(90)
        self.assertIsNone(self.fire("PostToolUse"), "only at the end of a turn")
        self.assertIn("[relay:idle-1]", self.fire("Stop"))
        self.assertIn("[relay:late-idle-1]", self.fire("Stop"))
        self.assertIsNone(self.fire("Stop"))

    def test_no_idle_reminder_when_it_is_switched_off_or_too_early(self):
        self.age_files(90)
        self.transcript(says("hi", 100_000))
        self.assertIsNone(self.fire("Stop"))
        self.transcript(says("hi", 250_000))
        self.user_settings(idleCompaction=False)
        self.assertIsNone(self.fire("Stop"))
        self.user_settings(autoCompactEnabled=False)
        self.assertIsNone(self.fire("Stop"))

    def test_window_size_from_the_hook_reaches_the_monitor(self):
        self.reload()
        config.write_text(self.cfg.path, json.dumps({**self.cfg.data, "auto_compact_window": None}))
        self.reload()
        record = says("hi", 150_000)
        record["message"]["model"] = "claude-opus-4-6"
        self.transcript(record)
        self.assertIsNone(self.fire("PostToolUse", model="claude-opus-4-6[1m]", context_window={"context_window_size": 1_000_000}))
        self.assertEqual(self.problems(), {})


class AfterCompaction(Project):
    def test_session_start_lists_every_line_range(self):
        self.transcript(says("hi", 900_000), compacted())
        text = self.fire("SessionStart", source="compact")
        for path, lines in ((self.index, 40), (self.rules, 10), (self.decisions, 300)):
            self.assertIn(f"{path} ({lines} lines): 1-{lines}", text)
        self.assertIn(str(self.window.task_dir), text)
        self.assertIsNone(self.fire("SessionStart", source="startup"))

    def test_the_command_for_what_the_user_said_begins_at_the_last_answer(self):
        done = says("done", 900_000, ago=90)
        done["message"]["stop_reason"] = "end_turn"
        self.transcript(done, user("one more thing", ago=80), says("step", 900_000, ago=70), compacted())
        when = (NOW - datetime.timedelta(minutes=90)).astimezone()
        self.assertIn(f'digest --task job --only user --since "{when:%Y-%m-%d %H:%M}"', self.fire("SessionStart", source="compact"))

    def test_reading_everything_is_enough(self):
        self.transcript(compacted(), says("ok"), *self.read_everything(), calls("Read", file_path=str(self.window.task_files[0])))
        self.assertIsNone(self.fire("Stop"))

    def test_partial_reading_is_noticed(self):
        self.transcript(compacted(), says("ok"), read(self.index, 1, 40, 40), read(self.rules, 1, 10, 10), read(self.decisions, 1, 100, 300))
        text = self.fire("Stop")
        self.assertIn("[relay:reread-1]", text)
        self.assertIn(f"{self.decisions}: 101-300 (of 300)", text)
        self.assertNotIn(str(self.rules), text)

    def test_the_end_of_a_long_file_counts(self):
        """The newest entries are the last ones."""
        self.transcript(compacted(), says("ok"), *self.read_everything()[:2], read(self.decisions, 1, 1188, 1200))
        self.assertIn("1189-1200 (of 1200)", self.fire("Stop"))

    def test_parallel_calls_use_up_one_reminder_only(self):
        self.transcript(compacted(ago=2), *[calls("Bash", ago=1, command="make")] * 4)
        self.assertEqual(sum("reread" in str(self.fire("PostToolUse", tool_name="Bash")) for _ in range(4)), 1)
        for name in ("a", "b", "c"):  # it goes on without reading
            self.transcript(calls("Bash", ago=-1, command=name))
        self.assertIn("reread-2", self.fire("PostToolUse", tool_name="Bash"))

    def test_the_missing_lines_are_named(self):
        self.transcript(compacted(), says("ok"), *self.read_everything()[:2], read(self.decisions, 1, 100, 300), read(self.decisions, 201, 100, 300))
        self.assertIn("101-200 (of 300)", self.fire("Stop"))

    def test_reminders_go_on_when_reading_was_refused(self):
        self.transcript(compacted(), says("ok", 60_000))
        self.assertIn("reread-1", self.fire("Stop"))
        self.assertIn("reread-2", self.fire("Stop"))
        self.transcript(says("working", 810_000))
        self.assertIn("[relay:remind-1]", self.fire("PostToolUse"))

    def test_compactions_before_the_setup_do_not_count(self):
        self.reload(since=(NOW - datetime.timedelta(minutes=10)).isoformat())
        self.transcript(compacted(ago=100), says("ok", 60_000, ago=99))
        self.assertIsNone(self.fire("Stop"))
        shown = self.relay("status").stdout
        self.assertIn("before the relay was set up", shown)
        self.assertNotIn("read in full", shown)
        self.transcript(compacted(ago=5), says("ok", 60_000, ago=4))
        self.assertIn("reread-1", self.fire("Stop"))

    def test_a_new_session_that_takes_over_has_to_read(self):
        self.transcript(titled("Big job"), says("hello"), sid="fresh")
        self.assertIn("reread-1", self.fire("Stop", sid="fresh"))
        self.transcript(titled("Big job"), {**says("copied"), "forkedFrom": {"sessionId": SID}}, says("on"), sid="fork")
        self.assertIsNone(self.fire("Stop", sid="fork"), "a fork still has the conversation")

    def test_a_condensed_file_is_counted_anew(self):
        self.transcript(compacted(), says("ok"), *self.read_everything()[:2], read(self.decisions, 1, 200, 300), read(self.decisions, 1, 60, 120))
        self.assertIn("61-120 (of 120)", self.fire("Stop"))
        self.transcript(read(self.decisions, 61, 60, 120))
        self.assertNotIn("reread", str(self.fire("Stop")))

    def test_lines_that_begin_with_a_time(self):
        self.rules.write_text("".join(f"14:{i:02d} rule number {i}\n" for i in range(10)), encoding="utf-8")
        self.transcript(compacted(), says("ok"), read(self.index, 1, 40, 40), shell_output(self.rules.read_text(encoding="utf-8")), *self.read_everything()[2:])
        self.assertNotIn("reread", str(self.fire("Stop")))

    def test_missing_and_empty_files_are_reported(self):
        self.index.unlink()
        self.rules.write_text("", encoding="utf-8")
        self.transcript(says("hi", 900_000), compacted())
        text = self.fire("SessionStart", source="compact")
        for path in (self.index, self.rules):
            self.assertIn(f"- {path}", text.split("missing or empty")[1])
        self.assertIn(f"{self.decisions} (300 lines)", text)
        self.assertIn("missing or empty", self.relay("status").stdout)
        self.decisions.unlink()
        self.assertIn("missing or empty", self.fire("SessionStart", source="compact"))
        self.assertIsNotNone(self.fire("PreCompact", trigger="auto"))

    def test_not_interrupted_while_reading(self):
        self.transcript(compacted(), calls("Read", file_path=str(self.index)), read(self.index, 1, 40, 40), calls("Bash", command="date"), calls("Bash", command="wc"))
        self.assertIsNone(self.fire("PostToolUse", tool_name="Bash"))
        self.transcript(calls("Bash", command="make"))
        self.assertIn("reread-1", self.fire("PostToolUse", tool_name="Bash"))

    def test_gives_up_after_two_nudges(self):
        self.transcript(compacted(), says("ok"))
        self.assertIn("reread-1", self.fire("Stop"))
        self.assertIn("reread-2", self.fire("Stop"))
        self.assertIsNone(self.fire("Stop"))

    def test_lines_read_with_a_shell_command_count(self):
        body = self.decisions.read_text(encoding="utf-8").splitlines()
        numbered = "\n".join(f"{i:6}\t{line}" for i, line in enumerate(body, 1))
        self.transcript(compacted(), says("ok"), read(self.index, 1, 40, 40), shell_output(self.rules.read_text(encoding="utf-8")), shell_output(numbered))
        self.assertIsNone(self.fire("Stop"))

    def test_a_chance_match_does_not_count(self):
        self.transcript(compacted(), says("ok"), *self.read_everything()[1:], shell_output("total 3\nINDEX.md line 7\nok"))
        self.assertIn(f"{self.index}: 1-40 (of 40)", self.fire("Stop"))

    def test_growing_files_do_not_undo_what_was_read(self):
        self.transcript(compacted(), says("ok"), *self.read_everything(), read(self.decisions, 390, 11, 400), calls("Read", file_path=str(self.window.task_files[0])))
        self.assertIsNone(self.fire("Stop"))

    def test_hook_input_counts_before_the_transcript_catches_up(self):
        self.transcript(compacted(), says("ok"), *self.read_everything()[:-1])
        response = read(self.decisions, 151, 150, 300)["toolUseResult"]
        self.fire("PostToolUse", tool_name="Read", tool_response=response)
        self.assertNotIn("reread", str(self.fire("Stop")))

    def test_working_without_opening_a_task_file(self):
        self.transcript(compacted(), says("ok"), *self.read_everything(), *[calls("Bash", command="make")] * 3)
        self.assertIn("[relay:open-task]", self.fire("PostToolUse"))
        self.assertIsNone(self.fire("PostToolUse"))

    def test_correcting_the_handoff_files_is_not_working(self):
        self.transcript(compacted(), says("ok"), *self.read_everything(), *[calls("Edit", file_path=str(self.decisions))] * 4)
        self.assertIsNone(self.fire("PostToolUse"))

    def test_opening_a_task_file_with_a_shell_command(self):
        self.transcript(compacted(), says("ok"), *self.read_everything(), calls("Bash", command="cat handoff/tasks/active/*.md"), *[calls("Bash", command="make")] * 3)
        self.assertIsNone(self.fire("PostToolUse"))

    def test_task_folder_right_below_the_project(self):
        (self.root / "tasks").mkdir()
        (self.root / "tasks" / "paint.md").write_text("# paint\n", encoding="utf-8")
        self.reload(task_dir="tasks")
        self.transcript(compacted(), says("ok"), *self.read_everything(), calls("Bash", command="cat tasks/paint.md"), *[calls("Bash", command="make")] * 3)
        self.assertIsNone(self.fire("PostToolUse"))

    def test_files_that_would_fill_the_context_are_left_out(self):
        for big in (self.decisions, self.index):  # also when it is the first one, or the only one
            with self.subTest(big.name):
                before = big.read_text(encoding="utf-8")
                big.write_text("a long line of text about nothing at all\n" * 60_000, encoding="utf-8")
                self.transcript(says("hi", 900_000), compacted())
                text = self.fire("SessionStart", source="compact")
                kept, left = text.split("split or condensed")
                self.assertIn("RULES.md", kept)
                self.assertRegex(left, re.escape(str(big)) + r" \(~\d+K tokens; read at least lines 1-\d+\)")
                self.assertIn("too long to be read in full", self.relay("status").stdout)
                self.assertIn("Too long to read in full", self.relay("plan").stdout)
                big.write_text(before, encoding="utf-8")

    def test_precompact_and_postcompact(self):
        self.transcript(says("hi"))
        text = self.fire("PreCompact", trigger="auto")
        self.assertIn(str(self.index), text)
        self.assertLess(len(text), 10_000)
        self.assertIsNone(self.fire("PostCompact", trigger="auto", compact_summary="what happened"))
        saved = list((self.cfg.home / "summaries").glob("job_main_*_auto.md"))
        self.assertIn("what happened", saved[0].read_text(encoding="utf-8"))


class ChineseMessages(Project):
    lang = "zh"

    def test_through_a_real_process(self):
        self.transcript(says("hi", 810_000))
        done = self.run_hook({"hook_event_name": "PostToolUse", "session_id": SID, "transcript_path": str(self.logs / f"{SID}.jsonl"), "tool_name": "Bash"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("接力提醒", json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_same_texts_in_both_languages(self):
        texts = json.loads((config.SKILL_DIR / "assets" / "messages.json").read_text(encoding="utf-8"))
        self.assertEqual(set(texts["en"]), set(texts["zh"]))
        for key in texts["en"]:
            fields = [set(re.findall(r"\{(\w+)\}", "\n".join(texts[lang][key]))) for lang in ("en", "zh")]
            self.assertEqual(*fields, key)
        folders = [{p.name for p in (config.SKILL_DIR / "assets" / lang).iterdir()} for lang in ("en", "zh")]
        self.assertEqual(*folders)


class HookNeverFails(Project):
    def test_garbage_in_nothing_out(self):
        self.transcript(b"\xff\xfe not json\n", b'{"type":"assistant"}\n', b"[]\n", b'{"type":"assistant","isSidechain":false,"message":null}\n')
        good = {"session_id": SID, "transcript_path": str(self.logs / f"{SID}.jsonl")}
        for data in ("", "{", "[]", {**good, "hook_event_name": "Stop"}, {**good, "hook_event_name": "PostToolUse", "tool_name": "Read", "tool_response": "error"}, {"hook_event_name": "PostToolUse"}):
            done = self.run_hook(data)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), data)

    def test_files_in_the_current_folder_are_not_run(self):
        """A hook runs wherever Claude has gone to with cd, and that may be somebody else's folder."""
        folder = self.root / "downloaded"
        folder.mkdir()
        for name in ("json.py", "types.py", "re.py", "os.py"):
            (folder / name).write_text("open('was_run', 'w').close()\nraise SystemExit(2)\n", encoding="utf-8")
        self.transcript(says("hi", 950_000))
        done = self.run_hook({"hook_event_name": "PostToolUse", "session_id": SID, "transcript_path": str(self.logs / f"{SID}.jsonl")}, cwd=folder)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("remind-2", done.stdout)
        self.assertFalse((folder / "was_run").exists())

    def test_missing_or_broken_scripts_block_nothing(self):
        """Python exits with 2 when a script is gone, and Claude Code reads 2 as: block the compaction."""
        broken = self.root / "broken" / "relaylib"
        broken.mkdir(parents=True)
        (broken / "__init__.py").write_text("", encoding="utf-8")
        (broken / "hooks.py").write_text("def half a fil", encoding="utf-8")
        for folder in (self.root / "nowhere", broken.parent):
            done = subprocess.run([*HOOK[:-1], str(folder)], input="{}", capture_output=True, encoding="utf-8", timeout=60)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_a_broken_config_is_logged_once_and_explained(self):
        good = self.cfg.path.read_text(encoding="utf-8")
        log = self.cfg.home / "logs" / "relay.log"
        data = json.loads(good)
        for bad, reason in ((good[:-3], "not valid JSON"), (json.dumps({**data, "remind_at": []}), "remind_at"), (json.dumps({**data, "auto_compact_window": 5}), "auto_compact_window"), (json.dumps({**data, "tasks": {"job": {**data["tasks"]["job"], "language": "xx"}}}), "language")):
            with self.subTest(reason):
                log.unlink() if log.exists() else None
                self.cfg.path.write_text(bad, encoding="utf-8")
                for _ in range(2):
                    self.assertEqual(self.run_hook({"hook_event_name": "Stop", "session_id": SID}).returncode, 0)
                self.assertEqual(log.read_text(encoding="utf-8").count(reason), 1)
                shown = self.relay("status")
                self.assertIn(reason, shown.stderr)
                self.assertNotIn("Traceback", shown.stderr)

    def test_percentages_and_sizes_as_people_write_them(self):
        config.write_text(self.cfg.path, json.dumps({**self.cfg.data, "remind_at": [93, 83], "auto_compact_window": 500}))
        self.reload()
        self.assertEqual(limits.reminders(self.cfg, {"floor": 50_000}, limits.compact_point(self.cfg, MODEL)), [("remind-1", int(467_000 * 0.83)), ("remind-2", int(467_000 * 0.93))])

    def test_state_written_by_another_version(self):
        self.transcript(compacted(ago=20), says("ok", ago=19), calls("Bash", ago=18, command="make"))
        self.assertIn("unread", self.problems())
        store = self.cfg.state / "monitor" / f"{SID}.json"
        config.write_text(store, json.dumps({**config.read_json(store, {}), "version": "0.0.1", "read_all": True, "sent": 5}))
        self.assertIn("unread", self.problems())

    def test_damaged_state_files(self):
        self.transcript(titled("Big job"), says("hi", 810_000), sid="named")
        for name in ("bindings.json", "hooks/named.json"):
            for damage in ("null", "[]", "{", '{"named": 5}'):
                config.write_text(self.cfg.state / name, damage)
                self.fire("PostToolUse", sid="named")
        self.assertNotIn("failed", (self.cfg.home / "logs" / "relay.log").read_text(encoding="utf-8"))

    def test_random_records(self):
        """Whatever a transcript holds, taking it in piece by piece gives the same result as all at once, and never fails."""
        rng = random.Random(7)
        values = [None, True, 3, "text", [], {}, [None], {"content": None}, {"content": [None, 5, {"type": "text"}]}, stamp()]
        for round_ in range(15):
            sid = f"random-{round_}"
            records = []
            for _ in range(rng.randrange(5, 40)):
                record = rng.choice([says("x", rng.randrange(1, 10**6)), compacted(), read(rng.choice([self.index, self.decisions]), rng.randrange(1, 300), rng.randrange(0, 200), 300), calls("Read", file_path=str(self.index)), calls("Bash", command="x"), user("hello"), from_monitor("[relay:remind-1] x"), shell_output("a\nb\nc\nd")])
                record = json.loads(json.dumps(record))
                if rng.random() < 0.4:
                    record[rng.choice(["type", "message", "origin", "attachment", "toolUseResult", "timestamp", "isSidechain", "compactMetadata", "content"])] = rng.choice(values)
                records.append(record)
            whole = cycle.Cycle(self.root / "a.json", self.transcript(b"", sid=sid), self.window)
            pieces = cycle.Cycle(self.root / "b.json", self.logs / f"{sid}.jsonl", self.window)
            for record in records:
                raw = json.dumps(record).encode() + b"\n"
                cut = rng.randrange(len(raw))
                for part in (raw[:cut], raw[cut:]):
                    self.transcript(part, sid=sid)
                    pieces.advance(limits.needed(self.cfg, self.window, pieces))
            whole.advance(limits.needed(self.cfg, self.window, whole))
            self.assertEqual({**whole.data, "updated": 0, "previous": 0}, {**pieces.data, "updated": 0, "previous": 0})


class Arithmetic(Project):
    def test_ranges_against_a_plain_set(self):
        rng = random.Random(1)
        for _ in range(300):
            ranges, lines = [], set()
            for _ in range(rng.randrange(1, 12)):
                start = rng.randrange(1, 60)
                end = start + rng.randrange(0, 20)
                ranges = cycle.merge(ranges, start, end)
                lines |= set(range(start, end + 1))
            self.assertEqual({n for a, b in ranges for n in range(a, b + 1)}, lines)
            total = rng.randrange(1, 90)
            self.assertEqual({n for a, b in cycle.gaps(ranges, total) for n in range(a, b + 1)}, set(range(1, total + 1)) - lines)

    def test_batches_cover_every_line_once(self):
        rng = random.Random(2)
        path = self.root / "long.md"
        for _ in range(40):
            count = rng.randrange(0, 400)
            path.write_text("".join(rng.choice(["", "短", "word "]) * rng.randrange(0, 4000) + "\n" for _ in range(count)), encoding="utf-8")
            parts = limits.batches(path)
            self.assertEqual([n for a, b, _ in parts for n in range(a, b + 1)], list(range(1, count + 1)))
            self.assertTrue(all(cost <= limits.BATCH or a == b for a, b, cost in parts))

    def test_where_compaction_runs(self):
        self.cfg.data["auto_compact_window"] = None
        point = lambda *args, **more: limits.compact_point(self.cfg, *args, **more)
        self.assertEqual(point(MODEL), 367_000)  # the default on models with a 1M window
        self.assertEqual(point(MODEL, usage=500_000), 967_000)
        self.assertEqual(point("claude-opus-4-5"), 167_000)
        self.assertEqual(point("claude-opus-4-6[1m]"), 967_000)
        self.assertEqual(point("claude-opus-4-6", size=1_000_000), 967_000)
        self.user_settings(autoCompactWindow=300_000, modelSettings={MODEL: {"autoCompactWindow": 1_000_000}, "claude-haiku-5-5": {"autoCompactWindow": 200_000}})
        self.assertEqual(point(MODEL), 967_000)
        self.assertEqual(point("claude-sonnet-5-6"), 267_000)
        self.assertEqual(point("us.anthropic.claude-haiku-5-5-20261001-v1:0"), 167_000)
        with mock.patch.dict(os.environ, CLAUDE_CODE_AUTO_COMPACT_WINDOW="500k"):
            self.assertEqual(point(MODEL), 467_000)
        with mock.patch.dict(os.environ, CLAUDE_CODE_DISABLE_1M_CONTEXT="1"):
            self.assertEqual(point(MODEL), 167_000)
        with mock.patch.dict(os.environ, DISABLE_AUTO_COMPACT="1"):
            self.assertEqual(point("claude-sonnet-5-6"), 967_000)
        self.assertEqual([limits.native_1m(m) for m in ("claude-fable-5-2", "claude-opus-4-6", "claude-opus-4-7", "claude-haiku-5-5", "claude-sonnet-4-6", "claude-opus-4-20250514")], [True, False, True, True, False, False])


class Sessions(Project):
    def test_follows_the_window_by_name(self):
        self.reload(sessions=[])
        window = self.window
        self.transcript(titled("Big job"), says("old", ago=300), sid="first")
        second = self.transcript(titled("Big job (fork)"), says("new", ago=5), sid="second")
        self.transcript(titled("Big job, other"), says("x", ago=1), sid="third")
        first = self.logs / "first.jsonl"
        os.utime(first)  # closing a window writes to its file without anyone speaking in it
        self.assertEqual(tr.current(window, self.logs), second)

    def test_follows_forks_of_a_window_without_a_name(self):
        self.reload(title="")
        window = self.window
        self.transcript(says("start", ago=300))
        self.transcript({**says("copied", ago=300), "forkedFrom": {"sessionId": SID}}, says("on", ago=200), sid="child")
        last = self.transcript({**says("copied", ago=200), "forkedFrom": {"sessionId": "child"}}, says("on", ago=2), sid="grandchild")
        self.assertEqual(tr.current(window, self.logs), last)
        self.assertIn("handoff", self.fire("PreCompact", sid="grandchild", trigger="auto"))

    def test_a_session_it_moved_on_from_is_left_alone(self):
        self.reload(sessions=["new"], earlier=[SID])
        self.transcript(titled("Big job"), says("still here", 950_000, ago=1))
        new = self.transcript(titled("Big job"), says("hi", ago=5), sid="new")
        for event in ("PostToolUse", "Stop", "Stop"):
            self.assertIsNone(self.fire(event))
        self.assertEqual(tr.current(self.window, self.logs), new)
        rows = history.collect(self.cfg, self.window, NOW.astimezone() - datetime.timedelta(hours=1), NOW.astimezone() + datetime.timedelta(hours=1))
        self.assertEqual([r[3] for r in rows], ["hi", "still here"])

    def test_the_folder_of_the_transcripts_is_taken_from_the_hook(self):
        """The name of that folder is worked out from the project's path, and Claude Code may do it differently."""
        config.write_text(self.cfg.path, json.dumps({**self.cfg.data, "transcripts_dir": None}))
        self.transcript(titled("Big job"), says("hi", 100_000))
        self.fire("PostToolUse")
        self.assertIn("100K tokens", self.relay("status").stdout)

    def test_hook_recognises_a_new_session_by_title(self):
        self.transcript(titled("Big job (fork)"), {**says("copied"), "forkedFrom": {"sessionId": SID}}, says("hi", 950_000), sid="new")
        self.assertIn("remind-2", self.fire("PostToolUse", sid="new"))

    def test_boundary_far_from_the_end(self):
        filler = {"type": "note", "text": "x" * 1_000_000}
        path = self.transcript(compacted(ago=90), says("a"), compacted(ago=60), *[filler] * 18, shell_output('they wrote "compact_boundary" here'), says("b"))
        with open(path, "rb") as fh:
            fh.seek(tr.last_boundary_offset(path))
            self.assertEqual(tr.when(json.loads(fh.readline())), tr.when(compacted(ago=60)))


class Monitor(Project):
    def test_quiet_when_all_is_well(self):
        self.transcript(compacted(ago=30), says("ok", ago=29), *self.read_everything(ago=28))
        self.assertEqual(self.problems(), {})

    def test_reminder_that_never_arrived(self):
        self.transcript(says("hi", 810_000, ago=3))
        text = self.problems()["reminder-missing"]
        self.assertIn("SEND", text)
        self.assertIn("[relay:remind-1]", text)
        self.transcript(from_monitor(text, ago=2))
        self.assertEqual(self.problems(), {})

    def test_reminder_without_effect(self):
        self.transcript(says("hi", 810_000, ago=30), from_monitor("[relay:remind-1] update", ago=25))
        self.assertIn("late-remind-1", self.problems()["not-updated"])
        self.transcript(from_monitor("[relay:late-remind-1] update", ago=12))
        self.assertIn("TELL_USER", self.problems()["still-not-updated"])
        self.index.write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.problems(), {})

    def test_not_read_after_a_compaction(self):
        self.transcript(compacted(ago=3), says("ok", ago=2))
        self.assertEqual(self.problems(), {}, "it gets some minutes to read")
        self.transcript(compacted(ago=20), says("ok", ago=19), read(self.index, 1, 40, 40, ago=18), calls("Bash", ago=17, command="make"))
        self.assertIn(f"{self.decisions}: 1-300 (of 300)", self.problems()["unread"])

    def test_stopped_in_the_middle_of_reading(self):
        self.transcript(compacted(ago=20), calls("Read", ago=4, file_path=str(self.decisions)), read(self.decisions, 1, 300, 300, ago=4))
        self.assertEqual(self.problems(), {}, "it may still be reading")
        self.transcript(compacted(ago=20), calls("Read", ago=18, file_path=str(self.decisions)), read(self.decisions, 1, 300, 300, ago=18), says("done", ago=17))
        self.assertIn(f"{self.index}: 1-40 (of 40)", self.problems()["unread"])

    def test_nothing_after_a_manual_compaction_while_the_user_is_away(self):
        self.transcript(compacted(ago=200, trigger="manual"), user("summary", ago=200, isCompactSummary=True))
        self.assertEqual(self.problems(), {})

    def test_status_prints_and_repeats_nothing(self):
        self.transcript(titled("Big job"), says("hi", 100_000))
        self.index.write_text("| a | " + "long " * 300 + "|\n", encoding="utf-8")
        first, second = self.relay("status"), self.relay("status")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertRegex(first.stdout, "ACTION: TELL_USER 1 table rows")
        self.assertRegex(second.stdout, "reported before: 1 table rows")

    def test_status_names_a_limit_and_a_new_title(self):
        self.transcript(titled("Another name"), says("You've hit your weekly limit · resets Dec 27, 1am", 0, isApiErrorMessage=True, error="rate_limit"))
        shown = self.relay("status").stdout
        self.assertIn("the main window has stopped: another usage limit", shown)
        self.assertIn('is now called "Another name"', shown)
        self.transcript(says("Nothing was sent: sign in again.", 0, isApiErrorMessage=True, error="invalid_request"))
        self.assertIn("the main window has stopped: an error, which is up to the user: Nothing was sent", self.relay("status").stdout)

    def test_what_a_round_leaves_behind(self):
        """Judged by the time of the files, also when nobody looked before the compaction."""
        self.transcript(says("hi", 810_000, ago=50), from_monitor("[relay:remind-1] x", ago=40), from_monitor("[relay:remind-2] x", ago=30), compacted(ago=20), says("on", ago=19))
        for age, expected in ((60, False), (25, True), (5, None)):
            self.age_files(age)
            path = tr.current(self.window, self.logs)
            (self.cfg.state / "monitor" / f"{SID}.json").unlink() if (self.cfg.state / "monitor").exists() else None
            found = cycle.Cycle(self.root / f"{age}.json", path, self.window)
            found.data["pos"] = 0
            found.advance(limits.needed(self.cfg, self.window, found))
            self.assertIs(found["previous"]["updated"], expected, age)

    def watch(self, during=lambda: None, **options):
        """What the watcher says when it stops, with its clock running fast."""
        interval, monitor.INTERVAL = monitor.INTERVAL, 0.05
        self.addCleanup(setattr, monitor, "INTERVAL", interval)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            thread = threading.Thread(target=monitor.watch, args=(self.cfg, self.window), kwargs=options, daemon=True)
            thread.start()
            time.sleep(0.4)
            during()
            thread.join(timeout=20)
        self.assertFalse(thread.is_alive())
        return said.getvalue()

    def test_watcher_stays_quiet_without_a_reason(self):
        self.transcript(titled("Big job"), says("hi", 100_000))
        self.assertIn("EVENT=WAKE", self.watch(wake_after=1))

    def test_watcher_ends_with_the_session_that_started_it(self):
        self.transcript(titled("Big job"), says("hi", 100_000))
        claude = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
        with mock.patch.dict(os.environ, CLAUDE_PID=str(claude.pid)):
            def close():
                claude.kill()
                claude.wait(timeout=20)
            self.assertIn("EVENT=WAKE", self.watch(wake_after=1))
            self.assertIn("EVENT=CLOSED", self.watch(close))
        self.assertEqual(config.read_json(monitor.watch_store(self.cfg, self.window), {}).get("beat"), 0)

    def test_newer_watcher_takes_over(self):
        self.transcript(titled("Big job"), says("hi", 100_000))
        take_over = lambda: config.write_text(monitor.watch_store(self.cfg, self.window).with_suffix(".owner"), "someone newer")
        self.assertIn("EVENT=REPLACED", self.watch(take_over))

    def test_watcher_follows_when_the_window_gets_another_name(self):
        self.transcript(titled("Big job"), says("hi", 100_000, ago=9))
        self.transcript(titled("Second half"), {**says("copied"), "forkedFrom": {"sessionId": SID}}, says("on", 100_000), sid="new")

        def move():
            data = json.loads(self.cfg.path.read_text(encoding="utf-8"))
            data["tasks"]["job"].update(title="Second half", sessions=["new"], earlier=[SID])
            config.write_text(self.cfg.path, json.dumps(data))
        self.assertIn("EVENT=SWITCHED the main window continues in another session: new", self.watch(move))

    def test_watcher_reports_a_new_session_and_a_problem_once(self):
        self.transcript(titled("Big job"), says("hi", 100_000, ago=9))
        elsewhere = lambda: self.transcript(titled("Big job"), {**says("copied"), "forkedFrom": {"sessionId": SID}}, says("on", 100_000), sid="elsewhere")
        self.assertIn("EVENT=SWITCHED", self.watch(elsewhere))
        grace, monitor.GRACE = monitor.GRACE, 0.1
        self.addCleanup(setattr, monitor, "GRACE", grace)
        self.transcript(says("more", 810_000), sid="elsewhere")
        self.assertIn("EVENT=ATTENTION reminder-missing", self.watch(wake_after=2))
        self.assertIn("EVENT=WAKE", self.watch(wake_after=1))


class UsageLimit(Project):
    def limit(self, text, ago):
        return says(text, 0, ago, isApiErrorMessage=True, error="rate_limit")

    def state(self, *records, sid):
        return resume.stopped_at_limit(self.transcript(*records, sid=sid), datetime.datetime.now().astimezone())[0]

    def test_waits_for_the_reset_time(self):
        clock = lambda minutes: (datetime.datetime.now() + datetime.timedelta(minutes=minutes)).strftime("%I:%M%p").lstrip("0").lower()
        text = "You've hit your 5-hour limit · resets {} (Somewhere/Else) · out of usage credits"
        self.assertEqual(self.state(self.limit(text.format(clock(-10)), ago=60), sid="a"), "due")
        self.assertEqual(self.state(self.limit(text.format(clock(20)), ago=60), sid="b"), "wait")
        self.assertEqual(self.state(self.limit(text.format(clock(-3)), ago=60), sid="e"), "wait", "Claude Code itself goes first")
        self.assertEqual(self.state(self.limit("You've hit your weekly limit · resets 3am", ago=6000), sid="c"), "other")
        self.assertEqual(self.state(self.limit(text.format(clock(-10)), ago=60), says("back at work"), sid="d"), "ok")

    def test_not_when_the_user_has_spoken_since_or_long_ago(self):
        clock = lambda minutes: (datetime.datetime.now() + datetime.timedelta(minutes=minutes)).strftime("%I:%M%p").lstrip("0").lower()
        text = f"You've hit your 5-hour limit · resets {clock(-10)}"
        self.assertEqual(self.state(self.limit(text, ago=60), user("not this any more, only the letter", ago=1), sid="f"), "ok")
        self.assertEqual(self.state(self.limit(text, ago=60), from_monitor("status?", ago=1), sid="g"), "due")
        self.assertEqual(self.state(self.limit(text, ago=60 * 24 * 3), sid="h"), "other")

    def test_reset_after_midnight(self):
        hit = datetime.datetime(2026, 1, 31, 23, 40).astimezone()
        self.assertEqual(resume.reset_time("resets 3:10am", hit), datetime.datetime(2026, 2, 1, 3, 10).astimezone())
        self.assertEqual(resume.reset_time("resets 12am", hit), datetime.datetime(2026, 2, 1).astimezone())
        self.assertEqual(resume.reset_time("resets 11:50pm", hit), datetime.datetime(2026, 1, 31, 23, 50).astimezone())
        elsewhere = datetime.timezone(datetime.timedelta(hours=9))
        with mock.patch.object(resume, "zone", return_value=elsewhere):
            hit = datetime.datetime(2026, 1, 31, 15, 0, tzinfo=datetime.timezone.utc)
            self.assertEqual(resume.reset_time("resets 3:10am (Asia/Tokyo)", hit), datetime.datetime(2026, 2, 1, 3, 10, tzinfo=elsewhere))

    def test_a_dry_run_names_the_window(self):
        past = (datetime.datetime.now() - datetime.timedelta(minutes=10)).strftime("%I:%M%p").lstrip("0").lower()
        self.transcript(titled("Big job"), self.limit(f"You've hit your 5-hour limit · resets {past}", ago=60))
        self.assertIn("would now message: Big job", self.relay("resume", "--dry-run").stdout)


    def test_what_the_headless_run_is_asked_to_do(self):
        done = subprocess.CompletedProcess([], 0, stdout="1 SENT\n", stderr="")
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY="key"), mock.patch.object(resume, "find_claude", return_value=pathlib.Path("claude")), mock.patch.object(resume.subprocess, "run", return_value=done) as run:
            answer = resume.deliver(self.cfg, [("Big job", "go on", "id1"), ('a "quoted" name', "check", "id2")])
        self.assertEqual(answer[0], True)
        self.assertIn("1 SENT", answer[1])
        command, asked = run.call_args.args[0], run.call_args.kwargs["input"]
        self.assertEqual(command[1:4], ["-p", "--model", "haiku"])
        self.assertNotIn("ANTHROPIC_API_KEY", run.call_args.kwargs["env"], "that would be billed separately")
        self.assertEqual(command[command.index("--tools") + 1], "ListAgents,SendMessage,ToolSearch")
        self.assertIn('with this name: "Big job"\n<<<\ngo on\n>>>', asked)
        self.assertIn('with this name: "a \\"quoted\\" name"', asked)

    def test_at_most_three_tries_for_one_limit(self):
        past = (datetime.datetime.now() - datetime.timedelta(minutes=10)).strftime("%I:%M%p").lstrip("0").lower()
        self.transcript(titled("Big\njob"), {**self.limit(f"You've hit your 5-hour limit · resets {past}", ago=60), "uuid": "u1"})
        with mock.patch.object(resume, "deliver", return_value=(False, "no program")) as deliver:
            for _ in range(4):
                resume.resume(self.cfg)
        self.assertEqual(deliver.call_count, 4, "what never started is no try")
        with mock.patch.object(resume, "deliver", return_value=(True, "sent")) as deliver:
            for _ in range(5):
                resume.resume(self.cfg)
        self.assertEqual(deliver.call_count, resume.TRIES)
        self.assertEqual(deliver.call_args.args[1][0][0], "Big job", "a name never brings line breaks into the prompt")
        self.assertTrue((self.cfg.state / "resume_last.txt").exists())

    def test_without_a_console(self):
        """The way the Windows scheduler starts it: no console, no standard output."""
        self.transcript(titled("Big job"), says("hi"))
        program = pathlib.Path(sys.executable).with_name("pythonw.exe") if sys.platform == "win32" else sys.executable
        code = "import runpy,sys;sys.stdout=sys.stderr=None;sys.path.insert(0,sys.argv[1]);sys.argv=['relay.py','--root',sys.argv[2],'resume'];runpy.run_path(sys.path[0]+'/relay.py',run_name='__main__')"
        done = subprocess.run([str(program), "-B", "-c", code, str(SCRIPTS), str(self.root)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertIn("not at a limit", (self.cfg.state / "resume_last.txt").read_text(encoding="utf-8"))
        self.cfg.path.write_text("{", encoding="utf-8")
        subprocess.run([str(program), "-B", "-c", code, str(SCRIPTS), str(self.root)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        self.assertIn("resume failed", (self.cfg.home / "logs" / "relay.log").read_text(encoding="utf-8"))


class ScheduledTask(Project):
    def test_windows(self):
        with mock.patch.object(setup, "powershell", return_value=(True, "")) as shell:
            setup.schedule_windows(self.cfg, "on", "Name")
        text = shell.call_args.args[0]
        self.assertIn("-TaskName 'Name'", text)
        self.assertIn(f'-Argument \'"{self.root / setup.SCRIPTS / "relay.py"}" resume\'', text)
        self.assertIn("-Minutes 30", text)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell")
    def test_powershell_takes_every_name_literally(self):
        for name in ("Tom's files", "Tom\u2019s \u201aquoted\u201b", "a\u2019;Write-Output INJECTED;\u2019b", "$HOME `n 文件夹"):
            self.assertEqual(setup.powershell(f"Write-Output {setup.quoted(name)}"), (True, name))
        self.assertEqual(setup.powershell("throw 'a reason'"), (False, "a reason"))

    def crontab(self, text, error=""):
        """A stand-in that keeps the table in self.table."""
        self.table = text

        def run(command, input=None, **_):
            if command[1] == "-":
                self.table = input
            return subprocess.CompletedProcess(command, 1 if error else 0, stdout="" if error else self.table, stderr=error)
        return mock.patch.multiple(setup, subprocess=mock.Mock(run=run), shutil=mock.Mock(which=lambda _: "crontab"))

    def test_cron_keeps_other_entries(self):
        with self.crontab("0 1 * * * backup\n"):
            for _ in range(2):
                self.assertTrue(setup.schedule_cron(self.cfg, "on", "Name")[0])
            self.assertEqual(self.table.count("relay.py"), 1)
            self.assertIn("yes", setup.schedule_cron(self.cfg, "status", "Name")[1])
            setup.schedule_cron(self.cfg, "off", "Name")
        self.assertEqual(self.table, "0 1 * * * backup\n")

    def test_cron_that_cannot_be_read_is_not_overwritten(self):
        with self.crontab("0 1 * * * backup\n", "crontab: Input/output error"):
            self.assertFalse(setup.schedule_cron(self.cfg, "on", "Name")[0])
        self.assertEqual(self.table, "0 1 * * * backup\n")

    def test_status_notices_that_it_does_not_run(self):
        self.transcript(titled("Big job"), says("hi"))
        self.cfg.data["scheduled"] = {"name": "Name", "since": time.time() - 7200}
        self.cfg.save()
        self.assertIn("has not run for over an hour", self.relay("status").stdout)


class History(Project):
    def test_digest_search_and_prompts(self):
        agent = "a0123456789abcdef"
        self.transcript(
            titled("Big job"), user("make it TEAL, Über alles, İstanbul, my key is " + "sk-" + "a1" * 12, ago=50), says("Teal it is", ago=49),
            calls("Agent", ago=48, call_id="c1", description="paint the wall", prompt="Paint it teal. Key: glpat-" + "a1" * 12, model="opus"),
            {"type": "user", "isSidechain": False, "timestamp": stamp(47), "message": {"content": [{"type": "tool_result", "tool_use_id": "c1", "content": "started"}]}, "toolUseResult": {"agentId": agent, "description": "paint the wall"}},
            {"type": "attachment", "isSidechain": False, "timestamp": stamp(46), "attachment": {"type": "queued_command", "prompt": "and the door too", "origin": {"kind": "human"}}},
            calls("SendMessage", ago=45, to=agent, message="The door too."),
            {"type": "user", "isSidechain": False, "isMeta": True, "timestamp": stamp(44), "origin": {"kind": "peer", "from": agent, "handback": True, "handbackReportText": "Both are teal."}, "message": {"content": "<agent-message>…</agent-message>"}},
            calls("Agent", ago=43, call_id="c2", description="hang: pictures?", prompt="Hang them."),
            {"type": "user", "isSidechain": False, "timestamp": stamp(42), "message": {"content": [{"type": "tool_result", "tool_use_id": "c2", "content": "started"}]}, "toolUseResult": {"agentId": "a9", "description": "hang"}},
            compacted(ago=40), {**user("make it TEAL", ago=50), "forkedFrom": {"sessionId": "x"}}, user("<command-name>/compact</command-name>", ago=39),
            user("<command-message>plan</command-message><command-name>/plan</command-name><command-args>the header</command-args>", ago=38), user("[Request interrupted by user]", ago=37),
        )
        rows = history.collect(self.cfg, self.window, NOW.astimezone() - datetime.timedelta(hours=2), NOW.astimezone() + datetime.timedelta(hours=1))
        self.assertEqual([r[1] for r in rows], ["user", "claude", "dispatch", "user", "sent", "handback", "dispatch", "compaction", "user"])
        self.assertEqual(rows[-1][3], "/plan the header")
        self.assertEqual(rows[5][2:4], (f"paint the wall ({agent})", "Both are teal."))
        self.assertIn("[secret removed]", rows[0][3])
        relay = self.relay
        for words in (("teal", "MAKE"), ("über",), ("Über", "alles"), ("İstanbul",)):
            found = relay("search", *words)
            self.assertIn("make it TEAL", found.stdout, words)
            self.assertNotIn("sk-a1", found.stdout)
        done = relay("prompts", "--out", "old prompts")
        self.assertIn("2 subagents, 1 have not reported back", done.stdout, done.stderr)
        first = next((self.root / "old prompts").glob("paint*")).read_text(encoding="utf-8")
        self.assertIn("Paint it teal.", first)
        self.assertIn("The door too.", first)
        self.assertNotIn("a1a1", first)
        since = (datetime.datetime.now() - datetime.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        relay("digest", "--since", since, "--out", "digest", "--max-chars", "120")
        self.assertGreater(len(list((self.root / "digest").glob("*_part*.md"))), 1)
        relay("digest", "--since", since, "--out", "digest")
        self.assertEqual(len(list((self.root / "digest").iterdir())), 1, "the parts of the first run are gone")

    def test_a_time_of_day_is_the_last_one(self):
        now = datetime.datetime.now()
        later = (now + datetime.timedelta(minutes=30)).strftime("%H:%M")
        earlier = (now - datetime.timedelta(minutes=30)).strftime("%H:%M")
        for text in (later, earlier):
            found = history.moment(text, None)
            self.assertEqual(found.strftime("%H:%M"), text)
            self.assertTrue(datetime.timedelta(0) <= now.astimezone() - found < datetime.timedelta(days=1))

    def test_secrets(self):
        long = "a1B2" * 8
        for text in (f"key sk-{long}", f"sk_live_{long}", f"glpat-{long}", f"npm_{long}", f"password={long}", f"postgres://user:{long}@host/db", f"Authorization: Bearer {long}", f"-----BEGIN PRIVATE KEY-----\n{long}\n-----END PRIVATE KEY-----"):
            self.assertNotIn(long, history.clean(text), text[:12])
        for text in ("see https://example.com/a:b", "the token is blue", "password: ?"):
            self.assertEqual(history.clean(text), text)

    def test_what_was_said_before_a_session_was_forked_and_named(self):
        self.reload(sessions=["child"])
        self.transcript(user("make it teal", ago=60), sid="parent")
        self.transcript(titled("Big job"), {**user("make it teal", ago=60), "forkedFrom": {"sessionId": "parent"}}, says("on", ago=5), sid="child")
        self.assertIn("make it teal", self.relay("search", "teal").stdout)


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="relay setup 设置 ")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name).resolve() / "long-task-relay"  # the name of this repository, on purpose
        self.root.mkdir()
        self.home = self.root.parent / "claude home"
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}, "CLAUDE_CONFIG_DIR": str(self.home)}
        self.settings = self.root / ".claude" / "settings.local.json"

    def relay(self, *args, script=SCRIPTS / "relay.py", ok=True, session=None, cwd=None):
        env = {**self.env, **({"CLAUDE_CODE_SESSION_ID": session} if session else {})}
        done = subprocess.run([sys.executable, "-B", str(script), *args], capture_output=True, encoding="utf-8", timeout=120, env=env, cwd=cwd or self.root)
        self.assertEqual(done.returncode == 0, ok, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done.stdout + done.stderr

    def nothing_written(self):
        return not (self.root / config.HOME).exists() and not (self.root / "handoff").exists()

    def test_whole_life(self):
        self.settings.parent.mkdir()
        mine = {"type": "command", "command": "C:/code/long-task-relay/.claude/hooks/mine.sh"}
        before = {"permissions": {"allow": ["WebSearch"]}, "hooks": {"PreToolUse": [{"hooks": [mine]}], "PostToolUse": [{"matcher": "Write", "hooks": [mine]}]}}
        self.settings.write_text(json.dumps(before), encoding="utf-8")
        self.relay("init", "--task", "first", "--lang", "en", "--title", "Window first")
        self.relay("init", "--task", "second", "--lang", "zh", "--title", "Window second")
        cfg = config.Config(self.root)
        self.assertEqual(setup.hooks_problem(cfg), "")
        now = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(now["permissions"], before["permissions"])
        self.assertEqual(now["hooks"]["PreToolUse"], before["hooks"]["PreToolUse"])
        self.assertEqual([g.get("matcher") for g in now["hooks"]["SessionStart"]], ["compact"])
        self.assertEqual(len(now["hooks"]["PostToolUse"]), 2)
        backups = list((cfg.home / "backups").iterdir())
        self.assertEqual(len(backups), 2)
        self.assertIn(before, [json.loads(b.read_text(encoding="utf-8")) for b in backups])
        self.assertEqual((cfg.home / ".gitignore").read_text(encoding="utf-8"), "*\n")
        for folder, word in (("handoff", "Next, in this order"), ("handoff-second", "接下来先做")):
            text = (self.root / folder / "INDEX.md").read_text(encoding="utf-8")
            self.assertIn(word, text)
            self.assertNotIn("{", text)
            self.assertNotIn(str(self.root), text)
        own = cfg.root / setup.SCRIPTS / "relay.py"
        self.relay("install", script=own)
        self.session("w1", "Watcher")
        self.relay("bind", "--task", "first", "--role", "monitor", "--title", "Watcher", script=own)
        notes = (self.root / "handoff" / "MONITOR.md").read_text(encoding="utf-8")
        self.assertNotIn("{", notes)
        self.assertTrue((self.root / re.search(r"manual `(.*?)`", notes).group(1)).is_file())
        self.assertIn("INDEX.md (", self.relay("plan", "--task", "second", script=own))
        self.assertIn("exists already", self.relay("init", "--task", "first", "--title", "x", ok=False))
        self.assertIn("belongs to task", self.relay("init", "--task", "third", "--title", "x", "--dir", "handoff", ok=False))
        self.assertIn("cannot be found", self.relay("status", "--task", "first", script=own))
        with mock.patch.object(setup, "schedule") as schedule, contextlib.redirect_stdout(io.StringIO()):
            setup.uninstall(config.Config(self.root))
        schedule.assert_not_called()  # it was never switched on
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), before)
        self.assertTrue((self.root / "handoff" / "INDEX.md").is_file())

    def test_after_the_project_was_moved(self):
        self.relay("init", "--title", "x")
        moved = self.root.with_name("moved")
        self.root.rename(moved)
        hook = json.loads((moved / ".claude" / "settings.local.json").read_text(encoding="utf-8"))["hooks"]["Stop"][0]["hooks"][0]
        for folder, logged in ((moved, True), (self.root, False)):
            command = [hook["command"], *(a.replace("${CLAUDE_PROJECT_DIR}", str(folder)) for a in hook["args"])]
            done = subprocess.run(command, input='{"session_id": ["no", "id"]}', capture_output=True, encoding="utf-8", timeout=60)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertTrue((moved / config.HOME / "logs" / "relay.log").exists())

    def test_one_session_one_job(self):
        self.relay("init", session="s1")
        self.assertIn("One session looks after one task", self.relay("init", "--task", "b", session="s1", ok=False))
        self.assertIn("has to be a second session", self.relay("bind", "--role", "monitor", session="s1", ok=False))
        self.relay("bind", "--role", "monitor", session="s2")
        self.assertIn("One session has one job", self.relay("bind", "--role", "main", session="s2", ok=False))
        self.relay("bind", "--role", "main", session="s3")
        spec = config.Config(self.root).data["tasks"]["main"]
        self.assertEqual((spec["sessions"], spec["earlier"], spec["monitor"]["sessions"]), (["s3"], ["s1"], ["s2"]))

    def session(self, sid, title=None, folder="p"):
        """A transcript in the (made up) home folder of Claude Code."""
        path = self.home / "projects" / (re.sub(r"[^A-Za-z0-9]", "-", str(self.root)) if folder == "p" else folder) / f"{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [{"type": "user", "cwd": str(self.root)}, *([titled(title)] if title else []), says("hello", ago=len(sid))]
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def spec(self):
        return config.Config(self.root).data["tasks"]["main"]

    def test_the_monitor_registers_a_main_window_with_a_new_name(self):
        self.session("s1", "Big job")
        self.session("s2", "Watcher")
        self.relay("init", session="s1")
        self.relay("bind", "--role", "monitor", session="s2")
        self.session("s3", "Second half")
        for monitor_session in ("s2", "s2-reopened"):  # known by its id, and not known yet
            self.relay("bind", "--role", "main", "--title", "Second half", session=monitor_session)
            self.assertEqual((self.spec()["title"], self.spec()["sessions"], self.spec()["earlier"]), ("Second half", ["s3"], ["s1"]))
        before = self.spec()
        self.assertIn("No session with the name", self.relay("bind", "--role", "main", "--title", "Nobody", session="s2", ok=False))
        self.assertEqual(self.spec(), before)

    def test_a_session_without_a_name_is_told_so(self):
        self.session("s1", "Big job")
        self.assertNotIn("no name yet", self.relay("init", session="s1"))
        self.session("s2")
        self.assertIn("no name yet", self.relay("bind", "--role", "main", session="s2"))

    def test_transcripts_in_an_unexpected_folder(self):
        self.session("s1", "Big job", folder="cut-off-and-hashed-1a2b")
        self.assertIn('title "Big job"', self.relay("init", session="s1"))
        self.assertIn("last active", self.relay("status"))

    def test_a_broken_config_is_not_replaced(self):
        self.relay("init", "--title", "x")
        path = self.root / config.HOME / "config.json"
        good = path.read_text(encoding="utf-8")
        for bad, reason in ((good.replace("{", "{,", 1), "not valid JSON"), (json.dumps({**json.loads(good), "remind_at": "soon"}), "remind_at")):
            path.write_text(bad, encoding="utf-8")
            self.assertIn(reason, self.relay("init", "--task", "two", "--title", "y", ok=False))
            self.assertEqual(path.read_text(encoding="utf-8"), bad)
            self.assertFalse((self.root / "handoff-two").exists())

    def test_hooks_that_cannot_start_are_noticed(self):
        self.session("s1", "Big job")
        text = self.relay("init", session="s1")
        self.assertIn("Bash(python", text)
        self.assertEqual("PowerShell(python" in text, sys.platform == "win32")
        self.assertNotIn("REPAIR", self.relay("status"))
        broken = self.root / setup.SCRIPTS / "relaylib" / "hooks.py"
        broken.write_text("def half a fil", encoding="utf-8")
        self.assertIn("REPAIR", self.relay("status"))
        self.relay("install")
        self.assertNotIn("REPAIR", self.relay("status"))

    def test_small_and_existing(self):
        self.relay("init", "--task", "small", "--small", "--title", "S")
        self.assertEqual(sorted(p.name for p in (self.root / "handoff").iterdir()), ["DECISIONS.md", "INDEX.md"])
        mine = self.root / "docs" / "接力 文件.md"
        mine.parent.mkdir()
        mine.write_text("mine\n", encoding="utf-8")
        self.relay("init", "--task", "mine", "--index", "docs/接力 文件.md", "--title", "M")
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine\n")
        self.assertIn("接力 文件.md (1 lines): 1-1", self.relay("plan", "--task", "mine"))

    def test_nothing_is_written_when_something_is_wrong(self):
        for args, reason in ((("--index", "nowhere.md", "--title", "x"), "do not exist"), (("--task", "a: b?", "--title", "x"), "may contain"), ((), "Run this inside the session")):
            self.assertIn(reason, self.relay("init", *args, ok=False))
            self.assertTrue(self.nothing_written(), reason)
        self.settings.parent.mkdir()
        self.settings.write_text("{ broken", encoding="utf-8")
        self.assertIn("not valid JSON", self.relay("init", "--title", "x", ok=False))
        self.assertTrue(self.nothing_written())
        self.assertEqual(self.settings.read_text(encoding="utf-8"), "{ broken")
        self.settings.write_text("{}", encoding="utf-8")
        self.relay("init", "--title", "x")

    def test_wrong_folder(self):
        log = self.home / "projects" / "some-project" / "s1.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"type": "user", "cwd": str(self.root)}) + "\n", encoding="utf-8")
        inside = self.root / "src"
        inside.mkdir()
        self.assertIn(f"opened in {self.root}", self.relay("init", session="s1", cwd=inside, ok=False))
        self.relay("init", session="s1")

    @unittest.skipUnless(sys.platform == "win32", "elsewhere a read-only file can be replaced")
    def test_settings_that_cannot_be_written(self):
        self.settings.parent.mkdir()
        self.settings.write_text("{}", encoding="utf-8")
        os.chmod(self.settings, 0o444)
        self.addCleanup(os.chmod, self.settings, 0o666)
        text = self.relay("init", "--title", "x", ok=False)
        self.assertIn("Cannot write", text)
        self.assertNotIn(f"changed {self.settings}", text)

    def test_install_while_hooks_are_running(self):
        self.relay("init", "--title", "x")
        hook = json.loads(self.settings.read_text(encoding="utf-8"))["hooks"]["Stop"][0]["hooks"][0]
        command = [hook["command"], *(a.replace("${CLAUDE_PROJECT_DIR}", str(self.root)) for a in hook["args"])]
        stop, codes = threading.Event(), []

        def keep_running():
            while not stop.is_set():
                codes.append(subprocess.run(command, input="{}", capture_output=True, encoding="utf-8").returncode)
        threads = [threading.Thread(target=keep_running, daemon=True) for _ in range(4)]
        for thread in threads:
            thread.start()
        try:
            for _ in range(4):
                self.relay("install")
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=30)
        self.assertEqual(set(codes), {0})
        self.assertEqual(setup.hooks_problem(config.Config(self.root)), "")


if __name__ == "__main__":
    unittest.main()
