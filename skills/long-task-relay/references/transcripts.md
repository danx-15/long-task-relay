# What the scripts read, and what to do when it changes

Claude Code writes one file per session: `~/.claude/projects/<project path with every special character replaced by ->/<session id>.jsonl`, one JSON record per line. The format is not documented and can change with any version. The scripts only read these files. Everything they rely on is listed here; the code is in `scripts/relaylib/transcript.py`, `cycle.py` and `history.py`.

| What | How it is recognised |
|---|---|
| Main conversation | `"isSidechain": false`. Subagents have files of their own, in `<session id>/subagents/` |
| Context size | `message.usage` of the last `assistant` record: input + cache creation + cache read + output tokens. Error records carry zeros |
| Compaction | `type: "system"`, `subtype: "compact_boundary"`; `compactMetadata.trigger` (`auto`, `manual`) and `.preTokens` |
| Lines read with the Read tool | `toolUseResult.file` with `filePath`, `startLine`, `numLines`, `totalLines` |
| Lines read with a shell command | Output that contains at least three consecutive lines of the file |
| The user's words | `type: "user"` with `origin.kind: "human"`; typed while Claude was busy: an `attachment` of type `queued_command` with the same origin. Headless runs and older versions have no `origin` |
| Report of a subagent | `origin.kind: "peer"` with `origin.handback` |
| Messages from this skill | The tag `[relay:...]` in a queued message, a peer message or a hook's context |
| Name of a session | The last `customTitle` |
| Fork | Copied records carry `forkedFrom.sessionId` |
| Usage limit | `isApiErrorMessage` and `error: "rate_limit"`; the text names the kind of limit and the reset time |

Where compaction runs: 33,000 tokens below the auto-compact window. The window is, in this order: `auto_compact_window` in the config; `CLAUDE_CODE_AUTO_COMPACT_WINDOW`; `modelSettings.<model>.autoCompactWindow` or `autoCompactWindow` in the settings of the project, then of the user; otherwise 400,000 on current models with a 1M window, and the whole window on others. If a session goes past that point without a compaction, the full window is assumed. With auto-compaction switched off (`autoCompactEnabled`, `DISABLE_AUTO_COMPACT`) it is the whole window. A window given with `--autocompact` at launch, or in managed settings, is not seen: put it into the config.

Idle compaction is separate: from 200,000 tokens (`CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS`), when nobody has written for about an hour. `"idleCompaction": false` in Claude Code's settings turns it off, and the reminder for it as well.

## When something does not work

1. `.claude/long-task-relay/logs/relay.log` records every message, every compaction and every error of a hook. A hook never stops the session, so an error shows up only there. A mistake in `config.json` stops all hooks and is named there as well.
2. Nothing in the log: a hook that cannot even start leaves no trace there. `relay.py status` starts one to see, and says when hooks are missing or do not run; `relay.py install` repairs them and runs one as a test. `disableAllHooks` or managed settings can switch them off.
3. The session is not recognised: compare its name with `title` in `.claude/long-task-relay/config.json`, then run `bind`. A session that was not recognised is looked at again after five minutes.
4. Reminders come too early or too late: compare the "full near" of `status` with what `/autocompact` shows.
5. "Not read in full" although it was: look at the records of the Read results in the transcript. If their form has changed, the table above no longer holds. Please report it, with the version of Claude Code and one record, without its content.
