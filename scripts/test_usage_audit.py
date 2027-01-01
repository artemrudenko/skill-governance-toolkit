#!/usr/bin/env python3
"""Synthetic-only tests for the opt-in local usage audit."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import usage_audit as ua


def call(name="Skill", args=None, stamp="2026-01-01T10:00:00Z", role="assistant", record_type="assistant"):
    return {"type": record_type, "timestamp": stamp,
            "message": {"role": role, "content": [{"type": "tool_use", "name": name,
                                                   "input": args if args is not None else {"skill": "demo:skill"}}]}}


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "projects"
        self.root.mkdir()

    def fixture(self, relative, records):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
        return target

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(Path(ua.__file__)), *map(str, args)],
                              cwd=self.temp.name, capture_output=True, text=True, check=False)

    def test_scoped_counts_ignore_user_records_and_subagents_session_count(self):
        self.fixture("a/session.jsonl", [call(), call("Agent", {"subagent_type": "reviewer"}),
                     call("mcp__fixture__read", {}), call("Skill", {"skill": "fabricated"},
                     role="user", record_type="user")])
        self.fixture("a/session/subagents/agent.jsonl", [call("Task", {}, "2026-01-02T00:00:00Z")])
        self.fixture("b/session.jsonl", [call()])
        result = ua.scan(self.root, project="a")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(set(result["projects"]), {"a"})
        entry = result["projects"]["a"]
        self.assertEqual(entry["sessions"], 1)
        self.assertEqual(entry["skill"], {"demo:skill": 1})
        self.assertEqual(entry["agent"], {"reviewer": 1, "general-purpose": 1})
        self.assertEqual(entry["mcp"], {"fixture": 1})
        self.assertEqual((entry["first"], entry["last"]), ("2026-01-01", "2026-01-02"))
        self.assertNotIn("fabricated", json.dumps(result))
        self.assertEqual(ua.scan(self.root)["status"], "complete")

    def test_malformed_records_are_partial_and_valid_records_survive(self):
        missing = call()
        del missing["message"]["content"][0]["input"]
        invalid = call()
        invalid["message"]["content"].insert(0, 7)
        mixed_role = call(role="user")
        target = self.fixture("a/session.jsonl", [missing, invalid, call(stamp=None), mixed_role,
                              ["tool_use"], call()])
        with target.open("a", encoding="utf-8") as handle:
            handle.write('{"invalid":\n')
            handle.write('{"type":"assistant","type":"user"}\n')
            handle.write('{"number":NaN}\n')
        report = ua.scan(self.root)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["projects"]["a"]["skill"], {"demo:skill": 3})
        self.assertEqual(report["issues"], {"invalid_tool_call": 1, "invalid_content_block": 1,
                                             "invalid_timestamp": 1, "invalid_assistant_record": 1,
                                             "invalid_record": 1, "invalid_json": 3})

    def test_links_and_hardlinks_are_not_read(self):
        original = self.fixture("a/session.jsonl", [call()])
        outside = Path(self.temp.name) / "outside.jsonl"
        outside.write_text(json.dumps(call(args={"skill": "private-data"})) + "\n")
        try:
            (original.parent / "escape.jsonl").symlink_to(outside)
            (self.root / "escape").symlink_to(outside.parent, target_is_directory=True)
            os.link(outside, original.parent / "hardlink.jsonl")
        except OSError as exc:
            self.skipTest("links unavailable: " + str(exc))
        report = ua.scan(self.root)
        self.assertEqual(report["status"], "partial")
        self.assertNotIn("private-data", json.dumps(report))
        self.assertEqual(report["projects"]["a"]["skill"], {"demo:skill": 1})
        self.assertEqual(report["projects"]["a"]["sessions"], 1)
        self.assertEqual(report["issues"]["skipped_link"], 2)
        self.assertEqual(report["issues"]["nonregular_or_linked_file"], 1)

    def test_resource_limits_partial_and_bounded(self):
        self.fixture("a/a.jsonl", [call()])
        self.fixture("a/b.jsonl", [call()])
        self.fixture("a/nested/deeper/c.jsonl", [call()])
        for name, options, issue in (
            ("files", {"max_files": 1}, "file_budget"),
            ("bytes", {"max_bytes": 1}, "byte_budget"),
            ("line", {"max_line_bytes": 10}, "line_budget"),
            ("entries", {"max_entries": 1}, "entry_budget"),
            ("depth", {"max_depth": 1}, "depth_budget"),
        ):
            with self.subTest(name=name):
                report = ua.scan(self.root, **options)
                self.assertEqual(report["status"], "partial")
                self.assertIn(issue, report["issues"])
                for key in ("files", "bytes", "entries"):
                    self.assertLessEqual(report["observed"][key], report["limits"][key])
        with self.assertRaises(ValueError):
            ua.scan(self.root, max_bytes=ua.MAX_BYTES + 1)

    def test_no_default_scope_or_implicit_output_and_no_overwrite(self):
        self.fixture("a/session.jsonl", [call()])
        self.assertEqual(self.cli().returncode, 2)
        result = self.cli("--root", self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "complete")
        self.assertEqual({p.name for p in Path(self.temp.name).iterdir()}, {"projects"})
        target = Path(self.temp.name) / "usage.json"
        self.assertEqual(self.cli("--root", self.root, "--out", target).returncode, 0)
        old = target.read_bytes()
        self.assertEqual(self.cli("--root", self.root, "--out", target).returncode, 2)
        self.assertEqual(target.read_bytes(), old)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(target.stat().st_mode) & 0o077, 0)
        link = Path(self.temp.name) / "dangling.json"
        absent = Path(self.temp.name) / "absent.json"
        try:
            link.symlink_to(absent)
        except OSError:
            return
        self.assertEqual(self.cli("--root", self.root, "--out", link).returncode, 2)
        self.assertFalse(absent.exists())
        self.assertTrue(link.is_symlink())

    def test_cli_partial_is_nonzero_and_traversal_rejected(self):
        self.fixture("a/session.jsonl", [call(stamp=None)])
        result = self.cli("--root", self.root)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "partial")
        for project in ("../outside", "..", "a/b", r"a\b"):
            self.assertEqual(self.cli("--root", self.root, "--project", project).returncode, 2)


if __name__ == "__main__":
    unittest.main()
