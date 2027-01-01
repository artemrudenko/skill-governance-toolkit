#!/usr/bin/env python3
"""Offline two-package discovery and independently pinned package receipt controls."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import package_identity as pi
import score_identity as si


HELPER = Path(__file__).with_name("package_identity.py")
SKILL = "skills/design-system/SKILL.md"
SKILL_BODY = b"---\nname: design-system\ndescription: Design shared components.\n---\n# Original\n"


class PackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = self.root / "one"
        self.b = self.root / "two"
        self.fixture(self.a, "alpha-methods")
        self.fixture(self.b, "beta-methods")
        self.review = self.root / "approved.json"
        self.scores = self.root / "scores.jsonl"

    def fixture(self, root: Path, name: str) -> None:
        for directory in ("skills/design-system", "references", "scripts", ".codex-plugin",
                          "methods", "sources", "templates", "agents"):
            (root / directory).mkdir(parents=True)
        meta = {"name": name, "version": "0.1.0"}
        for path in ("plugin.json", ".codex-plugin/plugin.json"):
            (root / path).write_text(json.dumps(meta), encoding="utf-8")
        (root / SKILL).write_bytes(SKILL_BODY)
        (root / "references/shared.md").write_bytes(b"Reviewed reference.")
        (root / "references/component-and-token-contract.md").write_text("Semantic design tokens.")
        (root / "scripts/helper.py").write_bytes(b"print('fixture only')")
        (root / "methods/evaluation-contract.md").write_text("[agent](../agents/reviewer.md)")
        (root / "sources/detector-evaluation.md").write_text("Reviewed measurement method.")
        (root / "agents/reviewer.md").write_text("[source](../sources/detector-evaluation.md)")
        (root / "templates/receipt.json").write_text('{"status":"example"}')
        (root / "BUILD_MANIFEST.json").write_text('{"version":"0.1.0"}')

    def reviewed_fixture(self, root: Path | None = None) -> str:
        # Test oracle: explicit expected paths, never production auto-approval.
        source = root if root is not None else self.a
        meta = json.loads((source / "plugin.json").read_text())
        paths = ["plugin.json", ".codex-plugin/plugin.json", SKILL,
                 "references/shared.md", "references/component-and-token-contract.md",
                 "scripts/helper.py", "BUILD_MANIFEST.json",
                 "methods/evaluation-contract.md", "sources/detector-evaluation.md",
                 "agents/reviewer.md", "templates/receipt.json"]
        doc = {"schema": pi.REVIEW_SCHEMA, "package": meta["name"], "version": meta["version"],
               "files": {p: hashlib.sha256((source / p).read_bytes()).hexdigest() for p in paths}}
        raw = json.dumps(doc).encode()
        self.review.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def identity(self, digest: str | None = None, root: Path | None = None) -> dict:
        if digest is None:
            digest = self.reviewed_fixture(root)
        return pi.reviewed_identity(root if root is not None else self.a, self.review, digest, SKILL)

    def test_two_roots_same_slug_distinct_source_keys_unknown_tier_and_no_index_write(self):
        existing_index = self.a / "skills/INDEX.jsonl"
        index_bytes = b'{"name":"design-system","path":"skills/design-system/SKILL.md"}\n'
        existing_index.write_bytes(index_bytes)
        view = pi.discover([self.a, self.b])
        self.assertEqual(view["status"], "complete")
        self.assertFalse(view["canonical_index_written"])
        a, b = view["entries"]
        self.assertEqual(a["logical_key"], "alpha-methods:design-system")
        self.assertEqual(b["logical_key"], "beta-methods:design-system")
        self.assertEqual(a["skill_sha256"], b["skill_sha256"])
        self.assertNotEqual(a["origin_sha256"], b["origin_sha256"])
        self.assertNotEqual(a["selection_key"], b["selection_key"])
        for entry in (a, b):
            self.assertEqual(entry["tier"], "unknown")
            self.assertFalse(entry["installation_authorized"])
            self.assertEqual(entry["host_exports"], {"claude": None, "codex": None})
        self.assertEqual(existing_index.read_bytes(), index_bytes)
        self.assertFalse((self.b / "skills/INDEX.jsonl").exists())

    def test_same_package_name_requires_exact_selection(self):
        for path in ("plugin.json", ".codex-plugin/plugin.json"):
            (self.b / path).write_bytes((self.a / path).read_bytes())
        a, b = pi.discover([self.a, self.b])["entries"]
        self.assertEqual(a["logical_key"], b["logical_key"])
        self.assertTrue(a["requires_exact_source"] and b["requires_exact_source"])
        self.assertNotEqual(a["selection_key"], b["selection_key"])

    def test_duplicate_root_alias_and_wrong_host_manifest_rejected(self):
        with self.assertRaisesRegex(si.Unverified, "duplicate_package_root_alias"):
            pi.discover([self.a, self.a / "."])
        (self.a / ".codex-plugin/plugin.json").write_text('{"name":"alpha-methods","version":"0.2.0"}')
        with self.assertRaisesRegex(si.Unverified, "host_manifest_identity_mismatch"):
            pi.discover([self.a])

    def test_bad_skill_folder_name_rejected(self):
        (self.a / SKILL).write_bytes(SKILL_BODY.replace(b"name: design-system", b"name: unrelated"))
        with self.assertRaisesRegex(si.Unverified, "skill_name_path_mismatch"):
            pi.discover([self.a])

    def test_duplicate_skill_frontmatter_key_rejected_in_discovery_and_identity(self):
        for duplicate in (b"name: other\n", b"description: Other description.\n"):
            with self.subTest(duplicate=duplicate):
                (self.a / SKILL).write_bytes(SKILL_BODY.replace(b"---\nname:", b"---\n" + duplicate + b"name:", 1))
                with self.assertRaisesRegex(si.Unverified, "duplicate_skill_frontmatter_key"):
                    pi.discover([self.a])
                digest = self.reviewed_fixture()
                with self.assertRaisesRegex(si.Unverified, "duplicate_skill_frontmatter_key"):
                    self.identity(digest)

    def test_reviewed_exact_identity_matches_existing_score_lookup(self):
        ident = self.identity()
        self.assertEqual(ident["schema"], pi.PACKAGE_SCHEMA)
        self.assertEqual(ident["relative_path"], SKILL)
        self.assertEqual(ident["package"], "alpha-methods")
        self.assertEqual(ident["version"], "0.1.0")
        score = {"date": "2026-12-01", "skill_name": "design-system", "artifact_identity": ident,
                 "score": 95, "tier": "green", "safety_gate_triggered": False}
        self.scores.write_text(json.dumps(score) + "\n")
        self.assertEqual(si.lookup(ident, self.scores)["quality"], 95)
        other = self.identity(root=self.b)
        self.assertIsNone(si.lookup(other, self.scores)["quality"])
        narrow = si.artifact_identity(self.a / "skills", "design-system/SKILL.md")
        self.assertIsNone(si.lookup(narrow, self.scores)["quality"])

    def test_same_version_changed_shared_reference_or_helper_invalidates(self):
        old_manifest = self.reviewed_fixture()
        old = self.identity(old_manifest)
        old_raw = self.review.read_bytes()
        self.scores.write_text(json.dumps({"date":"2026-12-01","artifact_identity":old,
                                          "score":95,"tier":"green","safety_gate_triggered":False})+"\n")
        for path in ("references/shared.md", "scripts/helper.py"):
            (self.a / path).write_bytes(b"Different approved bytes.")
            self.review.write_bytes(old_raw)
            with self.assertRaisesRegex(si.Unverified, "reviewed_file_digest_mismatch"):
                self.identity(old_manifest)
            revised = self.identity()
            self.assertEqual(old["version"], revised["version"])
            self.assertEqual(old["skill_sha256"], revised["skill_sha256"])
            self.assertNotEqual(old["artifact_set_sha256"], revised["artifact_set_sha256"])
            self.assertIsNone(si.lookup(revised, self.scores)["quality"])

    def test_manifest_digest_wrong_or_selected_skill_not_member(self):
        digest = self.reviewed_fixture()
        with self.assertRaisesRegex(si.Unverified, "review_manifest_digest_mismatch"):
            self.identity("0" * 64)
        with self.assertRaisesRegex(si.Unverified, "missing_package_manifest_or_selected_skill"):
            pi.reviewed_identity(self.a, self.review, digest, "skills/other-skill/SKILL.md")
        with self.assertRaisesRegex(si.Unverified, "invalid_package_path"):
            pi.reviewed_identity(self.a, self.review, digest, "../two/" + SKILL)

    def test_extra_file_or_empty_directory_rejected_before_hashing(self):
        digest = self.reviewed_fixture()
        extra = self.a / "references/extra.md"
        extra.write_bytes(b"Not reviewed.")
        with patch.object(si, "_hash_file", side_effect=AssertionError("must not hash any package file")):
            with self.assertRaisesRegex(si.Unverified, "unreviewed_package_file"):
                self.identity(digest)
        extra.unlink()
        (self.a / "references/extra-directory").mkdir()
        with self.assertRaisesRegex(si.Unverified, "unreviewed_package_directory"):
            self.identity(digest)

    def test_late_extra_detected_after_digest_pass(self):
        digest = self.reviewed_fixture()
        original = si._hash_file
        extra = self.a / "references/late.md"
        def add_extra(path, budget):
            result = original(path, budget)
            extra.write_bytes(b"Unreviewed late file.")
            return result
        with patch.object(si, "_hash_file", side_effect=add_extra):
            with self.assertRaisesRegex(si.Unverified, "unreviewed_package_file"):
                self.identity(digest)

    def test_forbidden_paths_rejected_even_if_manifest_lists_them(self):
        digest = self.reviewed_fixture()
        doc = json.loads(self.review.read_bytes())
        for path in ("references/holdout.json", "references/private.md", "scripts/credentials.json",
                     "references/.env", "references/key.pem", "evaluations/oracle.json",
                     "../outside/SKILL.md", "unreviewed-data/notes.md",
                     "methods/evaluations/cases.json", "sources/eval-corpus.csv", "sources/evaluation.json",
                     "sources/access-token.json"):
            with self.subTest(path=path):
                bad = dict(doc, files={**doc["files"], path: "0" * 64})
                raw = json.dumps(bad).encode()
                self.review.write_bytes(raw)
                with patch.object(si, "_hash_file", side_effect=AssertionError("must not hash any package file")):
                    with self.assertRaises(si.Unverified):
                        self.identity(hashlib.sha256(raw).hexdigest())

    def test_missing_file_and_wrong_package_manifest_rejected(self):
        digest = self.reviewed_fixture()
        (self.a / "scripts/helper.py").unlink()
        with self.assertRaisesRegex(si.Unverified, "reviewed_file_missing"):
            self.identity(digest)
        (self.a / "scripts/helper.py").write_bytes(b"print('fixture only')")
        doc = json.loads(self.review.read_bytes())
        doc["package"] = "different-methods"
        raw = json.dumps(doc).encode()
        self.review.write_bytes(raw)
        with self.assertRaisesRegex(si.Unverified, "reviewed_package_identity_mismatch"):
            self.identity(hashlib.sha256(raw).hexdigest())

    def test_symlinked_artifact_rejected_before_read(self):
        digest = self.reviewed_fixture()
        target = self.a / "references/shared.md"
        target.unlink()
        try:
            target.symlink_to(self.b / "references/shared.md")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unsupported")
        with patch.object(si, "_hash_file", side_effect=AssertionError("must not hash symlink")):
            with self.assertRaisesRegex(si.Unverified, "nonregular_package_file"):
                self.identity(digest)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_special_file_refused(self):
        digest = self.reviewed_fixture()
        target = self.a / "references/shared.md"
        target.unlink()
        os.mkfifo(target)
        with self.assertRaisesRegex(si.Unverified, "nonregular_package_file"):
            self.identity(digest)

    def test_manifest_must_be_external_and_strict_json(self):
        digest = self.reviewed_fixture()
        inside = self.a / "review.json"
        inside.write_bytes(self.review.read_bytes())
        with self.assertRaisesRegex(si.Unverified, "review_manifest_inside_package"):
            pi.reviewed_identity(self.a, inside, digest, SKILL)
        raw = self.review.read_bytes().replace(b'"version":', b'"version":"0.1.0","version":')
        self.review.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.identity(hashlib.sha256(raw).hexdigest())

    def test_reviewed_json_metadata_and_template_strict_parsing(self):
        for path, invalid in (("BUILD_MANIFEST.json", '{"version":"0.1.0","version":"0.1.0"}'),
                              ("templates/receipt.json", '{"nested":{"answer":true,"answer":false}}'),
                              ("templates/receipt.json", '{"score":NaN}')):
            with self.subTest(path=path):
                target = self.a / path
                original = target.read_bytes()
                target.write_text(invalid)
                with self.assertRaises(ValueError):
                    self.identity()
                target.write_bytes(original)

    def test_budget_controls(self):
        digest = self.reviewed_fixture()
        with patch.object(pi, "MAX_ROOTS", 1):
            with self.assertRaisesRegex(si.Unverified, "package_root_budget_exceeded"):
                pi.discover([self.a, self.b])
        with patch.object(pi, "MAX_BYTES", 1):
            with self.assertRaisesRegex(si.Unverified, "artifact_budget_exceeded"):
                self.identity(digest)

    @unittest.skipUnless(os.name == "posix", "shell installer requires POSIX")
    def test_isolated_package_helper_install_and_cli_discovery(self):
        source = HELPER.resolve().parents[1]
        home, target = self.root / "home", self.root / "consumer"
        home.mkdir()
        target.mkdir()
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home),
                       "TMPDIR": str(self.root), "PYTHONDONTWRITEBYTECODE": "1"}
        run = subprocess.run(
            ["bash", str(source / "scripts" / "install.sh"), "--claude", "--codex",
             "--project", f"--target-project={target}", "--skill", "skill-find,skill-evaluate"],
            cwd=source, env=environment, text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for root in (target, target / ".claude", target / ".codex"):
            shipped = root / "scripts" / HELPER.name
            self.assertEqual(shipped.read_bytes(), HELPER.read_bytes())
            self.assertTrue((root / "references" / "package-identity.md").is_file())
            self.assertFalse((root / "scripts" / "test_package_identity.py").exists())
            result = subprocess.run(
                [sys.executable, "-B", str(shipped), "discover",
                 "--package-root", str(self.a), "--package-root", str(self.b)],
                env=environment, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(json.loads(result.stdout)["entries"]), 2)

    def test_cli_identity_and_lookup_and_failure(self):
        digest = self.reviewed_fixture()
        args = ["--package-root", str(self.a), "--review-manifest", str(self.review),
                "--expected-manifest-sha256", digest, "--skill-path", SKILL]
        command = [sys.executable, "-B", str(HELPER)]
        good = subprocess.run(command + ["identity", *args], text=True, capture_output=True)
        self.assertEqual(good.returncode, 0, good.stderr)
        ident = json.loads(good.stdout)["artifact_identity"]
        self.assertNotIn(str(self.a), good.stdout)
        self.scores.write_text(json.dumps({"date":"2026-12-01","artifact_identity":ident,
                                          "score":95,"tier":"green","safety_gate_triggered":False})+"\n")
        result = subprocess.run(command+["lookup",*args,"--scores",str(self.scores)],text=True,capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["quality"], 95)
        (self.a / "references/shared.md").write_bytes(b"changed")
        result = subprocess.run(command+["lookup",*args,"--scores",str(self.scores)],text=True,capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(json.loads(result.stdout)["quality"])


if __name__ == "__main__":
    unittest.main()
