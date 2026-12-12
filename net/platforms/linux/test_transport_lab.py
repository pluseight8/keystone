"""Check synthetic producer accounting without requiring network namespaces."""

import json
import unittest
from pathlib import Path

from relay_load_lab import validate_inflight
from transport_lab import parse_report


LEGACY = """TOTAL 10 5 5 4096 0 300
DISTR schedule_lag_us 5 100 200 300 5000
DISTR small_rtt_us 1 800 800 800 800
"""
WITH_BUDGET = LEGACY + """PRODUCER 5 3
DISTR small_from_due_us 1 900 900 900 900
"""


class ProducerTest(unittest.TestCase):
    def test_expired_offers_are_distinct_from_the_cutoff(self):
        report = parse_report(WITH_BUDGET, max_build_lag_ms=5)
        self.assertEqual(report["expired_before_build"], 3)
        self.assertEqual(report["unsent_at_cutoff"], 2)

    def test_historical_reports_cannot_claim_a_budget(self):
        self.assertEqual(parse_report(LEGACY)["verified"], 5)
        with self.assertRaises(ValueError):
            parse_report(LEGACY, max_build_lag_ms=5)
        with self.assertRaises(ValueError):
            parse_report(WITH_BUDGET.replace("PRODUCER 5 3\n", ""))

    def test_reject_incomplete_or_contradictory_observations(self):
        for before, after in (("5 3\n", "5 6\n"), ("5000", "5001"), ("PRODUCER 5", "PRODUCER 6"),
                              ("small_from_due_us 1", "small_from_due_us 0"),
                              ("schedule_lag_us 5", "schedule_lag_us 4")):
            with self.subTest(after=after), self.assertRaises(ValueError):
                parse_report(WITH_BUDGET.replace(before, after), max_build_lag_ms=5)
        with self.assertRaises(ValueError):
            parse_report(WITH_BUDGET.replace("PRODUCER 5", "PRODUCER 0"))


class InflightTest(unittest.TestCase):
    def setUp(self):
        evidence = Path(__file__).resolve().parents[3] / "docs/network-protocol/evidence"
        self.trials = [json.loads(row) for row in
                       (evidence / "relay-inflight-stage-eight.jsonl").read_text().splitlines()]

    def test_strict_bounds_for_each_origin(self):
        self.assertEqual(len(self.trials), 24)
        for row in self.trials:
            rate, cap = row["rate_per_transit_client"], row["transit_inflight"]
            validate_inflight(row, 16, rate, cap)
            for flow in [row["own"], *row["transit"]]:
                for key, bad in (("peak_inflight", 97), ("offered", False), ("timed_out", -1),
                                 ("attempted", 1.0), ("verified", None), ("inflight_limit", 8),
                                 ("by_due_plus_150ms", flow["verified"] + 1),
                                 ("returned_bytes_in_window", 33)):
                    with self.subTest(key=key, cap=cap, rate=rate):
                        value = flow[key]
                        flow[key] = bad
                        with self.assertRaises(ValueError):
                            validate_inflight(row, 16, rate, cap)
                        flow[key] = value

    def test_limit_has_to_be_explicit_on_both_sides(self):
        validate_inflight({}, 16, 120, None)
        with self.assertRaises(ValueError):
            validate_inflight({}, 16, 120, 32)
        with self.assertRaises(ValueError):
            validate_inflight(self.trials[0], 16, 300, None)


if __name__ == "__main__":
    unittest.main()
