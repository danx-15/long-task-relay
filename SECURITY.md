# Security

Please report vulnerabilities privately, through "Report a vulnerability" on the Security tab of this repository, not in a public issue. Only the latest version is supported.

What is worth knowing when you judge a report:

- The hooks run with your rights after every tool call in a project where the skill was set up. They read session transcripts and handoff files, and write only below `.claude/long-task-relay/` in the project. They run wherever Claude is at the moment, which may be a folder with somebody else's files; Python is started in isolated mode (`-I`), so nothing from that folder is imported.
- Text from handoff files, session names and transcripts can come from elsewhere. The hooks insert file paths and line counts into Claude's context, never the content of a file.
- `digest`, `search` and `prompts` print private conversations. They remove keys and tokens in well-known forms. That is a precaution, not a guarantee: a password in plain words stays. Summaries in `summaries/` and copies of your settings in `backups/`, both in `.claude/long-task-relay/`, are stored as they were.
- `schedule on` creates a system task that can start Claude Code. That run gets three built-in tools (`--tools`: ListAgents, SendMessage, ToolSearch), no MCP servers, and none of the project's settings. The names of your sessions are part of its prompt.
