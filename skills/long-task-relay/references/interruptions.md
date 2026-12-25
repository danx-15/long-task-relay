# Usage limits, restarts, forks, new windows

What survives an interruption is what is on disk. Compare the files with what you remember before you go on; do not repeat steps from memory.

## Usage limits

A session that reaches the 5-hour limit stops with a message such as `You've hit your 5-hour limit · resets 3:10am`.

**In the terminal**, Claude Code waits in the open session and continues by itself after the reset (`autoContinueAtUsageLimit`, on by default). It does not when the user cancelled the wait, or closed the session and resumed it. Nothing else is needed there.

**In the VS Code extension** sessions stayed stopped after the reset until someone wrote to them (seen with 2.1.347 and 2.1.353). For such cases there is `relay.py schedule on`. It creates a system task for this project (Task Scheduler on Windows, cron elsewhere) that looks at the last reply of each registered session every 30 minutes. If that is the limit message, and the reset time in it passed more than five minutes ago, it starts a headless Claude Code run with a small model whose only job is to send the session a "continue" message.

- It waits for the reset time in the message and never works around a limit. Weekly limits and limits of a single model are left to the user.
- The session has to be open and has to have a name. The message arrives like one from another session, so a session in a stricter permission mode may ask its user first.
- It cannot know that the user decided to stop. If the user cancels a wait or wants a pause, run `schedule off`.
- It tries three times for each limit. `resume --dry-run` shows what it would do; `schedule status` shows whether it runs; `schedule off` removes it.
- It is experimental: the parts have been tested one by one, the whole chain not yet against a real limit.
- The computer has to be on, and the user signed in.

When you are continued this way: resume the subagents that were stopped with SendMessage, one after another. They still have everything they have read. Do not start new ones for the same work.

## Before a planned restart

1. Ask the subagents to save their state, and wait until they have.
2. Bring the handoff files up to date. Add under "Now" in the index: *continue here after the restart*, which subagents stopped where, which background programs were running.
3. Tell the user that it is safe to restart.

## Afterwards

1. Read the handoff files (`relay.py plan`), unless the context is still there.
2. Is this still the same session? After a fork, or in a new session, the id is another one. As long as the name is the same, the scripts follow it. Otherwise run `relay.py bind --role main`.
3. Subagents: try to resume one.
   - "Resuming": wait half a minute, look with ListAgents whether it is really running, then resume the others one at a time. Some may work and others not.
   - "No transcript found", or another refusal: they are gone. Go on with the next section.
4. Programs started in the background: the shell around them is gone, the program itself may still be running. Look at the processes before you start a second copy.
5. A monitor session starts its watcher again, and its regular check if CronList no longer shows it.

## Replacing lost subagents

1. `relay.py prompts --session <old session id> --since "<time>"` writes one file for each subagent into `.claude/long-task-relay/prompts/`: the prompt, everything sent to it later, and whether it reported back. The old session's id is under `earlier` in `.claude/long-task-relay/config.json`, and is the name of its transcript.
2. Look at what is there. Some of the work may be finished and only the report missing.
3. Write one page for all replacements: what happened, what has changed since, which rules still hold.
4. Keep the new prompts short: read that page, then the old prompt, then the progress file of your predecessor; continue where it stopped; do not repeat what is finished.

## Moving to a new session on purpose

Sometimes a fresh start is better than another compaction, for example when the old session has become slow. Do what is described under "Before a planned restart". In the new session: give it the same name, run `relay.py bind --role main`, read the files that `relay.py plan` lists, and only then begin. Then close the old session or rename it. After `bind` it gets no more reminders, but as long as it has the same name, messages can end up in the wrong one.
