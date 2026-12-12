# SPDX-License-Identifier: Apache-2.0 OR MIT
import copy
import unittest

import day_evidence as evidence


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

    def test_worker_samples_are_current_and_windows_do_not_overlap(self):
        samples = [{"monotonic_ns": i, "planned_seconds": 300,
                    "worker": {"rss_kib": value, "fds": 15, "sockets": 8, "threads": 17}}
                   for i, value in enumerate([20, 24, 35, 18, 14])]
        summary = evidence.resources(samples, 300)
        self.assertEqual(summary["samples_per_window"], 2)
        self.assertEqual(summary["first_median"]["rss_kib"], 22)
        self.assertEqual(summary["last_median"]["rss_kib"], 16)
        del samples[2]["worker"]
        with self.assertRaises(ValueError):
            evidence.resources(samples, 300)


if __name__ == "__main__":
    unittest.main()
