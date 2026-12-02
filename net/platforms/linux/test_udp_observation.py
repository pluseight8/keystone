import errno
import io
import json
import unittest
from unittest.mock import patch

import full_ip_lab as lab


class RetryObservations(unittest.TestCase):
    def test_immediate_route_errors_keep_bounded_cadence_and_evidence(self):
        clock = [0.0]
        log = io.StringIO()

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(lab.time, "monotonic", lambda: clock[0]),
            patch.object(lab.time, "sleep", sleep),
            patch.object(lab, "udp_roundtrip", side_effect=OSError(errno.ENETUNREACH, "no route")),
            self.assertRaises(OSError) as exhausted,
        ):
            lab.retry_udp(lab.SERVICE6, log, 0, 3)
        attempts = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(errno.ENETUNREACH, exhausted.exception.errno)
        self.assertEqual(30, clock[0])
        self.assertEqual(list(range(1, 41)), [row["attempt"] for row in attempts])
        self.assertEqual({"ipv6"}, {row["family"] for row in attempts})
        self.assertEqual({3}, {row["sequence"] for row in attempts})

    def test_reply_after_timeout_preserves_initial_failure(self):
        clock = [0.0]
        log = io.StringIO()

        def receive(host, deadline):
            if not clock[0]:
                clock[0] += deadline
                raise TimeoutError()
            clock[0] += 0.001

        with (
            patch.object(lab.time, "monotonic", lambda: clock[0]),
            patch.object(lab.time, "monotonic_ns", lambda: int(clock[0] * 1_000_000_000)),
            patch.object(lab, "udp_roundtrip", receive),
        ):
            verified, milliseconds, failed = lab.retry_udp(lab.SERVICE4, log, 0, 1)
        self.assertEqual((751_000_000, 751.0, 1), (verified, milliseconds, failed))
        self.assertEqual("ipv4", json.loads(log.getvalue())["family"])


if __name__ == "__main__":
    unittest.main()
