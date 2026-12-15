# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Offline checks for the Android regression summaries, using synthetic logs."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_internet import APP, Emulator
from emulator_regression import failure_hint, idle_summary, observations
from emulator_handover import paired_timing


class IdleEvidenceTests(unittest.TestCase):
    def setUp(self):
        # Exercise the reader on a previously checked aggregate, never a device log.
        fixture = (Path(__file__).resolve().parents[3] / "docs/network-protocol/evidence"
                   / "android-idle-v17-stage-eight.json")
        self.data = json.loads(fixture.read_text())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "idle.json"

    def read(self):
        return idle_summary(self.path, self.data["apk_sha256"], self.data["worker_sha256"])

    def test_only_approved_metrics_and_both_digests(self):
        self.data["modes"][0]["extra"] = "private"
        self.path.write_text(json.dumps(self.data))
        modes = self.read()
        self.assertEqual([m["mode"] for m in modes], ["Economy", "Normal", "Low Latency"])
        self.assertNotIn("private", json.dumps(modes))
        for field in ("apk_sha256", "worker_sha256"):
            with patch.dict(self.data, {field: "f" * 64}), self.assertRaises(ValueError):
                self.read()

    def test_incomplete_or_incoherent_samples(self):
        row = self.data["modes"][0]
        for target, key, value in [
            (row, "position", True),
            (row, "screen_end", "Awake"),
            (row, "ui_observation_window_s", float("inf")),
            (row, "screen_off_window_s", 120),
            (row, "same_tcp_socket_at_5s_checks", 1),
            (row["path_event_deltas"], "dial", False),
            (row["path_event_deltas"], "unreported", 1),
            (row["ui_deltas"], "overhead", -1),
            (row["ui_deltas"], "own", False),
            (row["fresh_transactions_after_wake"], "UDP_v6", False),
            (row["isolated_loopback_ip"], "client_to_peer_packets", 10**8),
            (row["encrypted_socket_payload_bytes"], "peer_to_client", 0),
        ]:
            with self.subTest(field=key), patch.dict(target, {key: value}), self.assertRaises(ValueError):
                self.path.write_text(json.dumps(self.data))
                self.read()

    def test_duplicate_nested_fields(self):
        self.path.write_text(json.dumps(self.data).replace('"dial": 0', '"dial": 1, "dial": 0', 1))
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            self.read()


class ObservationTests(unittest.TestCase):
    def test_phase_whitelist_excludes_untrusted_output(self):
        trace = (b"KNP:phase:manual-profile\nKNP:phase:file-picker\nKNP:phase:private\n"
                 b"error: KNP:phase:disconnect\nKNP:phase:handover private\n")
        result = observations(trace)
        self.assertEqual(result["last_phase"], "file-picker")
        self.assertNotIn("private", json.dumps(result))

    def test_last_visible_mode_keeps_low_latency_and_excludes_other_text(self):
        for mode in ("Economy", "Normal", "Low Latency"):
            label = f"{mode} · Wifi · unmetered"
            trace = f"RuntimeError: profile not observed: Economy, last visible: {label}\n"
            self.assertEqual(observations(trace.encode())["last_profile"], label)
        self.assertNotIn("last_profile", observations(b"last visible: unrecognized value"))

    def test_only_original_socket_in_handover_summary(self):
        prefix = (b"Handover 2: selected Wifi, generation 7, locked=False, "
                  b"KNP verified in 1.25s, fresh TCP in 2.50s; HOLD ")
        original = (prefix + b"closed after 1 (IOException) op=read cause=reset vpn=changed, "
                    b"original socket replies before/after trigger=1/1")
        bound = (prefix + b"finished on original socket op=done cause=ok vpn=same, "
                 b"bound socket replies before/after trigger=1/96")
        for rows in [(original, bound), (bound, original)]:
            with self.subTest(bound_first=rows[0] == bound):
                result = observations(b"\n".join(rows))
                self.assertEqual(result["handovers"], [dict(
                    index=2, radio="Wifi", locked=False, verified_seconds=1.25,
                    fresh_tcp_seconds=2.5, original_tcp="closed")])

    def test_only_standalone_results_count(self):
        trace = (b'Traceback (most recent call last):\n'
                 b'    guest.probe("suite", "PASS suite", timeout=60)\n'
                 b'    guest.probe("browser", "PASS WebView HTTPS")\n'
                 b'    print("test: authenticated peer returned test payload")\n'
                 b'AssertionError: expected PASS suite\n PASS suite\nPASS suite extra\n')
        self.assertEqual(observations(trace), observations(b""))
        result = observations(trace + b"PASS suite\nPASS WebView HTTPS\nPASS suite\r\n")
        self.assertEqual(result["exit_suites"], 2)
        self.assertEqual(result["observed"], ["webview_https"])

    def test_direct_control_failure_is_outside_suite(self):
        output = b"STEP dns-v4\nPASS suite\nFAIL java.net.ConnectException\n"
        self.assertNotIn("suite_error", observations(output))
        failure = observations(output + b"STEP udp-v6\nFAIL java.net.SocketTimeoutException\n")
        self.assertEqual((failure["suite_step"], failure["suite_error"]), ("udp-v6", "SocketTimeoutException"))


class GuestInputTests(unittest.TestCase):
    def test_failed_dump_cannot_reuse_previous_screen(self):
        guest = Emulator([])
        guest.shell = Mock(return_value="ERROR: could not get idle state")
        with self.assertRaisesRegex(RuntimeError, "fresh UI dump"):
            guest.nodes()
        self.assertFalse(any(call.args[0] == "cat" for call in guest.shell.call_args_list))

    def test_only_tap_expected_consent_dialog_once(self):
        guest = Emulator([])
        other = ET.Element("node", package=APP, text="OK")
        expected = ET.Element("node", package="com.android.vpndialogs", text="OK")
        guest.nodes = Mock(side_effect=[[other], [other, expected]])
        guest.tap = Mock()
        guest.click("OK", package="com.android.vpndialogs")
        guest.tap.assert_called_once_with(expected)

    def test_wait_for_focused_input_and_do_not_dismiss_dialog(self):
        guest = Emulator([])

        def field(text, focused):
            return ET.Element("node", {"package": APP, "class": "android.widget.EditText",
                                       "text": text, "focused": focused})

        guest.nodes = Mock(side_effect=[[field("Profile name", "false")], [field("Profile name", "true")],
                                        [field("Fixture", "true")]])
        guest.tap = Mock()
        guest.shell = Mock(return_value="mInputShown=false")
        guest.enter("Profile name", "Fixture")
        self.assertEqual([c.args for c in guest.shell.call_args_list],
                         [("input", "text", "Fixture"), ("dumpsys", "input_method")])


class DefaultNetworkTests(unittest.TestCase):
    def test_require_the_fixture_wifi_as_default(self):
        wifi = 'Wifi is connected to "AndroidWifi"'
        networks = "\nnetwork{8} ni{WIFI CONNECTED}\nnetwork{18} ni{MOBILE CONNECTED}"
        guest = Emulator([])
        for status, active, expected in ((wifi, "8", "8"), (wifi, "18", None),
                                         (wifi, "none", None), ("disconnected", "8", None)):
            with self.subTest(status=status, active=active):
                guest.shell = Mock(side_effect=[status, "Active default network: " + active + networks])
                self.assertEqual(guest.default_wifi(), expected)

    def test_wait_for_wifi_before_the_first_probe(self):
        guest = Emulator([])
        for initial in (None, "8"):
            with self.subTest(initial=initial), patch("emulator_handover.select_radio") as select:
                guest.default_wifi = Mock(side_effect=[initial, "8"])
                guest.await_fixture_wifi()
                if initial:
                    select.assert_not_called()
                else:
                    select.assert_called_once_with(guest, "Wifi")
                self.assertEqual(guest.default_wifi.call_count, 2)

    def test_missing_wifi_stops_setup(self):
        guest = Emulator([])
        guest.default_wifi = Mock(return_value=None)
        with (patch("emulator_handover.select_radio"),
              patch("emulator_internet.ExitFixture.wait", side_effect=TimeoutError)):
            with self.assertRaisesRegex(RuntimeError, "Wi-Fi was not selected"):
                guest.await_fixture_wifi()

    def test_distinguish_initial_and_final_direct_controls(self):
        steps = b"KNP:modem KNP:boot KNP:scenario\n"
        error = b"RuntimeError: probe missing 'PASS direct socket'\n"
        self.assertIn("before VPN setup", failure_hint(steps + error))
        done = b"Direct control passed before VPN setup\n"
        self.assertIn("after VPN teardown", failure_hint(steps + done + error))
        self.assertIn("initial_direct", observations(steps + done)["observed"])


class PairedTimingTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            "9.900 I KeystoneProbe: left HOLD exchange 1 peak_ms=5 late=0",
            "9.950 I KeystoneProbe: right HOLD exchange 1 peak_ms=8 late=0",
            "10.000 I KeystoneProbe: KnpSwitch2",
            "10.010 I KeystonePath: gen=7 stage=underlay-Wifi",
            "10.020 I KeystonePath: gen=7 stage=dial",
            "10.090 I KeystonePath: gen=7 stage=authenticated",
            "10.150 I KeystoneProbe: left HOLD closed after 1 (IOException) op=read cause=reset vpn=changed",
            "10.180 I KeystoneProbe: fresh PASS exit ready",
        ]
        self.rows.extend(f"{9.7 + n * 0.25:.3f} I KeystoneProbe: right HOLD exchange {n} peak_ms=8 late=0"
                         for n in range(2, 97))
        self.rows.append("34.000 I KeystoneProbe: right HOLD finished on original socket op=done cause=ok vpn=same")

    def parse(self, rows):
        return paired_timing("\n".join(rows), 2, "Wifi", 7, "fresh", {"Original": "left", "Bound": "right"})

    def test_offsets_and_terminal_categories(self):
        self.assertEqual(self.parse(self.rows), dict(
            index=2, selected_ms=10, first_dial_ms=20, authenticated_ms=90, fresh_echo_ms=180,
            original=dict(outcome="closed", operation="read", reason="reset", vpn_snapshot="changed",
                          replies=1, before_marker=1, last_reply_ms=-100, terminal_ms=150,
                          peak_echo_ms=5, over_3500_ms=0),
            bound=dict(outcome="finished", operation="done", reason="ok", vpn_snapshot="same",
                       replies=96, before_marker=1, last_reply_ms=23700, terminal_ms=24000,
                       peak_echo_ms=8, over_3500_ms=0)))

    def test_reject_incomplete_or_inconsistent_logs(self):
        rows = self.rows
        for reason, invalid in {
            "missing switch": rows[:2] + rows[3:],
            "late dial": rows[:4] + [rows[4].replace("10.020", "10.120")] + rows[5:],
            "reply gap": rows[:8] + rows[9:],
            "only 95 replies": rows[:-2] + rows[-1:],
            "missing terminal": rows[:-1],
            "duplicate terminal": rows + rows[-1:],
            "invalid cause": rows[:-1] + [rows[-1].replace("cause=ok", "cause=unknown")],
        }.items():
            with self.subTest(reason=reason), self.assertRaises(RuntimeError):
                self.parse(invalid)


if __name__ == "__main__":
    unittest.main()
