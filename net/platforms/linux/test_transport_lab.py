"""Check synthetic producer accounting without requiring network namespaces."""

import unittest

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


if __name__ == "__main__":
    unittest.main()
