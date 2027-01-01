#!/usr/bin/env python3
"""Offline source identity and score-attachment regression tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_index
import score_identity as si


HELPER = Path(__file__).with_name("score_identity.py")
FIXTURE = "---\nname: design-system\ndescription: Design shared components.\n---\n# Original\n"


class ScoreIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = self.root / "one" / "skills"
        self.b = self.root / "two" / "skills"
        self.rel = "design-system/SKILL.md"
        for root in (self.a, self.b):
            path = root / self.rel
            path.parent.mkdir(parents=True)
            path.write_text(FIXTURE, encoding="utf-8")
        self.store = self.root / "scores.jsonl"

    def identity(self, root: Path | None = None) -> dict[str, str]:
        return si.artifact_identity(root or self.a, self.rel)

    def record(self, identity=None, **values):
        return {
            "date": "2026-12-01",
            "skill_name": "design-system",
            "skill_path": "skills/design-system/SKILL.md",
            "artifact_identity": identity if identity is not None else self.identity(),
            "score": 95,
            "tier": "green",
            "safety_gate_triggered": False,
            **values,
        }

    def write(self, *rows) -> None:
        self.store.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def assert_unverified(self, result, why=None) -> None:
        self.assertEqual(result["status"], "unverified", result)
        self.assertIsNone(result["quality"], result)
        self.assertFalse(result["direct_use_eligible"], result)
        if why:
            self.assertEqual(result["reason"], why)

    def test_exact_receipt_matches(self) -> None:
        original = self.identity()
        self.write(self.record(original))
        result = si.lookup(original, self.store)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["quality"], 95)
        self.assertTrue(result["direct_use_eligible"])

    def test_old_new_same_path_and_third_package_do_not_merge(self) -> None:
        original = self.identity()
        same_bytes_other_root = self.identity(self.b)
        self.assertEqual(original["skill_sha256"], same_bytes_other_root["skill_sha256"])
        self.assertNotEqual(original["origin_sha256"], same_bytes_other_root["origin_sha256"])
        self.write(self.record(original))
        # Same local root, name and path, changed content.
        (self.a / self.rel).write_text(FIXTURE + "\nRevision.\n", encoding="utf-8")
        revised = self.identity()
        self.assertNotEqual(original["skill_sha256"], revised["skill_sha256"])
        self.assert_unverified(si.lookup(revised, self.store), "no_exact_artifact_receipt")
        self.assert_unverified(si.lookup(same_bytes_other_root, self.store), "no_exact_artifact_receipt")
        # A newer unrelated receipt must not invalidate or replace an old exact one.
        self.write(self.record(original), self.record(revised, date="2026-12-02", score=70, tier="yellow"))
        self.assertEqual(si.lookup(original, self.store)["quality"], 95)
        self.assertEqual(si.lookup(revised, self.store)["quality"], 70)

    def test_bundle_reference_script_asset_and_directory_changes_invalidate(self) -> None:
        original = self.identity()
        self.write(self.record(original))
        for dirname, filename in (("references", "contract.md"), ("scripts", "helper.py"), ("assets", "figure.txt")):
            child = (self.a / self.rel).parent / dirname
            child.mkdir()
            empty_directory = self.identity()
            self.assertNotEqual(empty_directory, original)
            asset = child / filename
            asset.write_text("first", encoding="utf-8")
            first = self.identity()
            self.assertEqual(first["skill_sha256"], original["skill_sha256"])
            self.assertNotEqual(first["artifact_set_sha256"], empty_directory["artifact_set_sha256"])
            asset.write_text("second", encoding="utf-8")
            second = self.identity()
            self.assertNotEqual(first, second)
            self.assert_unverified(si.lookup(second, self.store))

    def test_legacy_name_and_path_only_receipts_not_reusable(self) -> None:
        legacy = self.record()
        del legacy["artifact_identity"]
        null = self.record()
        null["artifact_identity"] = None
        self.write(legacy, null)
        self.assert_unverified(si.lookup(self.identity(), self.store), "no_exact_artifact_receipt")

    def test_missing_store(self) -> None:
        self.assert_unverified(si.lookup(self.identity(), self.store), "score_store_missing")

    def test_latest_date_selected_only_when_exact(self) -> None:
        exact = self.identity()
        self.write(
            self.record(exact, score=40, tier="orange"),
            self.record(exact, date="2026-12-03", score=70, tier="yellow"),
            self.record(self.identity(self.b), date="2026-12-05"),
        )
        self.assertEqual(si.lookup(exact, self.store)["quality"], 70)

    def test_conflicting_latest_receipts_fail_closed(self) -> None:
        ident = self.identity()
        self.write(self.record(ident), self.record(ident, score=75, tier="yellow"))
        self.assert_unverified(si.lookup(ident, self.store), "conflicting_latest_receipts")
        self.write(self.record(ident), self.record(ident))
        self.assertEqual(si.lookup(ident, self.store)["quality"], 95)

    def test_exact_safety_gate_prevents_use(self) -> None:
        ident = self.identity()
        self.write(self.record(ident, tier="red", safety_gate_triggered=True))
        result = si.lookup(ident, self.store)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["quality"], 95)
        self.assertTrue(result["safety_gate_triggered"])
        self.assertFalse(result["direct_use_eligible"])

    def test_invalid_exact_receipts_are_not_downgraded_to_older_score(self) -> None:
        ident = self.identity()
        for bad in (
            {"score": True}, {"score": 101}, {"date": "not-a-date"},
            {"safety_gate_triggered": None}, {"tier": "green", "score": 50},
        ):
            with self.subTest(bad=bad):
                latest = self.record(ident, date="2026-12-03")
                latest.update(bad)
                self.write(self.record(ident), latest)
                self.assert_unverified(si.lookup(ident, self.store))

    def test_malformed_and_oversized_score_store(self) -> None:
        self.store.write_text("{bad json", encoding="utf-8")
        self.assert_unverified(si.lookup(self.identity(), self.store), "invalid_score_store")
        self.write(self.record())
        with patch.object(si, "MAX_SCORE_BYTES", 1):
            self.assert_unverified(si.lookup(self.identity(), self.store), "score_store_budget_exceeded")

    def test_duplicate_keys_and_non_json_constants_rejected(self) -> None:
        ident = self.identity()
        record = json.dumps(self.record(ident))
        for bad in (
            record.replace('"safety_gate_triggered": false', '"safety_gate_triggered": true, "safety_gate_triggered": false'),
            record.replace('"schema":', '"schema": "spoofed", "schema":'),
            record.replace('"score": 95', '"score": NaN'),
            record.replace('"score": 95', '"score": Infinity'),
            record.replace('"score": 95', '"score": -Infinity'),
        ):
            with self.subTest(bad=bad):
                self.assertNotEqual(bad, record)
                self.assertIsInstance(json.loads(bad), dict)  # permissive parser accepts it
                self.store.write_text(bad + "\n", encoding="utf-8")
                self.assert_unverified(si.lookup(ident, self.store), "invalid_score_store")

    def test_path_escape_and_noncanonical_paths_rejected(self) -> None:
        for path in (
            "../two/skills/design-system/SKILL.md",
            "design-system/../design-system/SKILL.md",
            "design-system//SKILL.md",
            "./design-system/SKILL.md",
            str(self.b / self.rel),
            "C:/design-system/SKILL.md",
            "design-system\\SKILL.md",
            "design-system/other.md",
        ):
            with self.subTest(path=path):
                with self.assertRaises(si.Unverified):
                    si.artifact_identity(self.a, path)

    def test_symlinked_skill_or_asset_never_hashed(self) -> None:
        alias = self.a / "alias"
        try:
            alias.symlink_to(self.b / "design-system", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unsupported")
        with self.assertRaises(si.Unverified):
            si.artifact_identity(self.a, "alias/SKILL.md")
        (self.a / "design-system" / "alias.txt").symlink_to(self.b / self.rel)
        with self.assertRaises(si.Unverified):
            self.identity()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_nonregular_artifact_and_store_never_read(self) -> None:
        ident = self.identity()
        os.mkfifo(self.store)
        self.assert_unverified(si.lookup(ident, self.store), "nonregular_score_store")
        os.mkfifo(self.a / "design-system" / "pipe")
        with self.assertRaises(si.Unverified):
            self.identity()

    def test_artifact_budget(self) -> None:
        with patch.object(si, "MAX_BYTES", 1):
            with self.assertRaises(si.Unverified):
                self.identity()
        (self.a / "design-system" / "extra.md").write_text("extra", encoding="utf-8")
        with patch.object(si, "MAX_FILES", 1):
            with self.assertRaises(si.Unverified):
                self.identity()

    def test_cli_round_trip_no_contents_or_absolute_source_path(self) -> None:
        args = ["--source-root", str(self.a), "--skill-path", self.rel]
        first = subprocess.check_output([sys.executable, "-B", str(HELPER), "identity", *args], text=True)
        self.assertNotIn(str(self.a), first)
        self.assertNotIn("Original", first)
        receipt = json.loads(first)
        self.assertEqual(receipt["status"], "identified")
        self.write(self.record(receipt["artifact_identity"]))
        out = subprocess.check_output(
            [sys.executable, "-B", str(HELPER), "lookup", *args, "--scores", str(self.store)], text=True,
        )
        self.assertEqual(json.loads(out)["quality"], 95)
        (self.a / self.rel).write_text(FIXTURE + "changed", encoding="utf-8")
        stale = subprocess.run(
            [sys.executable, "-B", str(HELPER), "lookup", *args, "--scores", str(self.store)],
            text=True, capture_output=True,
        )
        self.assertNotEqual(stale.returncode, 0)
        self.assert_unverified(json.loads(stale.stdout))
        missing = subprocess.run(
            [sys.executable, "-B", str(HELPER), "identity",
             "--source-root", str(self.a), "--skill-path", "missing/SKILL.md"],
            text=True, capture_output=True,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assert_unverified(json.loads(missing.stdout))

    def test_explicit_trusted_helper_with_decoy_consumer_cwd(self) -> None:
        # The reference's explicit trusted-root invocation must not select a
        # same-named executable from the target project.
        consumer = self.root / "consumer"
        decoy = consumer / "scripts" / HELPER.name
        decoy.parent.mkdir(parents=True)
        (consumer / "skills").mkdir()
        decoy.write_text("raise RuntimeError('untrusted decoy')\n", encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-B", str(HELPER.resolve()), "identity",
             "--source-root", str(self.a), "--skill-path", self.rel],
            cwd=consumer, text=True, capture_output=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["artifact_identity"], self.identity())

    @unittest.skipUnless(os.name == "posix", "shell installer requires POSIX")
    def test_isolated_project_install_ships_helper_and_shared_reference(self) -> None:
        source = HELPER.resolve().parents[1]
        home, target = self.root / "home", self.root / "consumer"
        home.mkdir()
        target.mkdir()
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(home), "TMPDIR": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        run = subprocess.run(
            ["bash", str(source / "scripts" / "install.sh"), "--claude", "--codex",
             "--project", f"--target-project={target}", "--skill", "skill-find,skill-evaluate"],
            cwd=source, env=environment, text=True, capture_output=True, check=False,
            timeout=60,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for root in (target, target / ".claude", target / ".codex"):
            shipped = root / "scripts" / HELPER.name
            self.assertEqual(shipped.read_bytes(), HELPER.read_bytes())
            self.assertTrue((root / "references" / "score-identity.md").is_file())
            self.assertFalse((root / "scripts" / "test_score_identity.py").exists())
            result = subprocess.check_output(
                [sys.executable, "-B", str(shipped), "identity",
                 "--source-root", str(root / "skills"), "--skill-path", "skill-find/SKILL.md"],
                env=environment, text=True, timeout=10,
            )
            self.assertEqual(json.loads(result)["status"], "identified")

    def test_multiroot_discovery_preserves_index_shape_and_unknown_tier(self) -> None:
        # Use the real parser separately per source, without writing or creating
        # a second canonical catalog. Keep origins distinct.
        indexes = [build_index.build_index(root) for root in (self.a, self.b)]
        self.assertEqual([entries[0]["name"] for entries in indexes], ["design-system"] * 2)
        self.assertEqual([entries[0]["path"] for entries in indexes], ["skills/design-system/SKILL.md"] * 2)
        self.assertEqual([entries[0]["metainfo"]["tier"] for entries in indexes], ["unknown"] * 2)
        self.assertNotEqual(self.identity(), self.identity(self.b))
        self.assertFalse((self.a / "INDEX.jsonl").exists())
        self.assertFalse((self.b / "INDEX.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
