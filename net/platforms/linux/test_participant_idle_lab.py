# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Rootless failure reporting checks for the idle participant fixture."""

import contextlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import participant_idle_lab as lab


class FailureReceiptTests(unittest.TestCase):
    def test_setup_failure_writes_a_failed_receipt_and_propagates(self):
        output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "idle.json"
        args = ["lab", "--binary", sys.executable, "--sha256", "a" * 64,
                "--seconds", "10", "--output", str(output)]
        with (
            patch.object(sys, "argv", args),
            patch.dict(os.environ),
            patch.object(lab.graph, "require_isolation"),
            patch.object(lab.graph, "digest", return_value="a" * 64),
            patch.object(lab.shutil, "which", return_value=sys.executable),
            patch.object(lab, "network", side_effect=OSError("/secret/path")),
            self.assertRaises(OSError),
        ):
            lab.main()
        receipt = json.loads(output.read_text())
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["failure"]["reason"], "fixture error")
        self.assertNotIn("secret", output.read_text())

    def test_graph_failure_keeps_last_sample_and_time_before_cleanup(self):
        result = {"passed": False, "active_ms": 1000, "suspended_ms": 0}
        with (
            patch.object(lab.time, "monotonic", return_value=12.25),
            patch.object(lab.time, "clock_gettime", return_value=112.25),
            self.assertRaisesRegex(RuntimeError, "worker failed to exit cleanly"),
            lab.capture_failure(result),
            contextlib.ExitStack() as stack,
        ):
            stack.callback(Mock(side_effect=RuntimeError("worker failed to exit cleanly")))
            stack.enter_context(lab.capture_failure(result, 10, 30))
            raise RuntimeError("unexpected TCP graph")
        failure = result["failure"]
        self.assertEqual(failure["reason"], "unexpected TCP graph")
        self.assertEqual(failure["active_ms"], 2250)
        self.assertEqual(failure["elapsed_ms"], 82250)
        self.assertEqual(failure["suspended_ms"], 80000)
        self.assertIsNotNone(datetime.fromisoformat(failure["at_utc"]).tzinfo)
        self.assertEqual(result["active_ms"], 1000)
        self.assertEqual(result["suspended_ms"], 0)
        self.assertFalse(result["passed"])

    def test_unknown_errors_never_export_details(self):
        for error in (RuntimeError("sampling gap in /secret"), OSError("secret"),
                      ValueError("secret"), RuntimeError(["secret"])):
            result = {"passed": False}
            with self.subTest(error=type(error)), self.assertRaises(type(error)), lab.capture_failure(result):
                raise error
            self.assertNotIn("secret", json.dumps(result))
            self.assertEqual(result["failure"]["reason"], "fixture error")
            self.assertNotIn("active_ms", result["failure"])

    def test_heartbeat_limit_and_neighbor_loss_are_distinct(self):
        for count, gap, reason in ((2, 3.5, None), (2, 3.501, "late heartbeat"),
                                   (1, 2, "lost neighbor")):
            worker = lab.Worker.__new__(lab.Worker)
            worker.proc = Mock()
            worker.last, worker.buffer = 0, b""
            worker.data = {"reports": 0, "max_report_gap_ms": 0}
            result = {"passed": False}
            payload = json.dumps({"state": "connected", "neighbors": count}).encode() + b"\n"
            with (
                self.subTest(count=count, gap=gap),
                patch.object(lab.os, "read", return_value=payload),
                patch.object(lab.time, "monotonic", return_value=gap),
            ):
                if reason is None:
                    with lab.capture_failure(result):
                        worker.read_reports()
                    self.assertEqual(worker.data["reports"], 1)
                    self.assertNotIn("failure", result)
                else:
                    with self.assertRaises(RuntimeError), lab.capture_failure(result):
                        worker.read_reports()
                    self.assertEqual(result["failure"]["reason"], reason)
                    self.assertEqual(worker.data["reports"], 0)


if __name__ == "__main__":
    unittest.main()
