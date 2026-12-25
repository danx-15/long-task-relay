# The monitor session

A session cannot see that it never received a reminder, or that it read only half a file. A second session can, because everything is in the first one's transcript. The monitor reads; it does not do the work, and it disturbs the main window as little as possible.

Contents: Start · When you are woken · What the ACTION lines mean · Messages to the main window · Daily audit · When the main window changes · Pause and stop

Every command below is run from the project folder in exactly this form:

```
python .claude/long-task-relay/skill/scripts/relay.py status      (Windows)
python3 .claude/long-task-relay/skill/scripts/relay.py status     (macOS, Linux)
```

`relay.py` below stands for the part before the command. Add `--task NAME` when the project has several tasks.

## Start

1. The monitor is a second session. If you are the main window, stop here and ask the user to open another session in the same project folder, to give it a name, for example the name of the main window plus "monitor", and to ask for the monitor there. A smaller model is enough.
2. These commands have to run without a permission prompt, or everything stops as soon as the user is away. Try `status`. If it is refused, ask the user to allow it under `/permissions`. On Windows this takes two rules, because Bash and PowerShell are separate tools:

   ```
   Bash(python .claude/long-task-relay/skill/scripts/relay.py *)
   PowerShell(python .claude/long-task-relay/skill/scripts/relay.py *)
   ```

   Elsewhere it is the first one, with `python3`. A rule covers only the form it names: `python3` is not `python`, and an absolute path is another command.
3. `relay.py bind --role monitor` registers it and creates `MONITOR.md`, your own handoff file. The hooks look after this session too.
4. `relay.py status`. Follow the ACTION lines.
5. `relay.py watch` as a background command (Bash with `run_in_background`). It looks at the transcript every 15 seconds and costs nothing while it waits. It exits only when something needs you, and its exit wakes you up. If you start a second one, the first one leaves. When this session is closed, it ends.
6. A regular check in case the watcher dies: every 30 minutes, with `/loop 30m` or CronCreate (recurring, `11,41 * * * *`). Prompt:

   > Run `relay.py status`. If it ends in OK, answer with one line: the main window is fine, and how full its context is. Otherwise read references/monitor.md, follow the ACTION lines, and tell the user in a few plain sentences what you did.

   Such prompts expire after some weeks. Note in `MONITOR.md` when you set it up. After a restart, look with CronList whether it is still there before you create it again.
7. If the user wants it: `relay.py schedule on` (see `interruptions.md`) and the daily audit.

Then tell the user in two or three sentences what is running.

## When you are woken

Run `status`, follow its ACTION lines, start `watch` again. The event only says why the watcher stopped:

| Event | Meaning |
|---|---|
| `ATTENTION` | A reminder did not arrive or had no effect, or the files were not read after a compaction |
| `SWITCHED` | The main window goes on in another session. If that one started empty, `status` shows which handoff files it has not read yet |
| `WAKE` | The time given with `--wake-after` is up |
| `TIMEOUT` | A day without anything |
| `REPLACED` | A newer watcher has taken over. Do nothing, and do not start another |

To look again in a few minutes, use the watcher as an alarm clock: `watch --wake-after 300`.

## What the ACTION lines mean

- `SEND`: send the text between `<<<` and `>>>` to the main window, word for word. The tag at the beginning, such as `[relay:remind-1]`, is how the scripts recognise that it was sent.
- `TELL_USER`: tell the user in plain words. Do not decide anything for them, and do not ask the main window to shorten files: long is sometimes right.
- `START`: start the watcher.
- `REPAIR`: the hooks are gone from the settings. Run `relay.py install` and tell the user.

Before you act on a `SEND`, look whether it still applies. If the main window is reading its files at this moment, wait: a message in between interrupts the reading. If doing what the script says would obviously do harm, for example forcing a complete reading that would fill the context again, stop and put the choice to the user.

## Messages to the main window

- Look it up with ListAgents first and send to exactly that name. After a fork there may be two sessions with the same name; then add the `[ref]` from the list.
- Send only what `status` tells you to send, the audit, and what the user asks you to pass on. Every message costs the main window a step and some attention.
- Sent does not mean read. A busy session reads the message after its current step. A session in another permission mode may hold it until its user approves. If `status` keeps asking for the same message, tell the user.
- You cannot compact another session. `/compact` sent as a message is ordinary text.

## Daily audit

Hooks check that files are written and read. They cannot check that what is written is true. Once a day, at a quiet time:

1. `relay.py digest --since "<time of the last audit>" --out .claude/long-task-relay/digest` writes what the user and Claude said, what was dispatched and what came back. This is the whole conversation, so keep it in that folder, which git ignores. Keys and tokens in well-known forms are removed; a password in plain words is not. Long days are split into parts.
2. Dispatch one fresh subagent per part, with this prompt: read `<project>/.claude/long-task-relay/skill/assets/<en or zh>/AUDIT.md` and follow it; the digest is `<path>`; the handoff files are `<paths>`; the previous audit is `<path or none>`; write the report to `.claude/long-task-relay/audits/<date>.md`. Do not tell it what you expect it to find.
3. If the main window is about to compact, wait until it has read its files again.
4. Send it this, in the language of the project, with the path and the number of findings:

   > [relay:audit] The audit is in PATH, N findings. Correct the handoff files accordingly; leave alone whatever the audit got wrong. Then tell the user in your own window how many you corrected.

5. Tell the user the number and the most important finding. If the same kind of mistake returns day after day, say so: then the way of working has to change, not the single entry.

The first time, look at the cost: a busy day can be several hundred thousand characters.

## When the main window changes

The scripts follow the window by its name: the session with that name in which someone spoke last. A fork or a restart that keeps the name needs nothing from you. If the user renames it, or starts afresh under a new name: `relay.py bind --role main --title "<new name>"`. The same goes for this session, with `--role monitor`.

Users do not always mention that they moved. If `status` says the window has been inactive for hours although the handoff files keep changing, ask.

## Pause and stop

- Pause: stop the watcher (TaskStop), delete the regular check, `relay.py schedule off`. Leave the hooks. Write the date into `MONITOR.md`.
- Continue: `status`, `watch`, the regular check, and `schedule on` if it was on.
- The scheduled task runs without you. If the user says "pause" while this session cannot answer, for example at a usage limit, the task goes on sending. Say so when you are back.
