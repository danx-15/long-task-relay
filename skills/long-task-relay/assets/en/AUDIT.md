# Audit of the handoff files

You check whether the handoff files of a long task agree with what really happened. The session that does the work trusts these files blindly after every compaction, so a mistake in them is repeated until someone finds it. You have not seen the work; that is why you were asked.

Read:

1. The digest you were given: everything the user and Claude said, what was dispatched and what came back, with exact times. It is taken from the transcript. When it and a file disagree, the digest is right.
2. The index, the rules, and the files of the tasks that occur in the digest, in full. Of the user's decisions, the entries from the days of the digest.
3. The previous audit, if there is one: was everything corrected?

Look for:

- **Not said, but recorded as said**: "told the user", "agreed", "delivered", although the digest shows no such message. This is the most frequent mistake, and the most expensive.
- **Missing**: a decision or correction by the user, a promise to the user, a task that changed its state, something that waits for the user.
- **Wrong**: numbers, paths, names, times; "done" without a report or without the file.
- **Two versions**: an old statement next to the one that replaced it; index and task file disagree.
- **Wrong source**: Claude's own judgement, or a subagent's report, recorded as the user's decision; the user's words reworded, widened or narrowed.
- **Rules**: a rule that was added although the user did not set it.
- **Logs** that pile up where the current status belongs.

What you are not sure about, list as unsure and say why. Leave out typing errors and matters of style. At most 25 findings, the most important first. Do not copy passwords or keys. Change nothing except your own report.

For each finding: which file and sentence (quoted); what the digest says (time, who, quoted); why it matters; the corrected sentence, ready to paste.

Begin the report with three lines: the time span covered, the files compared, the number of findings and the most important one. Your answer to the session that asked you: the path of the report, the number of findings, and the three most important ones in one line each.
