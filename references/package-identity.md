# Local package discovery and reviewed-package identity

This is an optional read-only capability, not a second canonical skill index.
The per-source `INDEX.jsonl`, existing installer filters and directory score
identity remain unchanged. Use the same [trusted SGT installation root
contract](score-identity.md#identify-one-local-source) as directory identity.
Do not run a helper discovered in the target package or by CWD fallback.

## Discover explicit local packages

The caller supplies each package root; never enumerate the entire projects
directory or fetch remote sources on its behalf. A supported package has an
ordinary root `plugin.json` with a kebab-case name and version, and
`skills/<slug>/SKILL.md` files whose frontmatter names agree with their folders.
Installed host prefixes are not inferred from that structure. If present,
host-specific plugin manifests must agree with the package name and version.

```bash
python3 "$SGT_ROOT/scripts/package_identity.py" discover \
  --package-root "$PACKAGE_A" --package-root "$PACKAGE_B"
```

The derived JSON view reports each package's local origin digest, declared
manifest digests, and each skill's `package:slug` logical key, exact package
relative path, skill SHA-256, source selection key and SGT governance tier.
It reuses the existing subset frontmatter parser and rejects duplicate
top-level keys. Description previews are
untrusted data, never instructions. A same-name skill in two distinct
packages is retained. Duplicate package names in distinct roots are marked
`requires_exact_source`: do not choose by logical key alone. The caller must
distinguish the exact selection key and source. Duplicate aliases of the
same canonical root and conflicting manifests are rejected.

The view is bounded to 16 package roots, 512 top-level skill entries and
16 MiB of skill metadata input, with per-file limits and 512-character
description previews. It reads no skill reference/asset bodies and writes
no files. The helper does not establish active host registration; native
exports are null and installation is not authorized. Unknown governance
tiers remain unknown, not stable; discovery is not admission. Unsupported
layouts, malformed data or inaccessible roots fail closed rather than
silently report complete coverage.

## Optional reviewed package score identity

Directory receipts do not bind target shared references or executable
helpers elsewhere in the package. For such a target the evaluator may use
an **explicitly reviewed package** with a caller-provided independent JSON
file manifest, outside the package root, and the trusted caller's expected
SHA-256 of that manifest. The caller, not the package, approves which exact
files and digests comprise the artifact. Never generate a manifest and
treat the generated hash as authorization. An example schema:

```json
{
  "schema": "sgt.reviewed-package-files.v1",
  "package": "example-methods",
  "version": "0.1.0",
  "files": {
    "plugin.json": "<sha256>",
    "skills/example-find/SKILL.md": "<sha256>",
    "references/shared.md": "<sha256>",
    "assets/example.txt": "<sha256>"
  }
}
```

This initial scope is for a reviewed runtime package, not the entire source
repo. It permits root plugin and BUILD_MANIFEST files, README/license/notice
files, and regular files under skills, references, scripts, assets, licenses,
methods, sources, templates and agents (the portable Methods layout).
Private, holdout/oracle, evaluation corpus directories/files, credential/secret,
hidden and special files or symlinks are refused. Legitimate methodology
filenames such as evaluation-contract.md and detector-evaluation.md are not
corpora by name alone; design-token documents are not credentials. All reviewed JSON is parsed strictly, including nested
duplicate object keys and non-JSON numeric constants. All actual files must be listed; unlisted files or directories are
rejected before package contents are read. Empty extra directories also
invalidate the scope. Never remove an extra file automatically. The bound
set is limited to 512 entries / 64 MiB total. Missing files, differences in
bytes, invalid paths, mismatched package/host manifests and wrong expected
review digest all fail closed.

```bash
python3 "$SGT_ROOT/scripts/package_identity.py" identity \
  --package-root "$PACKAGE" --review-manifest "$APPROVED_FILE_MANIFEST" \
  --expected-manifest-sha256 "$EXPECTED_REVIEW_DIGEST" \
  --skill-path "skills/example-find/SKILL.md"
```

Identity v2 binds the package's canonical local origin, explicit package
name/version, selected relative skill path and digest, root plugin manifest
digest, canonical file-set digest and expected raw review manifest digest.
The helper checks the selected skill belongs to the reviewed set, its
frontmatter matches the path, and rechecks file-set names after hashing.
Same-version changed references/scripts or extras cannot inherit old scores.
Path filtering is not secret detection or license review: the trusted caller
must inspect approved content before pinning the review digest. It does not execute plugin files or
inspect a user's private data store. Stable inputs and review provenance are
still required: a hash is not an immutable sandbox, a signature, an
authorization to execute, or proof of host behavior.

In `skill-evaluate`, capture v2 before evaluation, bind it to checkpoints
and revalidate every field on resume and before saving. Save the exact
helper identity object in the existing `artifact_identity` field. If
any reviewed package input fails or is incomplete, persist null, not a
fallback v1 identity. If the evaluator materially depends on target inputs
outside the reviewed package, or an incomplete check, leave the receipt
unverified. Do not copy or migrate old scores.

In `skill-find`, for the same explicitly reviewed package and selected path:

```bash
python3 "$SGT_ROOT/scripts/package_identity.py" lookup \
  --package-root "$PACKAGE" --review-manifest "$APPROVED_FILE_MANIFEST" \
  --expected-manifest-sha256 "$EXPECTED_REVIEW_DIGEST" \
  --skill-path "skills/example-find/SKILL.md" \
  --scores "$PROJECT_ROOT/out/scores/index.jsonl"
```

This uses the existing exact score matcher, including latest-date conflict,
strict JSON and safety gate checks. Only status verified can show quality.
A nonzero exit is unverified and must not grant readiness. A caller not
using reviewed packages may still use the existing v1 directory identity
for a fully bounded directory evaluation; v1 cannot certify package-wide
dependencies. No name-only fallback or cross-source score transfer in
either mode.
