# SPDX-License-Identifier: Apache-2.0 OR MIT
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import day_resume


NS = 1_000_000_000


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.receipt = self.root / "receipt.json"
        self.sets = [dict(udp_verified_monotonic_ns=(end - 2) * NS,
                          udp_ipv4_verified_monotonic_ns=(end - 1) * NS,
                          set_verified_monotonic_ns=end * NS, bytes=7,
                          udp_timeouts=int(end == 18), udp_ipv4_timeouts=0)
                     for end in (8, 18, 28)]
        self.samples = [dict(monotonic_ns=at * NS, planned_seconds=30, worker_samples=5 * n + 1,
                             host_suspended_seconds=value, private="PRIVATE")
                        for n, (at, value) in enumerate(((2, 0), (7, 42), (12, 42)))]
        self.work = dict(seconds=30, sets=3, tcp_echoes=3, udp_ipv4_echoes=3, udp_ipv6_echoes=3,
                         worker_samples=11, host_suspended_seconds=42, https_bytes=21,
                         udp_ipv4_timeouts=0, udp_ipv6_timeouts=1)
        self.public = dict(status="completed", planned_seconds=30, controller_elapsed_seconds=33,
                           exit_code=0, fixture_exit_code=0, verified_workload=self.work,
                           journal_sha256={}, private="PRIVATE")

    def write(self):
        for name, rows in (("samples", self.samples), ("transactions", self.sets)):
            data = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
            (self.root / f"mixed.{name}.jsonl").write_bytes(data)
            self.public["journal_sha256"][name] = hashlib.sha256(data).hexdigest()
        self.receipt.write_text(json.dumps(self.public))

    def report(self):
        self.write()
        return day_resume.report(self.root, self.receipt)

    def test_skip_first_completion_even_if_ipv4_and_set_follow_sample(self):
        result = self.report()
        self.assertEqual((result["observed"], result["unobserved"]), (1, 0))
        self.assertEqual(result["details"], [dict(counter_increase_ms=42000, result="observed",
                         sample_to_complete_set_ms=11000, udp_ipv4_timeouts=0, udp_ipv6_timeouts=1)])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn(str(self.root), json.dumps(result))
        # A previous completion exactly at the sample is a sufficient boundary.
        self.samples[1]["monotonic_ns"] = 8 * NS
        self.assertEqual(self.report()["max_sample_to_complete_set_ms"], 10000)
        self.samples[1]["monotonic_ns"] += 1
        self.assertEqual(self.report()["max_sample_to_complete_set_ms"], 20000)

    def test_no_later_complete_set_and_unsampled_tail(self):
        self.samples[1]["monotonic_ns"] = 19 * NS
        self.samples[2]["monotonic_ns"] = 24 * NS
        self.work["host_suspended_seconds"] = 45
        result = self.report()
        self.assertEqual((result["observed"], result["unobserved"]), (0, 2))
        self.assertIsNone(result["max_sample_to_complete_set_ms"])
        self.assertEqual([row["reason"] for row in result["details"]],
                         ["no_full_set_in_window", "no_post_sample"])

    def test_another_increase_closes_the_earlier_observation_window(self):
        self.samples[2]["host_suspended_seconds"] = self.work["host_suspended_seconds"] = 50
        result = self.report()
        self.assertEqual([row["result"] for row in result["details"]], ["unobserved", "observed"])
        self.assertEqual(result["max_sample_to_complete_set_ms"], 16000)

    def test_counter_rounding_and_no_suspend(self):
        self.samples[2]["host_suspended_seconds"] = 41.999
        self.assertEqual(self.report()["counter_increases"], 1)
        self.samples[1]["host_suspended_seconds"] = 0.001
        self.samples[2]["host_suspended_seconds"] = self.work["host_suspended_seconds"] = 0
        self.assertEqual(self.report()["details"], [])

    def test_both_journals_must_match_public_receipt(self):
        for name in ("samples", "transactions"):
            self.write()
            path = self.root / f"mixed.{name}.jsonl"
            path.write_bytes(b" " + path.read_bytes())
            with self.subTest(name=name), self.assertRaises(ValueError):
                day_resume.report(self.root, self.receipt)

    def test_matched_hashes_still_require_valid_times_counts_and_status(self):
        for row, key, value in (
                (self.public, "status", "running"), (self.public, "fixture_exit_code", 1),
                (self.samples[1], "monotonic_ns", 2 * NS), (self.samples[1], "worker_samples", 2),
                (self.samples[2], "monotonic_ns", 50 * NS),
                (self.samples[2], "host_suspended_seconds", 41), (self.work, "host_suspended_seconds", 41),
                (self.samples[0], "host_suspended_seconds", False), (self.work, "sets", 4),
                (self.sets[1], "udp_verified_monotonic_ns", 7 * NS),
                (self.sets[1], "udp_ipv4_verified_monotonic_ns", 19 * NS),
                (self.sets[1], "set_verified_monotonic_ns", 16 * NS),
                (self.sets[1], "bytes", 8), (self.work, "udp_ipv6_timeouts", 0)):
            previous = row[key]
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                row[key] = value
                self.report()
            row[key] = previous

    def test_details_are_bounded_but_all_windows_are_counted(self):
        count = day_resume.MAX_DETAILS + 2
        self.samples = [dict(self.samples[0], monotonic_ns=(i + 1) * NS // 2, worker_samples=i * 5 + 1,
                             host_suspended_seconds=i + 1) for i in range(count)]
        self.work.update(worker_samples=count * 5, host_suspended_seconds=count)
        result = self.report()
        self.assertEqual(len(result["details"]), day_resume.MAX_DETAILS)
        self.assertEqual(result["observed"] + result["unobserved"], count)
        self.assertEqual(result["omitted_details"], 2)


if __name__ == "__main__":
    unittest.main()
