#!/usr/bin/env python3
"""Aggregate recorded Claude Code tool calls in an explicit, bounded local scope."""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import re
import stat
import sys
from pathlib import Path


MAX_FILES = 512
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_ENTRIES = 20000
MAX_DEPTH = 16
LABEL = re.compile(r"[A-Za-z0-9._:/-]{1,128}\Z")


def _project() -> dict:
    return {"sessions": 0, "first": None, "last": None,
            "skill": collections.Counter(), "agent": collections.Counter(),
            "mcp": collections.Counter()}


def _stamp(value: object) -> str | None:
    if isinstance(value, str) and len(value) >= 10:
        try:
            return datetime.date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    return None


def _label(value: object) -> bool:
    return isinstance(value, str) and LABEL.fullmatch(value) is not None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("non-JSON constant")


def _record(raw: bytes, entry: dict, issues: collections.Counter) -> None:
    try:
        record = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError):
        issues["invalid_json"] += 1
        return
    if not isinstance(record, dict):
        issues["invalid_record"] += 1
        return
    # Other transcript records (user, system, tool results) are not tool calls.
    if record.get("type") != "assistant":
        return
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        issues["invalid_assistant_record"] += 1
        return
    content = message.get("content")
    if isinstance(content, str):
        return
    if not isinstance(content, list):
        issues["invalid_assistant_record"] += 1
        return
    for block in content:
        if not isinstance(block, dict):
            issues["invalid_content_block"] += 1
            continue
        if block.get("type") != "tool_use":
            continue
        name = block.get("name")
        if not isinstance(name, str) or not name:
            issues["invalid_tool_call"] += 1
            continue
        kind = label = None
        if name in ("Skill", "Agent", "Task"):
            args = block.get("input")
            if not isinstance(args, dict):
                issues["invalid_tool_call"] += 1
                continue
            if name == "Skill":
                kind, label = "skill", args.get("skill")
            else:
                kind, label = "agent", args.get("subagent_type", "general-purpose")
        elif name.startswith("mcp__"):
            parts = name.split("__", 2)
            kind, label = "mcp", parts[1] if len(parts) == 3 else None
        else:
            continue
        if not _label(label):
            issues["invalid_tool_name"] += 1
            continue
        entry[kind][label] += 1
        stamp = _stamp(record.get("timestamp"))
        if stamp is None:
            issues["invalid_timestamp"] += 1
            continue
        entry["first"] = min(entry["first"], stamp) if entry["first"] else stamp
        entry["last"] = max(entry["last"], stamp) if entry["last"] else stamp


def scan(root: str | Path, *, project: str | None = None,
         max_files: int = MAX_FILES, max_bytes: int = MAX_BYTES,
         max_line_bytes: int = MAX_LINE_BYTES, max_entries: int = MAX_ENTRIES,
         max_depth: int = MAX_DEPTH) -> dict:
    """Scan only directories under the explicit root; return partial on omissions."""
    limits = {"files": max_files, "bytes": max_bytes, "line_bytes": max_line_bytes,
              "entries": max_entries, "depth": max_depth}
    # Library callers cannot accidentally remove hard resource ceilings.
    hard = (MAX_FILES, MAX_BYTES, MAX_LINE_BYTES, MAX_ENTRIES, MAX_DEPTH)
    if any(type(n) is not int or not 1 <= n <= cap
           for n, cap in zip(limits.values(), hard)):
        raise ValueError("invalid scan limits")
    if project is not None and (not project or project in (".", "..") or
                                "/" in project or "\\" in project or Path(project).name != project or Path(project).drive):
        raise ValueError("project must be a single directory name")
    report = {"schema": "sgt.local-usage.v1", "status": "complete",
              "limits": limits, "observed": {"files": 0, "bytes": 0, "entries": 0},
              "issues": {}, "projects": {}}
    totals = report["observed"]
    issues = collections.Counter()
    results = report["projects"]

    def entries(directory: Path):
        """Bound enumeration as well as file reads, without following links."""
        try:
            with os.scandir(directory) as iterator:
                for item in iterator:
                    if totals["entries"] >= max_entries:
                        issues["entry_budget"] += 1
                        return
                    totals["entries"] += 1
                    yield item
        except OSError:
            issues["directory_unreadable"] += 1

    def read_file(path: Path, entry: dict, count_session: bool) -> None:
        if totals["files"] >= max_files:
            issues["file_budget"] += 1
            return
        totals["files"] += 1
        try:
            path.resolve(strict=True).relative_to(base)
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                issues["nonregular_or_linked_file"] += 1
                return
            flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
                     getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
            fd = os.open(path, flags)
            with os.fdopen(fd, "rb") as handle:
                opened = os.fstat(handle.fileno())
                if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or
                        (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
                    issues["file_changed"] += 1
                    return
                remaining = opened.st_size
                if remaining > max_bytes - totals["bytes"]:
                    issues["byte_budget"] += 1
                    return
                if count_session:
                    entry["sessions"] += 1
                while remaining:
                    raw = handle.readline(min(max_line_bytes + 1, remaining))
                    if not raw:
                        issues["file_changed"] += 1
                        break
                    totals["bytes"] += len(raw)
                    remaining -= len(raw)
                    if len(raw) > max_line_bytes:
                        issues["line_budget"] += 1
                        break
                    _record(raw, entry, issues)
                after = os.fstat(handle.fileno())
                if (after.st_size, after.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns):
                    issues["file_changed"] += 1
        except (OSError, ValueError, RuntimeError):
            issues["file_unreadable_or_outside_scope"] += 1

    def walk(directory: Path, relative: Path, entry: dict, depth: int) -> None:
        if depth > max_depth:
            issues["depth_budget"] += 1
            return
        try:
            directory.resolve(strict=True).relative_to(base)
            if directory.is_symlink():
                issues["skipped_link"] += 1
                return
        except (OSError, ValueError, RuntimeError):
            issues["directory_outside_scope"] += 1
            return
        for item in entries(directory):
            try:
                if item.is_symlink():
                    issues["skipped_link"] += 1
                elif item.is_dir(follow_symlinks=False):
                    walk(Path(item.path), relative / item.name, entry, depth + 1)
                elif item.name.endswith(".jsonl"):
                    if item.is_file(follow_symlinks=False):
                        if totals["files"] >= max_files:
                            issues["file_budget"] += 1
                            break
                        read_file(Path(item.path), entry, "subagents" not in relative.parts)
                    else:
                        issues["nonregular_or_linked_file"] += 1
            except OSError:
                issues["directory_entry_unreadable"] += 1

    try:
        candidate = Path(root).expanduser()
        if candidate.is_symlink():
            issues["skipped_link"] += 1
        else:
            base = candidate.resolve(strict=True)
            if not base.is_dir():
                issues["root_not_directory"] += 1
            elif project is not None:
                selected = base / project
                if selected.is_symlink():
                    issues["skipped_link"] += 1
                elif not selected.is_dir():
                    issues["project_not_directory"] += 1
                else:
                    results[project] = _project()
                    walk(selected, Path("."), results[project], 1)
            else:
                for child in entries(base):
                    if child.is_symlink():
                        issues["skipped_link"] += 1
                    elif child.is_dir(follow_symlinks=False):
                        results[child.name] = _project()
                        walk(Path(child.path), Path("."), results[child.name], 1)
    except (OSError, ValueError, RuntimeError):
        issues["root_unreadable"] += 1

    report["issues"] = dict(issues)
    if issues:
        report["status"] = "partial"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="Local directory containing Claude project transcript folders.")
    parser.add_argument("--project", help="Exact child project folder name; no traversal or wildcard.")
    parser.add_argument("--out", type=Path, help="Optional new JSON file; never overwritten. Default: stdout.")
    args = parser.parse_args()
    try:
        data = scan(args.root, project=args.project)
        payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if args.out is None:
            sys.stdout.write(payload)
        else:
            # Exclusive create also refuses an existing (including dangling) symlink.
            fd = os.open(args.out.expanduser(), os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            print("Local usage report: " + data["status"])
        return 0 if data["status"] == "complete" else 2
    except (OSError, ValueError):
        print("Usage audit failed: invalid scope or output unavailable (existing output is never overwritten).",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
