# long-task-relay

[中文](README.zh-CN.md)

A Claude Code skill for tasks that run longer than one context window.

When the context fills up, Claude Code compacts it: the conversation is replaced by a summary. After a few compactions, Claude no longer knows what exactly you said, takes its own guesses for your decisions, and believes it told you things it never said. The usual remedy is a handoff file plus a hook that says "read the handoff file". That works until the file is not updated in time, or only its first page is read.

This skill sets up the files **and checks both ends**: that they were updated before the compaction, and that every line was read after it.

## What happens in a session

```text
 working ──► 83% ──► reminder: update the handoff files
         ──► 93% ──► last reminder; if it is ignored, it comes back at the end of the turn
         ──► a turn ends, the context is long, the files are over an hour old ──► reminder:
                            a long conversation left alone for an hour is compacted as well
         ──► compaction ──► the summary must contain: the task in hand, your words verbatim,
                            open questions, what was promised but not said yet
         ──► afterwards ──► the files are listed with the line ranges to read;
                            the lines really read are counted, and missing ones are asked for
```

The percentages refer to the point where compaction will actually run, which depends on the model and on `/autocompact`.

## The files

| File | Content |
|---|---|
| `INDEX.md` | What is happening now, one line per task, where everything else is |
| `RULES.md` | Rules you have set for the whole task |
| `DECISIONS.md` | What you decided, word for word, numbered, each with how Claude understood it |
| `tasks/active/<name>.md` | One per task: a status that is corrected, a log that is added to |

Why not a single file? The first version of this method used one. In a long task it grew until reading it filled most of a 1M context, and the next compaction followed within minutes. For small tasks there is a two-file version, and handoff files you already have can stay as they are.

## Install

As a plugin:

- **In the VS Code extension**, type `/plugins` in the prompt box. Add the marketplace `danx-15/long-task-relay` on the Marketplaces tab, then install `long-task-relay` on the Plugins tab.
- **In the terminal**, type in Claude Code:

  ```text
  /plugin marketplace add danx-15/long-task-relay
  /plugin install long-task-relay@long-task-relay
  ```

Or copy `skills/long-task-relay` to `~/.claude/skills/`, or run `npx skills add danx-15/long-task-relay`.

It needs Claude Code 2.1.345 or later and Python 3.9 or later, and nothing else. Then say, in the session that does the work:

> Set up long-task-relay for this task.

Nothing is active before that. The skill sets itself up per project, and only where you ask for it.

## For tasks that run for days

All of this is optional, and off until you ask for it.

- **Monitor session.** A second session that watches the first: did the reminder arrive, were the files updated, is one of them damaged or sprawling? In between it waits without using your quota, except for a short check every 30 minutes.
- **Daily audit.** A fresh subagent compares the handoff files with the transcript and lists what is wrong in them. Hooks can check that files are written and read, but not that they are true. The most frequent finding: "told the user", when nobody did.
- **Resume after a usage limit** (experimental). In the terminal, Claude Code does this by itself. In the VS Code extension we have seen sessions stay stopped after the 5-hour limit had reset; there, a system task can send them "continue" once the reset time in the message has passed.
- **Subagents.** What to put into their prompts so that others can take over, and a command that recovers all prompts after a restart.
- **Looking things up.** `search` and `digest` read the transcripts of all sessions a task has had: who said what, and when. Claude Code deletes transcripts after 30 days, unless you raise `cleanupPeriodDays` in its settings.

## What it touches on your computer

- **Writes** in the project:
  - the handoff files;
  - `.claude/long-task-relay/`: config, a copy of the scripts, state, logs, the summaries of all compactions, copies of your settings from before each change, and what `digest` and `prompts` write. Git ignores this folder;
  - five entries under `hooks` in `.claude/settings.local.json`. They contain the path of your Python program. If the skill created this file, git may not ignore it yet; `init` tells you.
- **Writes outside the project** only with `schedule on`: one entry in Task Scheduler or in your crontab.
- **Reads** the session transcripts that Claude Code stores in `~/.claude/projects/` for this project, and Claude Code's settings, to find the compaction point.
- **Runs** a short Python program after every tool call, at the end of every turn, and before and after compactions, in every session of the project; in sessions that belong to no task it ends at once. It takes 0.1 to 0.2 seconds on the Windows computer it was developed on.
- **Sends nothing.** No network access and no telemetry. The optional resume task starts Claude Code itself, which uses your account.
- `uninstall` removes the hooks and the system task. Your handoff files stay, and so does `.claude/long-task-relay/`, until you delete it.

`DECISIONS.md` contains your own words. Think about that before you commit the handoff folder to a public repository.

## Limits

- Claude Code only. The files are plain Markdown and work with any agent, but the hooks and checks depend on Claude Code.
- The format of the transcripts is not documented. If an update changes it, checks can fail. They never stop your session, so you have to look: `status` and the log show it. [What the scripts rely on](skills/long-task-relay/references/transcripts.md).
- Hooks can ask, not force. A model can ignore a message twice; then the monitor, if there is one, tells you.
- Good files cost tokens: they are read again after every compaction. Of files that would fill the context, the skill asks only for the beginning, and has Claude tell you to condense them.

### How far it has been tested

An earlier form of these scripts was in daily use on Windows, in the VS Code extension. This version is a rewrite and new. It has an automated test suite, and the hooks were tried in real sessions of Claude Code 2.1.357 on Windows: reminder, ignored reminder, compaction, reading afterwards, refusal to read. macOS and Linux: so far only the test suite, which runs on all three systems for every change. Not tried yet: automatic resume against a real limit. Reports are welcome.

## Contributors

- [danx-15](https://github.com/danx-15)
- [Claude Code](https://claude.com/claude-code) ([@claude](https://github.com/claude))

## Development

```text
python -B -m unittest discover -s tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md). License: [MIT](LICENSE).
