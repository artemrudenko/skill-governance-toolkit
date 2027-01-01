#!/usr/bin/env python3
"""Bind a cached SGT evaluation to one local skill artifact; never execute it.

Only a caller-selected local source is supported. Remote or unbound sources remain
unverified. Hashing is bounded and returns no skill contents or absolute paths.
This is source evidence, not proof of installation, runtime behavior, or safety.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SCHEMA = "sgt.local-skill-directory.v1"
MAX_FILES = 512
MAX_BYTES = 64 * 1024 * 1024
MAX_SCORE_BYTES = 8 * 1024 * 1024


class Unverified(ValueError):
    """A bounded artifact or trusted identity could not be established."""


def _relative_skill_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value or "\\" in value or PureWindowsPath(value).drive
        or path.is_absolute() or path.as_posix() != value
        or any(p in (".", "..") for p in path.parts)
        or path.name != "SKILL.md" or len(path.parts) < 2
    ):
        raise Unverified("invalid_skill_path")
    return path


def _checked_child(root: Path, parts: tuple[str, ...]) -> Path:
    child = root
    for part in parts:
        child = child / part
        # Reject symlinks even if their current destination is inside the source.
        if child.is_symlink():
            raise Unverified("symlinked_artifact")
    if child.resolve(strict=True) != child:
        raise Unverified("unresolved_artifact")
    try:
        child.relative_to(root)
    except ValueError as exc:
        raise Unverified("source_escape") from exc
    return child


def _hash_file(path: Path, remaining: int) -> tuple[str, int]:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise Unverified("nonregular_artifact")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        initial = os.fstat(stream.fileno())
        if not stat.S_ISREG(initial.st_mode):
            raise Unverified("nonregular_artifact")
        if initial.st_size > remaining:
            raise Unverified("artifact_budget_exceeded")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = stream.read(min(1024 * 1024, remaining - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > remaining:
                raise Unverified("artifact_budget_exceeded")
            digest.update(chunk)
        final = os.fstat(stream.fileno())
        if (initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns) != (
            final.st_size, final.st_mtime_ns, final.st_ctime_ns
        ) or size != initial.st_size:
            raise Unverified("artifact_changed_during_read")
    return digest.hexdigest(), size


def artifact_identity(source_root: Path, skill_path: str) -> dict[str, str]:
    """source_root is the exact discovered skills directory (not its parent)."""
    relative = _relative_skill_path(skill_path)
    root = source_root.resolve(strict=True)
    if not root.is_dir():
        raise Unverified("invalid_source_root")
    target = _checked_child(root, relative.parts)
    skill_dir = target.parent
    files: list[tuple[str, str]] = []
    directories: list[str] = []
    total = 0
    visited = 0

    def walk(directory: Path) -> None:
        nonlocal total, visited
        children = []
        for node in directory.iterdir():
            children.append(node)
            if visited + len(children) > MAX_FILES:
                raise Unverified("artifact_budget_exceeded")
        for node in sorted(children, key=lambda p: p.name):
            visited += 1
            if visited > MAX_FILES:
                raise Unverified("artifact_budget_exceeded")
            node = _checked_child(root, node.relative_to(root).parts)
            rel = node.relative_to(skill_dir).as_posix()
            kind = node.lstat().st_mode
            if stat.S_ISDIR(kind):
                directories.append(rel)
                walk(node)
            else:
                checksum, size = _hash_file(node, MAX_BYTES - total)
                total += size
                files.append((rel, checksum))

    walk(skill_dir)
    hashes = dict(files)
    if "SKILL.md" not in hashes:
        raise Unverified("missing_skill")
    # Include file contents, relative names, and directory presence. Empty
    # references/scripts/assets directories affect the evaluator too.
    manifest = json.dumps(
        {"files": sorted(files), "directories": sorted(directories)},
        ensure_ascii=True, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    return {
        "schema": SCHEMA,
        "origin_sha256": hashlib.sha256(os.fsencode(str(root))).hexdigest(),
        "relative_path": relative.as_posix(),
        "skill_sha256": hashes["SKILL.md"],
        "artifact_set_sha256": hashlib.sha256(manifest).hexdigest(),
    }


def _unverified(reason: str) -> dict[str, Any]:
    return {
        "status": "unverified",
        "reason": reason,
        "quality": None,
        "tier": None,
        "safety_gate_triggered": None,
        "direct_use_eligible": False,
    }


def _date(value: Any) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("invalid date")
    return date.fromisoformat(value)


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("non-JSON constant")


def lookup(identity: dict[str, str], scores: Path) -> dict[str, Any]:
    """Use only the latest *exact* artifact receipt, never legacy name/path joins."""
    try:
        info = scores.lstat()
        if not stat.S_ISREG(info.st_mode):
            return _unverified("nonregular_score_store")
        if info.st_size > MAX_SCORE_BYTES:
            return _unverified("score_store_budget_exceeded")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(scores, flags)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return _unverified("nonregular_score_store")
            raw = stream.read(MAX_SCORE_BYTES + 1)
        if len(raw) > MAX_SCORE_BYTES:
            return _unverified("score_store_budget_exceeded")
        records = [
            json.loads(line, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
            for line in raw.splitlines() if line.strip()
        ]
        if any(not isinstance(row, dict) for row in records):
            return _unverified("invalid_score_store")
    except FileNotFoundError:
        return _unverified("score_store_missing")
    except (OSError, ValueError):
        return _unverified("invalid_score_store")

    exact = [row for row in records if row.get("artifact_identity") == identity]
    if not exact:
        return _unverified("no_exact_artifact_receipt")
    try:
        latest = max(_date(row.get("date")) for row in exact)
        receipts = [row for row in exact if _date(row.get("date")) == latest]
        decisions = set()
        for row in receipts:
            score = row.get("score")
            tier = row.get("tier")
            gate = row.get("safety_gate_triggered")
            if (
                type(score) is not int or not 0 <= score <= 100
                or tier not in ("green", "yellow", "orange", "red")
                or type(gate) is not bool
            ):
                return _unverified("invalid_exact_receipt")
            expected = "red" if gate or score < 40 else (
                "orange" if score < 60 else "yellow" if score < 80 else "green"
            )
            if tier != expected:
                return _unverified("inconsistent_exact_receipt")
            decisions.add((score, tier, gate))
        if len(decisions) != 1:
            return _unverified("conflicting_latest_receipts")
        score, tier, gate = decisions.pop()
    except (TypeError, ValueError):
        return _unverified("invalid_exact_receipt")
    return {
        "status": "verified",
        "reason": "exact_artifact_receipt",
        "quality": score,
        "tier": tier,
        "safety_gate_triggered": gate,
        "direct_use_eligible": score >= 70 and not gate,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("identity", "lookup"))
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--skill-path", required=True)
    parser.add_argument("--scores", type=Path)
    args = parser.parse_args()
    if args.command == "lookup" and args.scores is None:
        parser.error("lookup requires --scores")
    try:
        identity = artifact_identity(args.source_root, args.skill_path)
        output = {"status": "identified", "artifact_identity": identity} if (
            args.command == "identity"
        ) else lookup(identity, args.scores)
    except Unverified as exc:
        output = _unverified(str(exc))
    except (OSError, RuntimeError, RecursionError, UnicodeError):
        output = _unverified("artifact_unavailable")
    print(json.dumps(output, sort_keys=True))
    return 0 if output["status"] in ("identified", "verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
