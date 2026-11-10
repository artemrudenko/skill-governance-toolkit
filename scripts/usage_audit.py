#!/usr/bin/env python3
"""Count Skill, Agent/Task and MCP-server tool calls per project from Claude Code transcripts.

Reads every *.jsonl under ~/.claude/projects (main sessions and subagent transcripts), counts
tool_use blocks per session folder, and prints one line per project plus writes the full counts as JSON.
A zero means "no recorded call", not "never useful": Cowork, Codex and skills loaded by hooks are invisible.

    python3 scripts/usage_audit.py [--root ~/.claude/projects] [--out usage-all-projects.json]

Written for the 2026-11 cross-project clean-up (PolandEdu); a skill library audit is incomplete
without it, because library-audit measures what a skill costs, not whether anyone calls it.
"""

import argparse
import collections
import glob
import json
import os


def scan(root: str) -> dict[str, dict]:
    """Return {project folder: {sessions, first, last, skill, agent, mcp}} for every folder under root."""
    result: dict[str, dict] = {}
    for folder in sorted(os.listdir(root)):
        entry = {"sessions": set(), "first": "~", "last": "", "skill": collections.Counter(),
                 "agent": collections.Counter(), "mcp": collections.Counter()}
        for path in glob.glob(f"{root}/{folder}/**/*.jsonl", recursive=True):
            if "/subagents/" not in path:
                entry["sessions"].add(os.path.basename(path))
            with open(path, errors="ignore") as handle:
                for line in handle:
                    if '"tool_use"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    stamp = record.get("timestamp", "")[:10]
                    if stamp:
                        entry["last"] = max(entry["last"], stamp)
                        entry["first"] = min(entry["first"], stamp)
                    content = record.get("message", {}).get("content")
                    if not isinstance(content, list):
                        continue
                    for block in content:
                        if block.get("type") != "tool_use":
                            continue
                        name = block.get("name", "")
                        if name == "Skill":
                            entry["skill"][block["input"].get("skill", "?")] += 1
                        elif name in ("Agent", "Task"):
                            entry["agent"][block["input"].get("subagent_type", "general-purpose")] += 1
                        elif name.startswith("mcp__"):
                            entry["mcp"][name.split("__")[1]] += 1
        result[folder] = {"sessions": len(entry["sessions"]), "first": entry["first"], "last": entry["last"],
                          "skill": dict(entry["skill"].most_common()), "agent": dict(entry["agent"].most_common()),
                          "mcp": dict(entry["mcp"].most_common())}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", default=os.path.expanduser("~/.claude/projects"))
    parser.add_argument("--out", default="usage-all-projects.json")
    args = parser.parse_args()
    data = scan(args.root)
    with open(args.out, "w") as handle:
        json.dump(data, handle, indent=1)
    for folder, value in sorted(data.items(), key=lambda item: -item[1]["sessions"]):
        print(folder, value["sessions"], value["first"], value["last"], "skills", sum(value["skill"].values()),
              "agents", sum(value["agent"].values()), "mcp", sum(value["mcp"].values()))


if __name__ == "__main__":
    main()
