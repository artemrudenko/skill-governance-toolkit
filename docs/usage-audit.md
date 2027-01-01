# Local usage audit (opt-in)

The developer-only transcript counter reports **recorded** Claude Code tool-call
blocks for selected local projects. It is an offline, standard-library Python
utility in the repository checkout, not a runtime dependency, skill-quality
score, installation check, or measure of whether a skill was actually loaded
or useful. It does not read Codex, other hosts, hooks, or provider telemetry.

Explicitly choose the transcript root and (preferably) one exact child folder:

```bash
python3 scripts/usage_audit.py --root "$HOME/.claude/projects" --project "EXACT_PROJECT_FOLDER"
```

Omitting `--project` considers child projects only within the chosen root.
There is no default root and no automatic output file. JSON goes to stdout;
use `--out NEW_FILE.json` only when you want a private local report (exclusive
creation, POSIX owner-only permissions; existing files and symlinks are not
overwritten). Project folder names, tool names, and dates can still be private;
do not commit or share the report without checking it. No network or model
calls occur, and no raw transcript messages, prompts, tool results, or
arbitrary tool arguments are included in output.

The report counts assistant `tool_use` blocks for Skill, Agent/Task and MCP,
grouped by project folder. Session counts represent examined main transcript
files (not subagent transcript files); first/last dates reflect recorded
counted calls. A zero is not evidence that a skill was never used. The tool
does not authenticate transcript records or deduplicate repeated blocks.

The scan is capped at 512 transcript files, 64 MiB total bytes read,
1 MiB per line, 20,000 directory entries and 16 directory levels. It does not
follow symlinks or read nonregular/hard-linked files. Use stable local inputs;
it is not a sandbox against hostile concurrent filesystem changes.
The JSON report includes limits, observed counts, issues and explicit
`complete` / `partial` status. Exit 0 means the bounded selected scope was
examined without reported issues; exit 2 means incomplete or failed.
**Partial counts must never be treated as complete usage evidence.**
