---
name: long-task-relay
description: Keeps a long Claude Code task on course when the context fills up and is compacted. Sets up handoff files (index, rules, the user's decisions word for word, one file per task), hooks that make sure they are updated before a compaction and read in full after it, and optionally a monitor session, a daily audit, and automatic resume after a usage limit. Use it when a task will run for hours or days, when the user complains that Claude forgot something after a compaction, wants a handoff file or a relay (接力文件, 交接文档, 压缩后忘事, 上下文快满了, 监控窗口), wants one session to watch another, moves a task to a new session, or needs to restart subagents that were lost in a restart.
license: MIT
compatibility: Claude Code 2.1.345 or later (developed with 2.1.357) and Python 3.9 or later, standard library only. Hooks, monitor and history tools read Claude Code's local session transcripts.
metadata:
  version: "0.1.0"
---

# Long-task relay

A compaction replaces the conversation with a summary, and a summary loses exactly what a long task lives on: the user's own words, why something was decided, what was promised but not yet said. This skill keeps those things in files, and makes sure that the files are really written before a compaction and really read afterwards.

One idea carries everything else: **whatever will be needed later goes into a file, written so that someone who never saw the conversation can work from it.** The conversation is only a draft.

The script is `scripts/relay.py` next to this file (`${CLAUDE_SKILL_DIR}/scripts/relay.py`). Run it with `python3`, on Windows with `python`. `--help` lists the commands. Once a project has been set up (it has `.claude/long-task-relay/`), use the project's own copy, from the project folder, in exactly this form:

```
python .claude/long-task-relay/skill/scripts/relay.py status      (Windows)
python3 .claude/long-task-relay/skill/scripts/relay.py status     (macOS, Linux)
```

The user can allow this form once and for all (`init` prints the rules for `/permissions`). A rule covers only what it names: with an absolute path, or with `python3` in place of `python`, the user is asked again. On Windows there are two shell tools, Bash and PowerShell, and each needs a rule of its own. Below, only the command itself is given, such as `status`.

## Which part do you need?

| Situation | Go to |
|---|---|
| A long task starts, or is under way without handoff files | "Set up" below |
| The project has handoff notes of its own | "Set up", with the existing files |
| You were just compacted, or you take over in a new session | "Take over" below |
| This session is to watch another one | `references/monitor.md` |
| Subagents do part of the work | `references/subagents.md`, before you dispatch the first one |
| Usage limit, restart, fork, new window, lost subagents | `references/interruptions.md` |
| A hook or a check behaves strangely | `references/transcripts.md` |

## Set up

1. **Choose the size.**
   - *Small* (`--small`): one session, one line of work. Two files: `INDEX.md`, `DECISIONS.md`.
   - *Full* (default): several strands of work, subagents, or more than a day. `INDEX.md`, `RULES.md`, `DECISIONS.md` and one file per task in `tasks/active/`.
   - *Existing files*: keep them where they are, and name them with `--index`, `--rules`, `--decisions`, `--also-read`, `--task-dir`. Only `--index` is required.
2. **Tell the user what will change**, in a sentence or two: new files in `handoff/`; five hooks in `.claude/settings.local.json` (a backup is made), one of which starts Python after every tool call in this project, for 0.1 to 0.2 seconds; everything stays on this computer.
3. **Run it in the session that does the work**, in the folder this session was opened in:

   ```
   python3 "${CLAUDE_SKILL_DIR}/scripts/relay.py" init --task website --lang en
   ```

   Use the user's language: `--lang zh` for Chinese, otherwise `en`. The current session is registered as the main window. If it has no name, ask the user to give it one with `/rename`, then run `bind --role main`. The name matters: it is how the session is recognised after a restart or a fork, and how other sessions can reach it. A second task in the same project gets a folder of its own, `handoff-NAME`; one session looks after one task.
4. **Fill the files from the conversation so far.** An empty handoff file protects nothing. `digest --only user --since "2026-01-31"` prints what the user typed, with exact times; copy the decisions from there into `DECISIONS.md`, word for word. Then write the index, and one file per task from `tasks/TEMPLATE.md` (without it: `.claude/long-task-relay/skill/assets/en/TASK.md`).
5. **Check it**: `status` should end in `OK`. (It is written for a monitor. When it says SEND to the main window, and that is you, do what the message says.) Tell the user where the files are, and that `/compact` is safe to try now: afterwards you should start by reading the files.

When a task has been set up, the hooks do this on their own:

| When | What happens |
|---|---|
| The context is about 83% and 93% of the way to auto-compaction | You are reminded to update the files. Ignored reminders come back at the end of the turn |
| A turn ends with a long context (from 180K), and the files are more than an hour old | You are reminded as well: if the user stays away for about an hour, Claude Code compacts the conversation without further notice |
| A compaction starts | The summary is told what it must contain |
| It is finished | The summary is stored in `.claude/long-task-relay/summaries/`; you are given the files and the line ranges to read. Files that would fill the context again are left out, and only their beginning is asked for |
| You start working, or want to end your turn, without having read them in full | You are told what is missing, at most twice |

The percentages refer to the point where compaction really runs. It is worked out from the settings, because on current models with a 1M window Claude Code compacts near 400K unless the user has changed it with `/autocompact`. If needed, change `remind_at` (shares, such as `[0.83, 0.93]`) or `auto_compact_window` (tokens) in `.claude/long-task-relay/config.json`.

## Write as you go

The reminders are a safety net. What counts is updating the files whenever something changes, because a compaction can come earlier than expected.

- **Correct the old sentence; do not add a new one below it.** When both stand in the file, the next reader may follow the old one. This is why task files have a *status* (corrected) and a *log* (added to).
- **The user's words first.** When the user decides, changes or asks for something, record it in `DECISIONS.md` before you act on it: verbatim, typos included, then an arrow and how you understood it. If you misunderstood, the original is still there to find out.
- **Say who said it.** User, your own judgement, or a subagent's unchecked report. An unmarked guess of yours turns into "the user wanted it" two compactions later.
- **Never record as said what you have not said.** "Told the user" before telling them is the most common error in handoff files, and nobody notices it, because everyone believes the file.
- **Run `date` before writing a time.** Guessed times drift, and cannot be found in the transcript later.
- **Keep the index short.** It holds the present and one line per task, including *when its file must be opened*. A handoff that is one growing file ends up filling the context by itself: reading it leaves no room to work, and the next compaction follows at once. Move details to the task files and finished tasks to `tasks/done/`.
- **Rules come from the user.** Propose a new rule; do not add one yourself.

When a reminder arrives, stop, update, tell the user in one sentence which files you changed, and go on.

## Take over

After a compaction the hook gives you the list. In a new session, ask the user to give it the same name as the old one (`/rename`), run `bind --role main` to register it, and `plan` to get the list. Then:

1. Read the files on the list in full, in the line ranges given, one Read per step. Do not trust the summary over the files, or the files over the transcript.
2. Open the file of the task that comes next and read its status.
3. Load the tools you need, and check with ListAgents which subagents are still running.
4. Go through everything the user said since the last reply before the compaction (`digest --only user --since HH:MM`). It happens easily that only the last of several messages gets an answer.
5. Now start working.

To look something up in the past: `search WORD WORD` finds what the user or you said, across all sessions of the task whose transcripts still exist. Claude Code deletes transcripts after 30 days; for a longer task, suggest to the user to raise `cleanupPeriodDays` in the settings.

## Monitor, audit, automatic resume

These are for tasks that run for days, and only when the user wants them. Each uses some of the user's quota.

- **Monitor session**: a second session that checks from outside whether reminders arrived and files were read, watches the handoff files for damage and sprawl, and tells the user when something is off. See `references/monitor.md`.
- **Daily audit**: a fresh subagent compares the handoff files with the transcript of the day. It finds what no hook can: records that are wrong. See `references/monitor.md`.
- **Automatic resume** (experimental): in the terminal, Claude Code continues by itself after the 5-hour limit has reset. Where it does not, as in the VS Code extension, `schedule on` creates a system task (Task Scheduler or cron) that sends the stopped session a "continue" message. It changes the system outside the project, so set it up only if the user asked for it. See `references/interruptions.md`.

## Update and remove

After updating the skill, run `install` from the new version once in each project: it refreshes the project's copy and the hooks. The same after Python was updated or removed. `uninstall` removes the hooks and the scheduled task, and leaves the handoff files and `.claude/long-task-relay/` alone.

The handoff files contain the user's words. Before they are committed to a repository, ask the user whether they may be.
