# SPDX-License-Identifier: Apache-2.0 OR MIT
import copy
import json
from pathlib import Path
import tempfile
import unittest

import day_evidence as evidence
import day_run


class InterruptedTests(unittest.TestCase):
    def test_reboot_with_empty_or_partial_checkpoint_preserves_nonzero_status(self):
        digest = "a" * 64
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            lifecycle = dict(schema=day_run.SCHEMA, status="running", planned_seconds=9000,
                             run_id="anonymous", boot_fingerprint="prior", binary_sha256=digest)
            (path / "lifecycle.json").write_text(json.dumps(lifecycle))
            for body in ("", '{"last_sample_at_utc":', '{"planned_seconds": 9000}'):
                (path / "mixed.status.json").write_text(body)
                result, code = evidence.report(path, digest)
                self.assertEqual((code, result["status"]), (1, "interrupted"))
                self.assertEqual(result["interruption"], "boot_changed")
                self.assertEqual(result["checkpoint"], "unreadable")
                for field in ("verified_workload", "last_workload_sample", "journal_sha256"):
                    self.assertNotIn(field, result)
            with self.assertRaises(ValueError):
                evidence.report(path, "b" * 64)

    def test_failed_or_interrupted_receipts_cannot_export_arbitrary_reasons(self):
        digest = "b" * 64
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            for status in ("interrupted", "failed"):
                lifecycle = dict(schema=day_run.SCHEMA, status=status, planned_seconds=9000,
                                 binary_sha256=digest, reason="PRIVATE", exit_code=143)
                (path / "lifecycle.json").write_text(json.dumps(lifecycle))
                (path / "mixed.status.json").write_text("PRIVATE")
                result, code = evidence.report(path, digest)
                self.assertEqual((code, result["status"]), (143, status))
                self.assertNotIn("PRIVATE", json.dumps(result))
                self.assertNotIn("interruption", result)


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"udp_verified_monotonic_ns": 2000000, "udp_ms_including_retries": 1.5, "udp_timeouts": 1,
             "udp_ipv4_verified_monotonic_ns": 2500000, "udp_ipv4_ms_including_retries": 0.4,
             "udp_ipv4_timeouts": 0, "set_verified_monotonic_ns": 3000000, "bytes": 7},
            {"udp_verified_monotonic_ns": 4000000, "udp_ms_including_retries": 0.3, "udp_timeouts": 0,
             "udp_ipv4_verified_monotonic_ns": 6000000, "udp_ipv4_ms_including_retries": 1.9,
             "udp_ipv4_timeouts": 2, "set_verified_monotonic_ns": 7000000, "bytes": 4},
        ]
        self.errors = [{"family": family, "sequence": seq, "attempt": attempt}
                       for family, seq, attempt in (("ipv6", 1, 1), ("ipv4", 2, 1), ("ipv4", 2, 2))]
        self.receipt = {"sets": 2, "https_bytes": 11, "udp_ipv4_timeouts": 2, "udp_ipv6_timeouts": 1}

    def report(self):
        return evidence.udp_report(self.rows, self.errors, [(1000000, 1700000)], self.receipt)

    def test_overlap_per_family_and_legacy_missing_timestamp(self):
        data = self.report()
        self.assertEqual(data["ipv6"]["retried_sets_overlapping_loss"], 1)
        self.assertEqual(data["ipv4"]["retried_sets_overlapping_loss"], 0)
        self.assertEqual(data["ipv4"]["max_attempt_failures"], 2)
        self.assertEqual(data["ipv4"]["p99_ms"], 1.9)
        for row in self.rows:
            del row["udp_ipv4_verified_monotonic_ns"]
        self.assertIsNone(self.report()["ipv4"]["retried_sets_overlapping_loss"])

    def test_incomplete_or_disagreeing_journals(self):
        for field, value in (("bytes", 12), ("udp_timeouts", True), ("udp_ms_including_retries", -1),
                             ("udp_verified_monotonic_ns", 4000000)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                original = copy.deepcopy(self.rows)
                self.rows[0][field] = value
                try:
                    self.report()
                finally:
                    self.rows = original
        self.errors[-1]["attempt"] = 1
        with self.assertRaises(ValueError):
            self.report()
        self.errors.pop()
        with self.assertRaises(ValueError):
            self.report()

    def test_incomplete_loss_window(self):
        with self.assertRaises(ValueError):
            evidence.loss_windows([{"monotonic_ns": 100, "event": "outer_loss_started"}], 1)

    def samples(self):
        fixed = dict(peak_worker_fds=15, peak_worker_threads=17, peak_worker_sockets=8,
                     observed_epoch_steps=0, sampled_knp_overhead_bytes=4,
                     sampled_knp_path_maintenance_bytes=2, peak_scheduler_bytes=40)
        receipt = dict(fixed, peak_worker_rss_kib=35, worker_samples=23, worker_cpu_ms=4, worker_restarts=1)
        samples = [dict(fixed, monotonic_ns=i + 1, planned_seconds=300, worker_samples=i * 5 + 1,
                        worker_restarts=int(i >= 2), worker_cpu_ms=i, peak_rss_kib=35,
                        scheduler_queue_bytes={"own": 10, "control": 20, "transit": 10},
                        worker={"rss_kib": value, "fds": 15, "sockets": 8, "threads": 17})
                   for i, value in enumerate([20, 24, 35, 18, 14])]
        return samples, receipt

    def test_worker_samples_are_current_and_windows_do_not_overlap(self):
        samples, receipt = self.samples()
        summary = evidence.resources(samples, 300, receipt)
        self.assertEqual(summary["samples_per_window"], 2)
        self.assertEqual(summary["first_median"]["rss_kib"], 22)
        self.assertEqual(summary["last_median"]["rss_kib"], 16)
        after = summary["after_last_verified_restart"]
        self.assertEqual(after["samples"], 3)
        self.assertEqual(after["first_median"]["rss_kib"], 35)
        del samples[2]["worker"]
        with self.assertRaises(ValueError):
            evidence.resources(samples, 300, receipt)
        for sample in samples:
            sample.pop("worker", None)
        self.assertIsNone(evidence.resources(samples, 300, receipt))

    def test_elapsed_gap_even_with_complete_sequence(self):
        samples, receipt = self.samples()
        samples[-1]["monotonic_ns"] = samples[-2]["monotonic_ns"] + 60_000_000_000
        self.assertEqual(evidence.resources(samples, 300, receipt)["longest_sample_gap_ms"], 60_000)
        samples[-1]["monotonic_ns"] += 1
        with self.assertRaises(ValueError):
            evidence.resources(samples, 300, receipt)

    def test_progress_must_match_receipt(self):
        samples, receipt = self.samples()
        for rows in (samples[1:], samples[:-1], samples[:2] + samples[3:]):
            with self.assertRaises(ValueError):
                evidence.resources(rows, 300, receipt)
        for field, value in (("worker_cpu_ms", 0), ("peak_rss_kib", 36), ("worker_samples", 21),
                             ("worker_restarts", 2), ("observed_epoch_steps", 1)):
            samples, receipt = self.samples()
            samples[2][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.resources(samples, 300, receipt)
        samples, receipt = self.samples()
        samples[0]["scheduler_queue_bytes"]["own"] += 1
        with self.assertRaises(ValueError):
            evidence.resources(samples, 300, receipt)


if __name__ == "__main__":
    unittest.main()
