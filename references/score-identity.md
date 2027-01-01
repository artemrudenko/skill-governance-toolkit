# Artifact score identity

A cached evaluation is evidence about the exact artifact scored, not a skill
name, display category, version string, or host registration. The existing
`INDEX.jsonl` format and project-relative `out/scores/index.jsonl` store stay
unchanged except for the additive receipt field below.

## Identify one local source

Use the path conventions in [path resolution](path-resolution.md), but
identity and receipt lookup require a **trusted SGT installation root**.
Resolve it from a caller-approved explicit `SGT_ROOT` or the known SGT
plugin installation itself. A target directory or CWD merely containing
`scripts/` and `skills/` is not evidence that it is SGT. Do not execute a
helper found by that fallback or in an unreviewed target package. Verify
the helper path against the trusted installation/runtime manifest; if its
origin is ambiguous, leave quality unverified instead of running it.

Use the **actual discovered skills directory** as the source root, and the
normalized POSIX path to the artifact within that directory (for example
`example/SKILL.md`, not `skills/example/SKILL.md`). Existing managed index
paths are relative to the source directory's parent; resolve them using the
discovery contract first, verify containment, then pass the root-relative path.
Never infer a source from a bare name or follow an index entry outside its
configured source. For an explicitly evaluated path, identify its matching
discovery root; if there is none or multiple ambiguous roots, do not bind a
reusable score. Distinct local roots are distinct origins. Remote-only
sources have no supported cached identity here; do not download them solely
to obtain a score.

With the toolkit root already resolved, execute:

```bash
python3 "$SGT_ROOT/scripts/score_identity.py" identity \
  --source-root "$SOURCE_SKILLS_DIRECTORY" --skill-path "$SKILL_ROOT_RELATIVE_PATH"
```

This standard-library helper returns JSON with `status: "identified"`
and an `artifact_identity` object:

- `schema`: versioned identity scope (`sgt.local-skill-directory.v1`).
- `origin_sha256`: SHA-256 of the canonical local source-root path.
- `relative_path`: the exact root-relative SKILL.md path.
- `skill_sha256`: SHA-256 of the literal SKILL.md bytes.
- `artifact_set_sha256`: SHA-256 of a deterministic manifest of every
  relative directory and every regular file path/content digest in the
  skill's own directory, including bundled references, scripts and assets.

The helper emits no file contents or absolute source paths. It refuses
symlink descendants (including symlinked skills), missing files, nonregular
files, invalid paths, and an artifact beyond 512 entries or 64 MiB total.
An explicit source-root alias resolves to its canonical local root. A move
to a different root requires new evidence. Failure produces
`status: "unverified"` and a nonzero exit; never substitute a guessed digest.

## Save a receipt

The evaluator captures the identity before reading the complete file, binds
it to the evaluation and any checkpoint, and recomputes it from the original
source immediately before saving. Save the **entire unchanged helper object**
as `artifact_identity`. Otherwise save `artifact_identity: null`.
Do not overwrite or migrate old JSONL rows.

The identity scope binds the skill directory, not arbitrary dependencies
elsewhere. A separately reviewed, explicitly pinned runtime package may use
the [package identity](package-identity.md) instead. If evaluation materially
relies on unbound target files, helpers, references, unavailable inputs, or
an incomplete evaluation, save a null identity and describe the limitation.
A malformed or failed package identity must not fall back to directory identity. An evaluator-side rubric is not a target artifact. A reduced
or incomplete security scan must not yield a verified receipt. This is a
conservative pre/post byte check: evaluate stable inputs; it is not an
immutable sandbox or protection against a hostile concurrent filesystem
writer.

Keep legacy `skill_name` and `skill_path` for display and aggregate analysis.
They are **not** join keys. Phase 2 numerical and safety verdict fields remain
required. Persist the original skill's identity, never the rewrite's.

## Lookup a receipt

After semantic shortlisting, before ranking recommendations, use the same
source root/path and the current project's existing score store:

```bash
python3 "$SGT_ROOT/scripts/score_identity.py" lookup \
  --source-root "$SOURCE_SKILLS_DIRECTORY" --skill-path "$SKILL_ROOT_RELATIVE_PATH" \
  --scores "$PROJECT_ROOT/out/scores/index.jsonl"
```

Accept `quality`, `tier`, `safety_gate_triggered` and
`direct_use_eligible` only if the exit is zero and `status: "verified"`.
A nonzero exit is unverified. Keep the JSON reason for diagnosis. The helper selects the
latest date among exact identity matches. Conflicting decisions on that date,
invalid receipts, an absent/invalid/oversized store (8 MiB; duplicate
JSON keys and non-JSON numeric constants rejected), missing
identity, or a stale artifact return `quality: null` and an explicit
unverified reason. A verified safety gate is an explicit rejection, even
with a high numeric score. If the helper is unavailable, the result must
remain unverified. No fallback to a name or path, even if it seems unique.

The receipt is an advisory source-quality result from the authorized local
score store, not an authenticated signature, installation verification, host
execution test, or permission to run the skill. No change to host discovery
or runtime state follows from attaching a score.
