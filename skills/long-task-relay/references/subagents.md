# Subagents in a long task

Subagents lose their memory in more ways than the main window: their context fills up as well, a usage limit stops them half-way, and after a restart or in a new session they often cannot be reached any more. So arrange things such that anyone could continue their work from the files.

## What every prompt should contain

Adapt this block and put it into the prompt of each subagent that works for longer than a few minutes:

```text
- Before you start, read the status section of <task file>, and <material for this job>.
- Keep a progress file, <handoff folder>/progress/<your name>.md. At the top: the job in one sentence, what you will deliver, what you have read. After each step, one line with the time (run `date`), what was done, and where the files are.
- When your context is about 90% full, bring the progress file up to date first: what is done, what comes next, what to observe, where the files are. After a compaction, read it in full, then continue.
- Report at the end in at most N lines: what was done, where it is, what you are not sure about, what you did not check. The report is your last action.
```

- **Give it what you would need yourself**: the logs, the way to run the tests, the paths. A subagent that has to come back with a question has already lost its place.
- **Pass on the user's words**, not your summary of them, where they matter to the job.
- Passwords and keys do not belong in a prompt or a progress file.

## Keeping the files right

- When you dispatch: note name, id, job and time in the index. The id is needed to send a message later.
- When one reports back: update its task file and the index in the same step. Three unprocessed reports are three states that exist only in your context.
- Its report is unchecked until someone has checked it. For anything important, use a second subagent that has not seen the work: give it the task and the result, not the explanations of the first one.
- After you answer a subagent that has just reported back, make sure the answer arrived. A message sent while it is finishing up can get lost although sending succeeded.

## When subagents were lost

See `interruptions.md`. In short: try to resume **one** with SendMessage. If that works, resume the others the same way, one after another. If it says that no transcript was found, `relay.py prompts` writes out every prompt, everything sent later, and who has not reported back. Start replacements from those files.
