#!/usr/bin/env python3
"""Read-only local package discovery and explicit reviewed-package receipts.

No network, installation, canonical index writes or implicit package approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import build_index
import score_identity as si

PACKAGE_SCHEMA = "sgt.local-reviewed-package.v2"
REVIEW_SCHEMA = "sgt.reviewed-package-files.v1"
MAX_ROOTS = 16
MAX_ENTRIES = 512
MAX_BYTES = 64 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
MAX_DISCOVERY_BYTES = 16 * 1024 * 1024

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
DIGEST = re.compile(r"[0-9a-f]{64}")
ROOT_FILES = {"plugin.json", "BUILD_MANIFEST.json", "README.md", "LICENSE", "LICENSE.txt", "THIRD_PARTY_NOTICES.md"}
HOST_MANIFESTS = {".claude-plugin/plugin.json", ".codex-plugin/plugin.json"}
RUNTIME_DIRS = {"skills", "references", "scripts", "assets", "licenses",
                "methods", "sources", "templates", "agents"}
FORBIDDEN_PATH = re.compile(
    r"(?:^|[._-])(?:private|holdout|oracle|credential|credentials|secret|secrets|password|passwd|apikey)(?:[._-]|$)"
    r"|(?:^|[._-])(?:access|auth|api|refresh|session|bearer)[._-]?(?:token|tokens|key)(?:[._-]|$)",
    re.IGNORECASE,
)
EVALUATION_DIR = re.compile(r"(?:^|[._-])(?:eval|evaluation|evaluations)(?:[._-]|$)", re.IGNORECASE)
EVALUATION_CORPUS = re.compile(
    r"(?:^|[._-])(?:eval|evaluation)(?:[._-](?:corpus|data|dataset|cases|results|runs|answers|fixtures))(?:[._-]|$)"
    r"|^(?:eval|evaluation)\.(?:jsonl?|csv|ndjson|yaml|yml|parquet|zip)$", re.IGNORECASE,
)
FORBIDDEN_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx", ".sqlite", ".db"}
FORBIDDEN_COMPONENTS = {".git", ".env", ".ssh", ".aws", ".gnupg", ".skill-state",
                        "node_modules", "__pycache__", "out", "logs", "auth.json",
                        "tests", "fixtures", "cache", "sessions", "raw", ".netrc", ".npmrc", ".pypirc"}


def fail(reason: str) -> None:
    raise si.Unverified(reason)


def _path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value or "\\" in value or ":" in value or PureWindowsPath(value).drive
        or path.is_absolute() or path.as_posix() != value
        or any(p in (".", "..") for p in path.parts)
        or any(ord(ch) < 32 for ch in value)
    ):
        fail("invalid_package_path")
    return path


def _allowed_file(value: str) -> PurePosixPath:
    path = _path(value)
    if (
        any(p.lower() in FORBIDDEN_COMPONENTS or FORBIDDEN_PATH.search(p) for p in path.parts)
        or any(EVALUATION_DIR.search(p) for p in path.parts[:-1])
        or EVALUATION_CORPUS.search(path.name)
        or any(p.lower().startswith(".env.") for p in path.parts)
        or path.suffix.lower() in FORBIDDEN_SUFFIXES
    ):
        fail("forbidden_package_path")
    if value in ROOT_FILES or value in HOST_MANIFESTS:
        return path
    if len(path.parts) < 2 or path.parts[0] not in RUNTIME_DIRS:
        fail("outside_package_runtime_scope")
    if any(p.startswith(".") for p in path.parts):
        fail("forbidden_package_path")
    return path


def _read(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        fail("nonregular_package_file")
    if info.st_size > limit:
        fail("package_budget_exceeded")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        initial = os.fstat(stream.fileno())
        if not stat.S_ISREG(initial.st_mode):
            fail("nonregular_package_file")
        data = stream.read(limit + 1)
        final = os.fstat(stream.fileno())
    if len(data) > limit:
        fail("package_budget_exceeded")
    if (initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns) != (
        final.st_size, final.st_mtime_ns, final.st_ctime_ns
    ) or len(data) != initial.st_size:
        fail("package_file_changed_during_read")
    return data


def _json_value(raw: bytes) -> Any:
    return json.loads(raw, object_pairs_hook=si._strict_object, parse_constant=si._reject_constant)


def _json(raw: bytes) -> dict[str, Any]:
    value = _json_value(raw)
    if not isinstance(value, dict):
        fail("invalid_package_manifest")
    return value


def _package_fields(meta: dict[str, Any]) -> tuple[str, str]:
    name, version = meta.get("name"), meta.get("version")
    if (
        not isinstance(name, str) or len(name) > 64 or not SLUG.fullmatch(name)
        or not isinstance(version, str) or len(version) > 64 or not VERSION.fullmatch(version)
    ):
        fail("invalid_package_identity")
    return name, version


def _read_manifest(root: Path, relative: str) -> tuple[dict[str, Any], str]:
    path = si._checked_child(root, _allowed_file(relative).parts)
    raw = _read(path, MAX_METADATA_BYTES)
    return _json(raw), hashlib.sha256(raw).hexdigest()


def _slug(path: str) -> str:
    relative = _allowed_file(path)
    if len(relative.parts) != 3 or relative.parts[0] != "skills" or relative.name != "SKILL.md":
        fail("invalid_package_skill_path")
    slug = relative.parts[1]
    if len(slug) > 64 or not SLUG.fullmatch(slug):
        fail("invalid_package_skill_slug")
    return slug


def _skill_meta(raw: bytes, slug: str) -> dict[str, Any]:
    text = raw.decode("utf-8")
    header = build_index.FRONTMATTER_RE.match(text)
    if header:
        # The shared parser uses a small YAML subset and otherwise keeps the
        # last value of a repeated key. A package identity must not accept
        # ambiguous top-level declarations such as two distinct names.
        seen = set()
        for line in header.group(1).splitlines():
            match = re.match(r"^([A-Za-z0-9_-]+)\s*:", line)
            if match:
                key = match.group(1)
                if key in seen:
                    fail("duplicate_skill_frontmatter_key")
                seen.add(key)
    frontmatter = build_index.parse_frontmatter(text)
    if not frontmatter or frontmatter.get("name") != slug:
        fail("skill_name_path_mismatch")
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        fail("invalid_skill_description")
    return frontmatter


def _origin(root: Path) -> str:
    return hashlib.sha256(os.fsencode(str(root))).hexdigest()


def discover(roots: list[Path]) -> dict[str, Any]:
    """Bounded view of explicit package roots; no writes or host inference."""
    if not roots or len(roots) > MAX_ROOTS:
        fail("package_root_budget_exceeded")
    seen = set()
    rows = []
    packages = []
    total_bytes = 0
    visited = 0
    for supplied in roots:
        root = supplied.resolve(strict=True)
        if root in seen:
            fail("duplicate_package_root_alias")
        seen.add(root)
        meta, plugin_digest = _read_manifest(root, "plugin.json")
        name, version = _package_fields(meta)
        declarations = {}
        for host, rel in (("claude", ".claude-plugin/plugin.json"), ("codex", ".codex-plugin/plugin.json")):
            candidate = root / rel
            if candidate.exists() or candidate.is_symlink() or candidate.parent.is_symlink():
                m, digest = _read_manifest(root, rel)
                if _package_fields(m) != (name, version):
                    fail("host_manifest_identity_mismatch")
                declarations[host] = digest
        origin = _origin(root)
        packages.append({"package": name, "version": version, "origin_sha256": origin,
                         "plugin_sha256": plugin_digest, "declared_manifest_sha256": declarations})
        skills = si._checked_child(root, ("skills",))
        if not skills.is_dir():
            fail("missing_package_skills_directory")
        children = []
        for child in skills.iterdir():
            visited += 1
            if visited > MAX_ENTRIES:
                fail("package_discovery_budget_exceeded")
            children.append(child)
        package_start = len(rows)
        for child in sorted(children, key=lambda p: p.name):
            # INDEX.jsonl is derived by SGT and is not an alternate package manifest.
            if child.name == "INDEX.jsonl" and not child.is_symlink() and child.is_file():
                continue
            child = si._checked_child(root, ("skills", child.name))
            if not child.is_dir():
                fail("unexpected_package_skills_entry")
            rel = f"skills/{child.name}/SKILL.md"
            slug = _slug(rel)
            skill_file = si._checked_child(root, _path(rel).parts)
            raw = _read(skill_file, min(MAX_METADATA_BYTES, MAX_DISCOVERY_BYTES - total_bytes))
            total_bytes += len(raw)
            frontmatter = _skill_meta(raw, slug)
            governance = build_index.governance_metadata(frontmatter)
            tier = governance.get("tier", "unknown")
            if tier not in ("stable", "preview", "experimental", "internal"):
                tier = "unknown"
            digest = hashlib.sha256(raw).hexdigest()
            logical = f"{name}:{slug}"
            description = frontmatter["description"]
            rows.append({"logical_key": logical, "package": name, "version": version,
                         "slug": slug, "origin_sha256": origin, "relative_path": rel,
                         "skill_sha256": digest,
                         "selection_key": f"{logical}@{origin}:{version}:{plugin_digest}:{digest}",
                         "tier": tier, "description": description[:512],
                         "description_truncated": len(description) > 512,
                         "host_exports": {"codex": None, "claude": None},
                         "installation_authorized": False})
        if len(rows) == package_start:
            fail("empty_package_skills_directory")
    package_counts = {}
    for package in packages:
        key = package["package"]
        package_counts[key] = package_counts.get(key, 0) + 1
    for row in rows:
        # Distinguish exact sources even when package names and slugs collide.
        row["requires_exact_source"] = package_counts[row["package"]] > 1
    return {"schema": "sgt.package-discovery-view.v1", "status": "complete",
            "packages": packages, "entries": rows, "canonical_index_written": False}


def reviewed_identity(root: Path, review: Path, expected_digest: str, skill_path: str) -> dict[str, Any]:
    """Bind the entire explicit reviewed package file set, rejecting extras."""
    if not DIGEST.fullmatch(expected_digest):
        fail("invalid_expected_manifest_digest")
    root = root.resolve(strict=True)
    # The independent review manifest must be outside the package. Its digest
    # is pinned by the caller, never calculated as an approval by this helper.
    if review.is_symlink():
        fail("symlinked_review_manifest")
    review = review.resolve(strict=True)
    try:
        review.relative_to(root)
    except ValueError:
        pass
    else:
        fail("review_manifest_inside_package")
    raw = _read(review, MAX_METADATA_BYTES)
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        fail("review_manifest_digest_mismatch")
    review_doc = _json(raw)
    if set(review_doc) != {"schema", "package", "version", "files"} or review_doc.get("schema") != REVIEW_SCHEMA:
        fail("invalid_review_manifest")
    name, version = _package_fields({"name": review_doc["package"], "version": review_doc["version"]})
    files = review_doc["files"]
    if not isinstance(files, dict) or not files or len(files) > MAX_ENTRIES:
        fail("invalid_review_file_set")
    slug = _slug(skill_path)
    if "plugin.json" not in files or skill_path not in files:
        fail("missing_package_manifest_or_selected_skill")
    expected_dirs = set()
    for path, digest in files.items():
        relative = _allowed_file(path)
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            fail("invalid_review_file_digest")
        expected_dirs.update(p.as_posix() for p in relative.parents if p != PurePosixPath("."))
    # Enumerate names first. Unlisted or forbidden files are rejected before
    # reading any bytes from the package (including secrets or held-out files).
    present = {}
    total_entries = 0
    def walk(directory: Path) -> None:
        nonlocal total_entries
        for node in directory.iterdir():
            total_entries += 1
            if total_entries > MAX_ENTRIES:
                fail("package_budget_exceeded")
            rel = node.relative_to(root).as_posix()
            kind = node.lstat().st_mode
            if stat.S_ISDIR(kind):
                if rel not in expected_dirs:
                    fail("unreviewed_package_directory")
                walk(si._checked_child(root, _path(rel).parts))
            else:
                _allowed_file(rel)
                if rel not in files:
                    fail("unreviewed_package_file")
                if not stat.S_ISREG(kind):
                    fail("nonregular_package_file")
                present[rel] = si._checked_child(root, _path(rel).parts)
    walk(root)
    if set(present) != set(files):
        fail("reviewed_file_missing")
    actual = {}
    total = 0
    for rel in sorted(present):
        path = si._checked_child(root, _path(rel).parts)
        digest, n = si._hash_file(path, MAX_BYTES - total)
        total += n
        if digest != files[rel]:
            fail("reviewed_file_digest_mismatch")
        if path.suffix.lower() == ".json":
            # Validate every reviewed JSON file, not just package metadata.
            # JSON templates may be arrays; duplicate/non-JSON keys/constants
            # never reach a reusable receipt.
            json_bytes = _read(path, MAX_METADATA_BYTES)
            if hashlib.sha256(json_bytes).hexdigest() != digest:
                fail("reviewed_file_digest_mismatch")
            _json_value(json_bytes)
        actual[rel] = digest
    # Re-read metadata and selected skill only if their bytes still match.
    meta, digest = _read_manifest(root, "plugin.json")
    if digest != actual["plugin.json"] or _package_fields(meta) != (name, version):
        fail("reviewed_package_identity_mismatch")
    for rel in HOST_MANIFESTS.intersection(actual):
        m, digest = _read_manifest(root, rel)
        if digest != actual[rel] or _package_fields(m) != (name, version):
            fail("host_manifest_identity_mismatch")
    skill_raw = _read(si._checked_child(root, _path(skill_path).parts), MAX_METADATA_BYTES)
    if hashlib.sha256(skill_raw).hexdigest() != actual[skill_path]:
        fail("reviewed_skill_changed")
    _skill_meta(skill_raw, slug)
    # Detect ordinary additions/removals/aliases during the digest pass as
    # well. Stable inputs remain a caller precondition, not a TOCTOU sandbox.
    present.clear()
    total_entries = 0
    walk(root)
    if set(present) != set(files):
        fail("reviewed_file_missing")
    canonical = json.dumps({"schema": REVIEW_SCHEMA, "package": name, "version": version,
                            "files": actual}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {"schema": PACKAGE_SCHEMA, "package": name, "version": version,
            "origin_sha256": _origin(root), "relative_path": skill_path,
            "skill_sha256": actual[skill_path], "package_manifest_sha256": actual["plugin.json"],
            "artifact_set_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            "review_manifest_sha256": expected_digest}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("discover")
    search.add_argument("--package-root", type=Path, action="append", required=True)
    for command in ("identity", "lookup"):
        p = sub.add_parser(command)
        p.add_argument("--package-root", required=True, type=Path)
        p.add_argument("--review-manifest", required=True, type=Path)
        p.add_argument("--expected-manifest-sha256", required=True)
        p.add_argument("--skill-path", required=True)
        if command == "lookup":
            p.add_argument("--scores", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "discover":
            output = discover(args.package_root)
        else:
            identity = reviewed_identity(args.package_root, args.review_manifest,
                                         args.expected_manifest_sha256, args.skill_path)
            output = {"status": "identified", "artifact_identity": identity} if (
                args.command == "identity"
            ) else si.lookup(identity, args.scores)
    except si.Unverified as exc:
        output = si._unverified(str(exc))
    except (OSError, ValueError, RuntimeError, RecursionError, UnicodeError):
        output = si._unverified("package_unavailable_or_invalid")
    print(json.dumps(output, sort_keys=True))
    return 0 if output["status"] in ("complete", "identified", "verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
