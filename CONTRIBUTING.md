# Contributing

- Run `python -B -m unittest discover -s tests` before you open a pull request. The tests need neither network nor Claude Code, and take about a minute. (`-B` because compiled files contain the paths of your computer.) New behaviour comes with a test that fails without it.
- Python standard library only, 3.9 or later, and the same code on Windows, macOS and Linux.
- A hook must never disturb the session: it exits with 0 whatever happens, and writes errors to the log.
- The texts for Claude are in `assets/messages.json` and in the templates, each in English and Chinese. Change both. The tags such as `[relay:remind-1]` are how the scripts recognise their own messages.
- If something breaks because Claude Code has changed, please add its version and one transcript record of the new form. Remove the content first: transcripts contain private conversations.
- If an agent wrote the change, say which one, and what you checked yourself.
