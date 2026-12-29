"""Offline verification of the shared executor benchmark. Does not start either worker."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from benchmarks.solver_compare import CASES, signature, summarize, verify, verify_text


class ComparisonTests(unittest.TestCase):
    def test_completed_job_with_changed_artifact_or_fabricated_score_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            path = workspace / "outputs" / "stats.json"
            path.parent.mkdir()
            stats = {"data_rows": 4, "invalid_rows": 2, "score_sum": 30, "score_mean": 7.5}
            path.write_text(json.dumps(stats), "utf-8")
            record = {
                "relative_path": "outputs/stats.json",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            final = {"state": "completed", "artifacts": [record]}
            self.assertEqual(verify(workspace, CASES[0], final), "passed")
            path.write_text(json.dumps({**stats, "score_mean": 5}), "utf-8")
            self.assertEqual(verify(workspace, CASES[0], final), "digest_mismatch")
            record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(verify(workspace, CASES[0], final), "wrong_content")

    def test_retracted_notice_or_combined_items_cannot_pass(self):
        valid = "# 交付\n- 项目 云帆计划\n- 负责人 周宁\n- 截止时间 2027-01-18 16:30\n- 交付物 接口回归清单"
        self.assertTrue(verify_text("notice", valid))
        self.assertFalse(verify_text("notice", valid + "\n赵言"))
        self.assertFalse(
            verify_text("notice", valid.replace("周宁", "").replace("云帆计划", "云帆计划 周宁"))
        )

    def test_orders_require_filter_numeric_sort_and_tie_breaker(self):
        valid = "id,amount\nZ09,100.25\nA01,17.00\nC03,17\n"
        self.assertTrue(verify_text("orders", valid))
        self.assertFalse(verify_text("orders", valid + "X02,10\n"))
        self.assertFalse(verify_text("orders", "id,amount\nZ09,100.25\nC03,17\nA01,17\n"))
        self.assertFalse(verify_text("orders", "id,amount\nA01,17\nC03,17\nZ09,100.25\n"))

    def test_report_refuses_changed_fixture_and_propagates_missing_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("dsh", "solver"):
                directory = root / name
                directory.mkdir()
                fixture = {
                    "engine": name,
                    "fixture_sha256": signature(),
                    "cases": [
                        {
                            "name": c.name,
                            "seconds": 2.1,
                            "validation": "passed",
                            "requests": 2,
                            "total_tokens": 150 if c.name == "scores" else None,
                        }
                        for c in CASES
                    ],
                }
                (directory / "report.json").write_text(json.dumps(fixture), "utf-8")
            result = summarize(root)["dsh"]
            self.assertIsNone(result["tokens"])
            self.assertIsNone(result["cache_read"])
            self.assertEqual(result["requests"], 2 * len(CASES))
            (directory / "report.json").write_text(
                json.dumps({**fixture, "fixture_sha256": "changed"}), "utf-8"
            )
            with self.assertRaises(ValueError):
                summarize(root)
