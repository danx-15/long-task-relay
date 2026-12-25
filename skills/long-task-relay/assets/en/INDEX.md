# Handoff index: {task}

Read this file from the first line to the last after every compaction, and when taking over in a new session. (If the message after a compaction says that a file is too long for that, the message counts.)

## How this works

- This file holds what is happening now, one line per task, and where everything else is. Details live in the task files.
- After a compaction, also read in full: `RULES.md`, `DECISIONS.md`. Then open the file of the task you continue with and read its status section. Then check which subagents are still running. Then go through what the user said since your last reply, sentence by sentence. Only then start working.
- Paths start at the project folder. The tools are run from there: `{command} status`, and in the same way `search WORD...`, `digest --only user --since HH:MM`, `prompts`. With several tasks in the project, add `--task {task}` at the end.

How to write in these files:

1. When something changes, correct the sentence that is now wrong. Do not add a newer one below it: whoever reads both may follow the old one.
2. When the user decides, changes or asks for something, record it in `DECISIONS.md` first, word for word. Elsewhere write only "see no. N".
3. Say where a statement comes from: [user no. N], [user confirmed], [my judgement], [subagent report, unchecked]. Only the first two bind you.
4. Do not write "told the user" before you have told the user.
5. Run `date` before writing a time.
6. When a subagent reports back, update its task file and this index in the same step.
7. A table row that gets long, or a log growing in this file, belongs in a task file.

## Now

Updated: (date and time)

- Next, in this order:
- Running subagents (name, id, job):
- Waiting for the user (what exactly the user has to answer):
- Not to be touched until the user has answered:
- Agreed, but not started:

## Tasks

| Task | State | Where it stands | Next step | Open its file before | File | Updated |
|---|---|---|---|---|---|---|

## Finished

| Task | Result | File |
|---|---|---|

## Where other things are

- Finished tasks: `tasks/done/`. New task files start from `tasks/TEMPLATE.md`.
