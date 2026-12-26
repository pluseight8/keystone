# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Offline checks for the Android regression summaries and isolated fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.message import Message
import hashlib
from http.client import HTTPResponse
import io
import json
import os
from pathlib import Path
import selectors
import shlex
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_internet import (APP, Emulator, ExitFixture, check_consent_windows, check_decoy,
                               check_disconnect_screen, profile_resolvers)
from internet_fixture import BULK, CHECKPOINT, Https, NAT4, NAT6, mobile_file
import emulator_doze
import emulator_preview_upgrade as upgrade
import emulator_resume
import endurance_annotations
import session_endurance as native_trials
from emulator_controls import DirectControls, PATHS, STAGES, check_rows
from emulator_dns import (BACKUP_STAGES, DnsControls, LOCKDOWN_STAGES, STAGES as DNS_STAGES, WAKE_STAGES,
                          answer, stopped_and_blocked)
from internet_fixture import FixtureHttps, SERVICE4, SERVICE6, V6Https, certificate, dns_answer
from emulator_load import compare, diagnostics_match, live_mode
from emulator_language import check_languages, notification_matches, session
from emulator_session import background_result, check_background, progress, select
import emulator_tile
from emulator_retry import guard_progress, worker_restarted
from emulator_profile import (approval_dialog, check_backup_review, matches_backup_review, matches_profile, matches_route_report,
                              profile_check, profile_mismatch, stopped_check)
from emulator_saver import battery_saver, battery_source, power_state, check_battery_saver
from emulator_protection import (LABELS, UNKNOWN, agrees_with_android, check_dns_help, check_protection,
                                 dns_notice, notice_visible, state_button)
from emulator_endurance import STEPS, check_suite, measure, process_sample, read_report, summarize
from emulator_regression import (
    comparison_summary, disclosure_summary, endurance_summary, failure_hint, handover_summary,
    idle_summary, load_summary, observations, scenario_checks,
    approval_summary, backup_contact_summary, backup_dns_summary, host_lookup_summary, preview_checks, profile_summary,
    protection_summary, retry_summary,
    scenario_api, session_summary, upload_summary,
)
from emulator_handover import active_generation, paired_timing
from emulator_peer import serve_echoes
from emulator_smoke import check_asleep, check_data, reconnect_echo, wait_for_tun_removal, wait_peer_route
from emulator_existing_vpn import StopTimeout, start_vpn, stop_client, wait_for_android_services
from emulator_nearby import check_layout_protection, make_avd, nearby_failure, require, system_image
sys.path.insert(0, str(Path(__file__).resolve().parent / "identity-test"))
from preview_check import check_launch, system_ui_wait, verify_recreation, verify_upgrade


class PreviewGuestTests(unittest.TestCase):
    def test_preview_uses_the_android_16_image_and_an_independent_package(self):
        self.assertEqual(scenario_checks("preview36", False),
                         ["--preview", "--check-setup-code", "--check-direct-families", "--check-dns-paths",
                          "--check-upload", "--check-doze-outage", "--resume-download", "v6",
                          "--endurance-minutes", "2"])
        self.assertEqual(scenario_api("preview36"), 36)
        for name in ("setup", "document", "idle", "backup", "languages", "radio"):
            self.assertEqual(scenario_api(name), 35)
            self.assertNotIn("--preview", scenario_checks(name, False))
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, ANDROID_AVD_HOME=directory):
            for api, memory in ((35, 1536), (36, 2560), (37, 3072)):
                name = f"PreviewTest{api}"
                make_avd(name, api=api)
                target = "37.0" if api == 37 else str(api)
                self.assertIn(f"target=android-{target}", Path(directory, name + ".ini").read_text().splitlines())
                cfg = Path(directory, name + ".avd/config.ini").read_text().splitlines()
                self.assertIn(f"image.sysdir.1=system-images/android-{target}/default/x86_64/", cfg)
                self.assertIn(f"hw.ramSize={memory}", cfg)
            for invalid in (True, 36.0, "36", "37.0", 34, 38, None):
                with self.assertRaises(RuntimeError):
                    system_image(invalid)

    def test_setup_api_preserves_the_full_control_sequence_and_other_guest_versions(self):
        flags = scenario_checks("setup", False)
        for flag in ("--check-direct-families", "--check-dns-paths", "--check-vpn-protection",
                     "--check-lockdown", "--offline-boot", "--check-revoke", "--check-load"):
            self.assertIn(flag, flags)
        for api in (35, 36, 37):
            self.assertEqual(scenario_api("setup", api), api)
            for scenario in ("document", "preview36", "radio", "backup", "languages", "idle"):
                with self.assertRaises(RuntimeError):
                    scenario_api(scenario, api)
        for invalid in (True, 36.0, "37", 34, 38):
            with self.assertRaises(RuntimeError):
                scenario_api("setup", invalid)

    def test_setup_api_reaches_the_isolated_command_and_does_not_credit_a_failed_guest(self):
        import emulator_regression
        with tempfile.TemporaryDirectory() as directory:
            sdk = Path(directory)
            (sdk / "platform-tools").mkdir()
            (sdk / "platform-tools/adb").touch()
            for api in (35, 36, 37):
                image = sdk / system_image(api)
                image.mkdir(parents=True)
                (image / "system.img").touch()
                evidence = sdk / f"case-{api}"
                argv = ["runner", "--scenario", "setup", "--setup-api", str(api), "--sdk", directory,
                        "--binary", sys.executable, "--apk", __file__, "--evidence", str(evidence)]
                failed = subprocess.CompletedProcess([], 1, b"KNP:boot\n")
                with (patch.object(sys, "argv", argv), patch.dict(os.environ, JAVA_HOME=directory),
                      patch("subprocess.run", return_value=failed) as launch, patch("builtins.print")):
                    self.assertEqual(emulator_regression.main(), 1)
                launch.assert_called_once()
                command = launch.call_args.args[0]
                self.assertIn("--inside", command)
                self.assertEqual(command[command.index("--setup-api") + 1], str(api))
                summary = json.loads((evidence / "summary.json").read_text())
                self.assertEqual(summary["android_api"], api)
                self.assertEqual(summary["checks"], scenario_checks("setup", False))
                self.assertFalse(summary["passed"])

    def test_service_restart_and_unmounted_storage_break_the_stability_window(self):
        def checks(predicate, reason, seconds):
            outcomes = [predicate() for _ in range(8)]
            self.assertEqual(outcomes, [False] * 7 + [True])

        def read(pid):
            return [pid, "1", "package:/system/framework/framework-res.apk", "private mounted null",
                    "Physical size: 720x1280", pid]

        shell = Mock(side_effect=[*read("1"), *read("2"), *read("2")[:3], "private unmounted null",
                                  *read("2"), *read("2")[:-1], "3", subprocess.TimeoutExpired("pm", 4),
                                  *read("3"), *read("3")])
        with patch("emulator_existing_vpn.wait", checks):
            wait_for_android_services(shell)
        self.assertFalse(any("install" in call.args for call in shell.call_args_list))

    def test_preview_requires_approval_recovery_and_exact_installer_refusal(self):
        seen = {"initial_direct", "secure_windows", "setup", "webview_https", "gateway_loss", "manual_disconnect"}
        marker = b"KNP:installer:active-vpn-refused\n"
        self.assertTrue(preview_checks(marker, seen))
        for step in seen:
            self.assertFalse(preview_checks(marker, seen - {step}))
        for output in (b"", b"Error: " + marker, 2 * marker, marker + b"KNP:installer:other"):
            self.assertFalse(preview_checks(output, seen))


class ExistingVpnStopTests(unittest.TestCase):
    @staticmethod
    def absent():
        return subprocess.CalledProcessError(1, "pidof", output="")

    def test_require_both_process_absence_and_no_established_peer(self):
        guest, link = Mock(), Mock(close_flags=3)
        guest.shell.side_effect = ["", "135", self.absent(), self.absent()]
        link.connections.side_effect = [1, 0]
        def checks(probe, reason, seconds):
            self.assertEqual(seconds, 15)
            self.assertFalse(probe())
            self.assertFalse(probe())
            self.assertTrue(probe())
        with patch("emulator_existing_vpn.wait", checks):
            stop_client(guest, link)
        self.assertEqual([c.args for c in guest.shell.call_args_list],
                         [("am", "force-stop", APP)] + [("pidof", APP)] * 3)
        self.assertEqual(link.connections.call_count, 2)

    def test_timeout_categories_disclose_no_process_or_network_details(self):
        for stopped, signal, message in (
                (False, True, "Client stop unconfirmed"),
                (True, True, "Peer still established after close signal"),
                (True, False, "Peer still established without close signal")):
            guest, link = Mock(), Mock(close_flags=7)
            guest.shell.side_effect = ["", self.absent() if stopped else "123"]
            link.connections.return_value = 1
            def checks(probe, reason, seconds):
                self.assertFalse(probe())
                link.close_flags += int(signal)
                raise TimeoutError("private")
            with patch("emulator_existing_vpn.wait", checks), self.assertRaises(StopTimeout) as err:
                stop_client(guest, link)
            self.assertEqual(err.exception.category(), message)
            self.assertNotIn("private", str(err.exception))

    def test_adb_failure_is_not_a_stopped_process(self):
        for status, output in ((1, "error"), (1, None), (2, "")):
            guest, link = Mock(), Mock(close_flags=0)
            guest.shell.side_effect = ["", subprocess.CalledProcessError(status, "pidof", output=output)]
            with self.assertRaises(subprocess.CalledProcessError):
                stop_client(guest, link)
            link.connections.assert_not_called()


class PreviewUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.guest = Mock(app=APP + ".preview", adb=["adb", "-P", "5049", "-s", "emulator-5580"])
        self.guest.shell.return_value = "1\n"
        self.args = Mock(serial="emulator-5580", adb_port=5049, apk=Path("previous.apk"),
                         upgrade_preview=["next.apk", "b" * 64, "c" * 64])

    @patch("subprocess.run")
    def test_installer_requires_the_exact_result_and_reason(self, run):
        header = "Verified org.keystone.net.preview version code 46.\n"
        reason = "Keystone VPN service is running. Keep the installed app and update after the session ends."
        done = "Update installed and verified.\n"
        for code, result, error, flags in (
                (0, header, "", {}), (1, header, reason + "\n", {"active": True}),
                (0, header + done, "", {"update": True})):
            run.return_value = subprocess.CompletedProcess([], code, result, error)
            self.assertEqual(upgrade.verified([], **flags), 46)
            for change in ({"returncode": 2}, {"stderr": "private"}, {"stdout": result + header},
                           {"stdout": result.replace(".preview", "")}, {"stdout": ""}):
                run.return_value = subprocess.CompletedProcess([], code, result, error)
                for key, value in change.items():
                    setattr(run.return_value, key, value)
                with self.assertRaises(RuntimeError) as failure:
                    upgrade.verified([], **flags)
                self.assertNotIn("private", str(failure.exception))

    @patch.object(upgrade, "verified")
    def test_requires_isolated_preview_and_increasing_version_before_install(self, verify):
        for attr, value in (("app", APP), ("adb", ["adb"])):
            with patch.object(self.guest, attr, value), self.assertRaises(RuntimeError):
                upgrade.PreviewUpgrade(self.args, self.guest, "a" * 64)
        self.guest.shell.return_value = "0"
        with self.assertRaises(RuntimeError):
            upgrade.PreviewUpgrade(self.args, self.guest, "a" * 64)
        verify.assert_not_called()
        self.guest.shell.return_value = "1"
        for versions in ([46, 46], [46, 37]):
            verify.side_effect = versions
            with self.assertRaises(RuntimeError):
                upgrade.PreviewUpgrade(self.args, self.guest, "a" * 64)
        for call in verify.call_args_list:
            self.assertNotIn("--install", call.args[0])
            self.assertIn("c" * 64, call.args[0])

    @patch("builtins.print")
    @patch.object(upgrade, "vpn_session")
    @patch.object(upgrade, "verified")
    def test_same_session_before_stop_and_same_uid_and_identity_before_reconnect(self, verify, session, log):
        for fault in ("session", "uid", "identity", None):
            with self.subTest(fault=fault):
                guest = self.guest
                guest.reset_mock()
                verify.reset_mock()
                verify.side_effect = [37, 46, 46, 46, 46]
                uid = "package:org.keystone.net.preview uid:10010"
                guest.disconnect_exit.side_effect = lambda: Emulator.disconnect_exit(guest)
                guest.shell.side_effect = ["1", uid, "4096", "versionCode=37", uid + ("1" if fault == "uid" else "")]
                guest.device_id.return_value = "changed" if fault == "identity" else "original"
                session.side_effect = [(3, 102), (3, 102), (3, 103 if fault == "session" else 102)]
                plan = upgrade.PreviewUpgrade(self.args, guest, "a" * 64)
                self.assertEqual(plan.check[-4:], ["--check-device", "emulator-5580", "--adb-port", "5049"])
                self.assertEqual(plan.command[-4:], ["--install", "emulator-5580", "--adb-port", "5049"])
                if fault:
                    with self.assertRaises(RuntimeError):
                        plan.exercise(guest, "original", Mock(), Mock())
                    self.assertNotIn("Connect", [call.args[0] for call in guest.click.call_args_list])
                    self.assertEqual(verify.call_count, 4 if fault == "session" else 5)
                else:
                    plan.exercise(guest, "original", Mock(), Mock())
                    self.assertEqual([call.args[0] for call in guest.click.call_args_list],
                                     ["Disconnect", "Done", "Connect"])
                    self.assertEqual([call.args[1] for call in guest.verify_apk.call_args_list],
                                     ["a" * 64, "a" * 64, "b" * 64])
                    self.assertEqual([call.args[0] for call in verify.call_args_list[2:]],
                                     [plan.check, plan.command, plan.command])
                    self.assertEqual([call.kwargs for call in verify.call_args_list[2:]],
                                     [{"active": True}, {"active": True}, {"update": True}])


class PeerFixtureTests(unittest.TestCase):
    @contextmanager
    def listener(self, **kwargs):
        stop, handoff = socket.socketpair()
        with (stop, handoff, socket.socket() as listener,
              socket.socket(type=socket.SOCK_DGRAM) as datagrams,
              selectors.DefaultSelector() as sel, ThreadPoolExecutor(1) as pool):
            listener.bind(("127.0.0.1", 0))
            listener.listen(8)
            datagrams.bind(listener.getsockname())
            sel.register(handoff, selectors.EVENT_READ)
            sel.register(listener, selectors.EVENT_READ, socket.SOCK_STREAM)
            sel.register(datagrams, selectors.EVENT_READ, socket.SOCK_DGRAM)
            serving = pool.submit(serve_echoes, sel, handoff, **kwargs)
            try:
                yield listener.getsockname()
            finally:
                stop.shutdown(socket.SHUT_WR)
                serving.result(timeout=2)
                self.assertEqual(len(sel.get_map()), 3)

    def test_abandoned_probe_and_split_request_do_not_block_either_protocol(self):
        with (self.listener(sources=("127.0.0.1",)) as addr,
              socket.create_connection(addr, timeout=1) as old,
              socket.create_connection(addr, timeout=1) as fresh,
              socket.socket(type=socket.SOCK_DGRAM) as udp):
            old.sendall(b"r")
            fresh.sendall(b"ks-")
            udp.settimeout(1)
            udp.sendto(b"ks-verify", addr)
            self.assertEqual(udp.recv(128), b"UDP peer: ks-verify")
            with socket.create_connection(addr, timeout=1) as ready:
                ready.sendall(b"ready")
                self.assertEqual(ready.recv(128), b"TCP peer: ready")
            fresh.sendall(b"verify")
            with fresh.makefile("rb") as stream:
                self.assertEqual(stream.read(), b"TCP peer: ks-verify")
            old.sendall(b"eady")
            self.assertEqual(old.recv(128), b"TCP peer: ready")

    def test_bad_markers_and_expired_prefix_do_not_stop_the_peer(self):
        with self.listener(sources=("127.0.0.1",), lifetime=.25) as addr:
            for data in (b"wrong", b"ready!", b"ks-"):
                with socket.create_connection(addr, timeout=2) as client:
                    client.sendall(data)
                    self.assertEqual(client.recv(128), b"")
            with socket.create_connection(addr, timeout=2) as client:
                client.sendall(b"ready")
                self.assertEqual(client.recv(128), b"TCP peer: ready")

    def test_loopback_is_not_a_guest_source_by_default(self):
        with self.listener() as addr, socket.create_connection(addr, timeout=1) as client:
            self.assertEqual(client.recv(128), b"")


class StateBoundaryTests(unittest.TestCase):
    def test_ready_marker_must_span_one_uninterrupted_authenticated_path(self):
        first = [(1, "underlay-Cellular", ""), (1, "authenticated", "")]
        changed = first + [(2, "underlay-Cellular", ""), (2, "authenticated", "")]
        restored = first + [(1, "authenticated-path-lost", ""), (1, "authenticated", "")]
        for second in (changed, restored):
            later = [(gen, stage, "other timestamp") for gen, stage, _ in second]
            with (self.subTest(second=second), patch("emulator_smoke.time.sleep"),
                  patch("emulator_smoke.read_stage_events", side_effect=[[], first, second, second, later]),
                  patch("emulator_smoke.subprocess.run", return_value=Mock(stdout=b"TCP peer: ready")) as send):
                self.assertEqual(reconnect_echo([], "Cellular"), second[-1][0])
                self.assertEqual(send.call_count, 2)

    def test_ready_attempt_limit(self):
        events = [(2, "underlay-Wifi", ""), (2, "authenticated", "")]
        with (patch("emulator_smoke.time.sleep"),
              patch("emulator_smoke.read_stage_events", return_value=events),
              patch("emulator_smoke.subprocess.run", return_value=Mock(stdout=b"other")) as send,
              self.assertRaisesRegex(RuntimeError, "no stable authenticated echo")):
            try:
                reconnect_echo([], "Wifi")
            finally:
                self.assertEqual(send.call_count, 12)

    def test_mandatory_echo_is_never_retried_or_logged_verbatim(self):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:phase:cellular-echo\n"
        for case, error, binding, current in [
            (Mock(stdout=b"secret", returncode=0), "payload", "changed", 4),
            (Mock(stdout=b"", returncode=0), "empty", "same", 3),
            (Mock(stdout=b"", returncode=1), "command", "absent", None),
            (Mock(stdout=b"", returncode=124), "timeout", "same", 3),
            (subprocess.TimeoutExpired("secret", 6), "timeout", "absent", None),
        ]:
            events = [] if current is None else [(current, "underlay-Cellular", ""), (current, "authenticated", "")]
            with (self.subTest(error=error, binding=binding),
                  patch("emulator_smoke.read_stage_events", return_value=events),
                  patch("emulator_smoke.subprocess.run", side_effect=[case]) as send,
                  self.assertRaises(RuntimeError) as caught):
                check_data([], "Cellular", 3)
            self.assertEqual(send.call_count, 1)
            expected = f"peer echo TCP v4 {error} binding {binding}"
            self.assertEqual(str(caught.exception), expected)
            output = prefix + b"RuntimeError: " + str(caught.exception).encode()
            self.assertEqual(failure_hint(output), expected)
            self.assertEqual(observations(output)["last_phase"], "cellular-echo")
            self.assertNotIn("peer echo", failure_hint(output + b" secret"))

    def test_all_four_echoes_and_toybox_udp_timeout_after_delivery(self):
        response = [Mock(stdout=proto + b" peer: ks-verify", returncode=124 if proto == b"UDP" else 0)
                    for proto in (b"TCP", b"UDP")] * 2
        with patch("emulator_smoke.subprocess.run", side_effect=response) as send:
            self.assertEqual(check_data([]), dict(TCP_v4=True, UDP_v4=True, TCP_v6=True, UDP_v6=True))
            self.assertEqual(send.call_count, 4)

    def test_sleep_entry_can_settle_but_end_cannot_retry(self):
        shell = Mock(side_effect=["mWakefulness=Dozing", "mWakefulness=Asleep"])
        with patch("emulator_smoke.time.sleep"):
            self.assertEqual(check_asleep(shell, entering=True), "Asleep")
        self.assertEqual(shell.call_count, 2)
        for state in ("Awake", "Dozing", "AsleepPending", "unknown"):
            shell = Mock(side_effect=["mWakefulness=" + state, "mWakefulness=Asleep"])
            with self.assertRaisesRegex(RuntimeError, "end of the sample"):
                check_asleep(shell, entering=False)
            self.assertEqual(shell.call_count, 1)

    def test_sleep_entry_deadline(self):
        with patch("emulator_smoke.time.monotonic", side_effect=[0, 16]):
            with self.assertRaisesRegex(RuntimeError, "before the sample"):
                check_asleep(Mock(return_value="mWakefulness=Dozing"), entering=True)

    def test_latest_selection_must_still_be_authenticated(self):
        wifi = [(1, "underlay-Wifi", ""), (1, "authenticated", "")]
        self.assertEqual(active_generation(wifi, "Wifi"), 1)
        for change in ("underlay-Cellular", "underlay-update-rejected", "underlay-Unknown", "underlay-Wifi"):
            self.assertIsNone(active_generation(wifi + [(2, change, "")], "Wifi"))
        self.assertIsNone(active_generation(wifi + [(1, "authenticated-path-lost", "")], "Wifi"))
        cell = wifi + [(2, "underlay-Cellular", ""), (1, "retired-for-network-change", "")]
        self.assertIsNone(active_generation(cell, "Cellular"))
        self.assertEqual(active_generation(cell + [(2, "authenticated", "")], "Cellular"), 2)
        down = wifi + [(3, "underlay-Unknown", ""), (1, "retired-for-network-change", "")]
        self.assertEqual(active_generation(down, "Unknown"), 3)

    def test_wait_for_system_vpn_consent(self):
        guest = Mock()
        button = {"package": "com.android.vpndialogs", "enabled": "true",
                  "text": "OK", "resource-id": "android:id/button1"}
        guest.nodes.side_effect = [[dict(button, package=APP)], [dict(button, enabled="false")], [button]]
        with patch("emulator_existing_vpn.vpn_route", return_value="tun1"), patch("emulator_nearby.time.sleep"):
            self.assertEqual(start_vpn(guest), "tun1")
        guest.tap.assert_called_once_with(button)

    def test_existing_consent_never_taps_an_unrelated_button(self):
        guest = Mock()
        guest.nodes.return_value = [{"package": APP, "text": "OK"}]
        with patch("emulator_existing_vpn.vpn_route", return_value="tun1"):
            self.assertEqual(start_vpn(guest, previous="tun0"), "tun1")
        guest.tap.assert_not_called()


class ResumeTests(unittest.TestCase):
    def test_server_requires_exit_stop_and_exact_range(self):
        data, tag = mobile_file()
        self.assertEqual(len(data), 2097152)
        self.assertEqual(hashlib.sha256(data[:CHECKPOINT]).hexdigest(),
                         "32282307041a5d59732b23c2741fcaf9cd5aa04e57168696e7d8029be05e37f5")
        self.assertEqual(tag, '"a092a54b01266475db8f0600bbf5be2a697c96764ef1f1e266b076b18d703421"')
        with tempfile.TemporaryDirectory() as work, patch("internet_fixture.observed") as seen:
            fixture = Mock(work=Path(work))
            gate = fixture.work / "exit-stopped"

            def request(offset="bytes=524288-", conditions=(tag,)):
                client = Mock(headers=Message(), wfile=io.BytesIO(), client_address=(NAT6, 443))
                client.server.download_gate = gate
                if offset:
                    client.headers["Range"] = offset
                for value in conditions:
                    client.headers["If-Match"] = value
                Https.mobile_download(client)
                return client

            fixture.node.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "before the exit stops"):
                ExitFixture.release_download(fixture)
            self.assertFalse(gate.exists())
            request().send_error.assert_called_once_with(409)
            fixture.node.poll.return_value = 0
            ExitFixture.release_download(fixture)
            with self.assertRaises(FileExistsError):
                ExitFixture.release_download(fixture)
            request(None, ()).send_error.assert_called_once_with(409)
            for offset in ("bytes=524287-", "bytes=524289-", "bytes=0-", "bytes=524288-,0-5"):
                request(offset).send_error.assert_called_once_with(416)
            for condition in ((), ("*",), (tag, tag), ("W/" + tag,), ('"old"',)):
                request(conditions=condition).send_error.assert_called_once_with(412)
            seen.assert_not_called()
            transfer = request()
            transfer.send_response.assert_called_once_with(206)
            transfer.send_header.assert_any_call("Content-Range", "bytes 524288-2097151/2097152")
            transfer.send_header.assert_any_call("Content-Length", "1572864")
            transfer.send_header.assert_any_call("ETag", tag)
            seen.assert_called_once_with("https-resume", (NAT6, 443))
            self.assertEqual(transfer.wfile.getvalue(), data[CHECKPOINT:])

    def test_same_tunnel_and_fresh_app_are_mandatory(self):
        for fresh, same in ((False, True), (True, False), (True, True)):
            guest = Mock()
            guest.shell.side_effect = ["4096", "42", "43" if fresh else "42"]
            guest.probe_result.side_effect = [["FILE checkpoint v4"],
                ["FILE checkpoint v4", "FILE interrupted socket", "PASS interruption"]]
            guest.probe.return_value = ["PASS resumed v4"]
            with patch("emulator_resume.vpn_session", side_effect=[1, 1, 1, 1 if same else 2]):
                download = emulator_resume.Transfer(guest, "v4")
                fixture = Mock()
                download.interrupted(guest, fixture)
                fixture.release_download.assert_called_once_with()
                if fresh and same:
                    download.finish(guest)
                else:
                    with self.assertRaises(RuntimeError):
                        download.finish(guest)

    def test_match_both_observers_and_exact_order(self):
        for family, address in (("v4", NAT4), ("v6", NAT6)):
            prefix = "FILE checkpoint " + family
            rows = ["KNP:paths:active", "KNP:phase:gateway-loss", "KNP:phase:file-prefix", prefix,
                    "KNP:phase:file-interrupted", prefix, "FILE interrupted timeout", "PASS interruption",
                    "KNP:paths:gateway-down", "KNP:paths:recovered", "KNP:phase:file-resume",
                    "PASS resumed " + family, "KNP:range:complete", "KNP:phase:disconnect", "KNP:paths:after"]
            events = [json.dumps(dict(service="https-" + key, source=address))
                      for key in ("initial", "release", "resume")]

            def read(client=rows, server=events):
                return emulator_resume.summary("\n".join(client).encode(), "\n".join(server).encode(), family)

            receipt = read()
            self.assertTrue(receipt["same_vpn"] and receipt["fresh_process"])
            self.assertEqual(receipt["saved_bytes"] + receipt["resumed_bytes"], 2097152)
            self.assertEqual(receipt["verified_bytes"], 2097152)
            for group in rows, events:
                for index in range(len(group)):
                    for change in ([], [group[index]] * 2, [group[index].replace(address, "other") + " private"]):
                        edited = group[:index] + change + group[index + 1:]
                        with self.assertRaises((RuntimeError, ValueError)):
                            read(edited) if group is rows else read(server=edited)
            for server in (events[::-1], [e.replace(address, "unknown") for e in events]):
                with self.assertRaises(RuntimeError):
                    read(server=server)


class UploadTests(unittest.TestCase):
    def submit(self, data, *lengths, content_type="application/octet-stream", encoding=None):
        request = Mock(path="/upload", headers=Message(), rfile=io.BytesIO(data), client_address=(NAT4, 443))
        for length in lengths:
            request.headers["Content-Length"] = str(length)
        request.headers["Content-Type"] = content_type
        if encoding:
            request.headers["Transfer-Encoding"] = encoding
        with patch("internet_fixture.observed") as observed:
            Https.do_POST(request)
        return request, observed

    def test_only_exact_uploads_have_a_content_bound_receipt(self):
        for data in (BULK, bytes(len(BULK))):
            request, observed = self.submit(data, len(data))
            request.send_error.assert_not_called()
            request.send_body.assert_called_once_with(hashlib.sha256(data).digest(), "application/octet-stream")
            observed.assert_called_once_with("https-upload", (NAT4, 443))

    def test_reject_incomplete_and_ambiguous_uploads(self):
        size = len(BULK)
        for request, observed in (
                self.submit(BULK), self.submit(BULK, size, size), self.submit(BULK, "invalid"),
                self.submit(BULK, size, encoding="chunked"), self.submit(BULK, size, content_type="text/plain"),
                self.submit(BULK, size + 1), self.submit(BULK, size - 1), self.submit(BULK[:-1], size)):
            request.send_error.assert_called_once_with(400)
            request.send_body.assert_not_called()
            observed.assert_not_called()


class LoadEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.idle = [i * 1_000_000 for i in range(24, 0, -1)]
        self.first = [[i * 2_000_000, (i + 1) * 2_000_000] for i in range(13)]
        self.second = self.first[:-1]
        self.record = [self.idle, [[25_000_000, self.first], [24_000_000, self.second]]]

    def output(self):
        return b"\n".join([b"LATENCY " + f + b" " + json.dumps(self.record).encode()
                           for f in (b"v4", b"v6")]) + b"\nPASS load\n"

    def test_overlap_percentiles_and_only_aggregates(self):
        result = load_summary(b"private logs\n" + self.output())
        self.assertEqual(result, [
            dict(family=family, verified_mib=4, outside_window_ms=[2.0],
                 transfers=[dict(body_ms=25.0, echoes=12), dict(body_ms=24.0, echoes=12)],
                 idle=dict(samples=24, p50_ms=12.0, p95_ms=23.0, max_ms=24.0),
                 loaded=dict(samples=24, p50_ms=2.0, p95_ms=2.0, max_ms=2.0))
            for family in ("v4", "v6")])

    def upload_output(self):
        row = [self.idle, [[duration, samples, 90_000_000] for duration, samples in self.record[1]]]
        return b"\n".join(b"UPLOAD " + family + b" " + json.dumps(row).encode()
                          for family in (b"v4", b"v6")) + b"\nPASS upload\n"

    def test_upload_reply_wait_never_extends_the_write_window(self):
        both = self.output() + self.upload_output()
        self.assertEqual(load_summary(both), load_summary(self.output()))
        for row in load_summary(both, upload=True):
            self.assertEqual(row["verified_mib"], 4)
            self.assertEqual(row["outside_window_ms"], [2.0])
            self.assertEqual(row["transfers"][0], dict(write_ms=25.0, receipt_ms=90.0, echoes=12))
            self.assertEqual(row["loaded"]["samples"], 24)

    def test_every_post_is_observed_in_the_right_order_at_the_private_service(self):
        raw = self.upload_output()
        v4, v6 = [json.dumps(dict(service="https-upload", source=host)).encode() + b"\n" for host in (NAT4, NAT6)]
        log = v4 * 2 + v6 * 2
        self.assertEqual(upload_summary(raw, b"SERVICE READY\n" + log), load_summary(raw, upload=True))
        for invalid in (v4 + v6, log + v6, v6 * 2 + v4 * 2, log.replace(NAT4.encode(), b"127.0.0.1"),
                        log + b"https-upload", log.replace(b"https-upload", b"https-bulk", 1)):
            with self.assertRaises(ValueError):
                upload_summary(raw, invalid)

    def test_upload_requires_both_families_and_a_separate_later_receipt(self):
        raw = self.upload_output()
        for invalid in (raw + raw, raw.replace(b"UPLOAD v4", b"LATENCY v4"),
                        raw.replace(b"PASS upload", b"PASS load"), raw.replace(b"v4", b"v6"),
                        self.output().replace(b"LATENCY", b"UPLOAD").replace(b"PASS load", b"PASS upload"),
                        *(raw.replace(b"90000000", v, 1) for v in
                          (b"true", b"0", b"25000000", b"180000000001", b"[]"))):
            with self.assertRaises(ValueError):
                load_summary(invalid, upload=True)
        with self.assertRaises(ValueError):
            load_summary(raw)

    def test_direction_specific_profile_comparisons(self):
        pair = self.output() + self.upload_output()
        combined = b"".join(pair + b"KNP:measured:" + label + b"\n"
                            for label in (b"Normal", b"Low Latency", b"Economy", b"Normal"))
        for upload in (False, True):
            result = comparison_summary(combined, upload=upload)
            self.assertEqual(len(result), 8)
            self.assertTrue(all(("receipt_ms" in row["transfers"][0]) == upload for row in result))
        with self.assertRaises(ValueError):
            comparison_summary(combined.replace(self.upload_output(), b"", 1), upload=True)

    def test_completed_download_without_an_overlapping_echo_still_counts_as_load(self):
        self.record[1].insert(0, [1_234_567, []])
        for result in load_summary(self.output()):
            self.assertEqual(result["verified_mib"], 6)
            self.assertEqual(result["transfers"][0], dict(body_ms=1.234567, echoes=0))
            self.assertEqual(sum(t["echoes"] for t in result["transfers"]), 24)

    def test_compare_requires_confirmed_profiles_and_two_complete_baselines(self):
        modes = ("Normal", "Low Latency", "Economy", "Normal")
        records = [self.output() + b"private details\nKNP:measured:" + mode.encode() + b"\n" for mode in modes]
        output = b"".join(records)
        summary = comparison_summary(output)
        self.assertEqual(summary, [
            dict(run=i, mode=mode, **row)
            for i, mode in enumerate(modes, 1) for row in load_summary(self.output())])
        for invalid in (output + records[-1], output + self.output(), b"".join(records[:3]),
                        output.replace(b"Economy", b"Normal"), output.replace(b"v6", b"v4", 1),
                        output.replace(self.output(), b"", 1), output.replace(b"measured:", b"measured:extra ", 1)):
            with self.assertRaises(ValueError):
                comparison_summary(invalid)

    def test_effective_mode_requires_worker_details_for_the_expected_network(self):
        spinner = dict(package=APP, text="Low Latency")
        metrics = dict(package=APP, text="Economy · Wifi · unmetered\nOther details")
        self.assertEqual(live_mode([spinner, metrics], APP), "Economy")
        for row in (spinner, dict(metrics, package=APP + ".preview"),
                    dict(metrics, text="Economy · Wifi · metered"), dict(metrics, text="Normal · Cellular · unmetered"),
                    dict(metrics, text="Normal · unknown · Wifi · unmetered")):
            self.assertIsNone(live_mode([row], APP))
        self.assertIsNone(live_mode([metrics, metrics], APP))

    def test_load_preview_requires_current_mode_and_excludes_private_fields(self):
        rtt = dict(count=20, p50_ms=4, p95_ms=9, p99_ms=13, jitter_ms=3)
        data = dict(client="0.1.56-alpha-test", schema=1, profile="Low Latency", underlay="Wifi",
                    metered=False, clock_status="ok", internet_profile=True, neighbor_reachable=True,
                    exit_verified=True, external_reply=True, rtt=rtt, own_bytes=2**33, transit_bytes=0,
                    overhead_bytes=100, route_check_bytes=44)
        message = {"package": APP, "resource-id": "android:id/message", "text": json.dumps(data)}
        for mode in ("Normal", "Low Latency", "Economy"):
            for samples in (None, rtt):
                row = dict(message, text=json.dumps(dict(data, profile=mode, rtt=samples)))
                self.assertTrue(diagnostics_match([row], APP, mode))
        for changes in (dict(profile="Normal"), dict(metered=True), dict(schema=True), dict(underlay="Cellular"),
                        dict(internet_profile=False), dict(tls_contact=1), dict(rtt=dict(rtt, address="private")),
                        dict(client="192.0.2.1"), dict(metered="false"), dict(own_bytes="1"), dict(own_bytes=-1),
                        dict(transit_bytes=1), dict(overhead_bytes=True), dict(clock_status="private"),
                        dict(rtt={}), dict(rtt=dict(rtt, count=False)), dict(rtt=dict(rtt, p50_ms=float("nan"))),
                        dict(rtt=dict(rtt, p95_ms="private")), dict(rtt=dict(rtt, jitter_ms=-1))):
            row = dict(message, text=json.dumps(dict(data, **changes)))
            self.assertFalse(diagnostics_match([row], APP, "Low Latency"))
        for rows in ([], [message, message], [dict(message, package=APP + ".preview")],
                     [dict(message, text="[]")], [dict(message, text="{")],
                     [dict(message, text='{"profile":"Normal",' + message["text"][1:])]):
            self.assertFalse(diagnostics_match(rows, APP, "Low Latency"))

    @patch("emulator_load.check_preview")
    @patch("emulator_load.verify_mode")
    @patch("emulator_load.switch")
    @patch("builtins.print")
    def test_guard_leak_or_late_mode_change_invalidates_round(self, log, switch, verify, preview):
        guest, fixture = Mock(), Mock()
        fixture.direct_bytes, fixture.direct_connections = [1], [1, 2]
        with self.assertRaisesRegex(RuntimeError, "direct traffic"):
            compare(guest, fixture)
        preview.assert_called_once_with(guest, "Normal")
        fixture.direct_connections = [1]
        verify.side_effect = [None, RuntimeError("policy changed")]
        with self.assertRaisesRegex(RuntimeError, "policy changed"):
            compare(guest, fixture)
        log.assert_not_called()
        switch.assert_not_called()

    def test_both_families_and_one_terminal_record(self):
        output = self.output()
        for invalid in (output.replace(b"v6", b"v4"), output.split(b"PASS")[0],
                        output + output, output.replace(b"PASS load", b"PASS load error"),
                        output.replace(b"LATENCY", b"prefix LATENCY")):
            with self.assertRaises(ValueError):
                load_summary(invalid)

    def test_incomplete_or_ambiguous_samples(self):
        for invalid in (False, -1, 0, 0.1, 180_000_000_001, "1", None, {}):
            self.idle[0] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_summary(self.output())
        self.idle.pop()
        with self.assertRaises(ValueError):
            load_summary(self.output())

    def test_overlapping_or_reversed_echoes_and_extra_tails(self):
        for invalid in ([True, 6_000_000], [-1, 1], [3_000_000, 6_000_000],
                        [4_000_000, 4_000_000], [4_000_000, 30_000_000], [1, 2, 3]):
            self.first[2] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_summary(self.output())

    def test_crossing_last_byte_cannot_complete_the_set(self):
        self.record[1][-1][0] -= 1
        with self.assertRaises(ValueError):
            load_summary(self.output())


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

    def test_idle_failure_reports_only_fixed_mode_and_reason(self):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:phase:idle-wake\nValueError: "
        row = self.data["modes"][1]
        row["ui_deltas"]["rtt_samples"] = 0
        row["private"] = "secret"
        self.path.write_text(json.dumps(self.data))
        with self.assertRaises(ValueError) as caught:
            self.read()
        line = prefix + str(caught.exception).encode()
        self.assertEqual(failure_hint(line), "Normal: missing RTT samples")
        for bad in (line + b" secret", prefix + b"secret: missing RTT samples", prefix + b"Normal: secret"):
            self.assertNotIn("secret", failure_hint(bad))
            self.assertNotIn("missing RTT samples", failure_hint(bad))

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


class PeerStatusTests(unittest.TestCase):
    def test_disconnect_requires_same_enabled_footer_before_single_tap(self):
        from emulator_smoke import disconnect_button
        def action(y, *, name="Disconnect", package=APP, enabled="true"):
            return ET.Element("node", {"text": name, "bounds": str(y), "class": "android.widget.Button",
                                       "package": package, "enabled": enabled, "clickable": "true"})
        layout = Mock(side_effect=lambda tree, connected: (tree[-1].get("bounds"),))
        target = action(400)
        frames = Mock(side_effect=[[action(300)], [action(400)], [target]])
        with patch("emulator_smoke.time.sleep"):
            self.assertIs(disconnect_button(frames, layout, APP), target)
        self.assertEqual(frames.call_count, 3)
        self.assertTrue(all(call.kwargs == {"connected": True} for call in layout.call_args_list))
        for invalid in ([target, action(400)], [action(400, name="Connect")],
                        [action(400, package="other")], [action(400, enabled="false")]):
            with patch("emulator_smoke.time.sleep"), self.assertRaises(RuntimeError):
                disconnect_button(Mock(side_effect=[[target], invalid]), layout, APP)
        frames = Mock(side_effect=[[action(i)] for i in range(8)])
        with patch("emulator_smoke.time.sleep"), self.assertRaisesRegex(RuntimeError, "unstable"):
            disconnect_button(frames, layout, APP)

    def test_disconnect_requires_both_route_families_to_clear(self):
        link = "default dev tun0 table 1074"
        shell = Mock(side_effect=[link, link, "", link, "default dev wlan0", "local ::1 dev lo"])
        ui = Mock()
        with patch("emulator_smoke.time.sleep") as delay:
            wait_for_tun_removal(shell, ui, APP)
        self.assertEqual(delay.call_count, 2)
        self.assertEqual([c.args for c in shell.call_args_list],
                         [("ip", af, "route", "show", "table", "all") for af in ("-4", "-6")] * 3)
        ui.assert_not_called()

    def test_disconnect_timeout_classifies_only_the_selected_service_and_action(self):
        route = "private dev tun12 proto kernel"
        listed = "ServiceRecord{01 u0 org.keystone.net/.KeystoneVpnService}"
        gone = "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n  (nothing)"
        connect = {"class": "android.widget.Button", "package": APP, "text": "Connect", "enabled": "true"}
        disconnect = dict(connect, text="Disconnect")
        other = dict(connect, package=APP + ".preview")
        for paths, report, controls, detail in (
                ([route, ""], listed, [other, disconnect], "v4, service=listed, action=disconnect"),
                (["", route], gone, [connect, other], "v6, service=absent, action=connect"),
                ([route, route], "private", [dict(connect, enabled="false"), other],
                 "v4+v6, service=unknown, action=unknown"),
                ([route, route], TimeoutError("private"), TimeoutError("private"),
                 "v4+v6, service=unknown, action=unknown")):
            shell, ui = Mock(side_effect=paths * 40 + [report]), Mock(side_effect=[controls])
            with patch("emulator_smoke.time.sleep"), self.assertRaises(RuntimeError) as failed:
                wait_for_tun_removal(shell, ui, APP)
            self.assertEqual(shell.call_count, 81)
            self.assertEqual(shell.call_args.args, ("dumpsys", "activity", "services", APP + "/" + APP + ".KeystoneVpnService"))
            self.assertEqual(str(failed.exception), f"Android TUN routes after disconnect ({detail})")
            raw = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: " + str(failed.exception).encode()
            self.assertEqual(failure_hint(raw), str(failed.exception))
            self.assertNotIn("private", failure_hint(raw + b" private"))
            self.assertNotIn("private", failure_hint(raw.replace(b"action=", b"action=private")))

    def test_wait_for_authentication_scrolls_only_while_the_status_is_offscreen(self):
        def page(label):
            return [{"package": APP, "class": "android.widget.ScrollView"},
                    {"package": APP, "text": label},
                    {"package": "other.app", "text": "Authenticated peer route"}]

        hidden = page("contact")
        connected = page("Authenticated peer route")
        reads = Mock(side_effect=[hidden, page("Starting"), *[page("Recovering")] * 9, connected])
        scroll, bounds = Mock(), Mock()
        with patch("emulator_smoke.time.sleep"):
            wait_peer_route(reads, APP, scroll, bounds, Mock())
        scroll.assert_called_once_with(hidden)
        bounds.assert_called_once_with(connected[1])

    def test_missing_peer_route_keeps_only_known_stage_and_state(self):
        events = [(2, "underlay-Wifi", "private"), (2, "dial", "private"), (2, "private", "private")]
        reads = Mock(return_value=[{"package": APP, "text": "Recovering"}])
        with patch("emulator_smoke.time.monotonic", side_effect=[0, 1, 55]), patch("emulator_smoke.time.sleep"):
            with self.assertRaises(RuntimeError) as raised:
                wait_peer_route(reads, APP, Mock(), Mock(), lambda: events)
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:phase:peer-authentication\nRuntimeError: "
        self.assertEqual(failure_hint(prefix + str(raised.exception).encode()), "Peer route missing UI recovering path dial")
        self.assertEqual(observations(prefix)["last_phase"], "peer-authentication")
        self.assertNotIn("private", failure_hint(prefix + b"Peer route missing UI hidden path private"))

    def test_failed_peer_dials_keep_the_failure_class_only_for_this_attempt_series(self):
        from emulator_handover import PEER_DIAL_FAILURES, peer_route_progress
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: Peer route missing UI recovering path "
        for reason in PEER_DIAL_FAILURES:
            events = [(3, name, "private") for name in ("dial", reason, "retry-backoff", "dial", "private")]
            result = peer_route_progress(events)
            self.assertEqual(result, "dial last-failure=" + reason + " dials=2")
            self.assertEqual(failure_hint(prefix + result.encode()), "Peer route missing UI recovering path " + result)
            self.assertEqual(peer_route_progress(events + [(4, "underlay-Ethernet", "")]), "underlay-Ethernet")
            self.assertEqual(peer_route_progress(events + [(3, "authenticated", ""), (3, "dial", "")]), "dial")
            self.assertEqual(peer_route_progress(events[:-2]), "retry-backoff last-failure=" + reason + " dials=1")
        self.assertEqual(peer_route_progress([(1, "private", "private")]), "unknown")
        for text in ("dial last-failure=private dials=2", "private last-failure=tcp-connect-failed dials=1",
                     "dial last-failure=tcp-connect-failed dials=private"):
            self.assertNotIn("private", failure_hint(prefix + text.encode()))


class ObservationTests(unittest.TestCase):
    def test_phase_whitelist_excludes_untrusted_output(self):
        trace = (b"KNP:phase:manual-profile\nKNP:phase:file-picker\nKNP:phase:private\n"
                 b"error: KNP:phase:disconnect\nKNP:phase:handover private\n")
        result = observations(trace)
        self.assertEqual(result["last_phase"], "file-picker")
        self.assertNotIn("private", json.dumps(result))
        for phase in ("session-background", "session-transfer"):
            result = observations(f"KNP:phase:{phase}\nKNP:phase:{phase} private\n".encode())
            self.assertEqual(result["last_phase"], phase)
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
                 b'AssertionError: expected PASS suite\n PASS suite\nPASS suite extra\nPASS WebView HTTPS suffix\n')
        self.assertEqual(observations(trace), observations(b""))
        result = observations(trace + b"PASS suite\nPASS WebView HTTPS\nPASS suite\r\n")
        self.assertEqual(result["exit_suites"], 2)
        self.assertEqual(result["observed"], ["webview_https"])

    def test_direct_control_failure_is_outside_suite(self):
        output = b"STEP dns-v4\nPASS suite\nFAIL java.net.ConnectException\n"
        self.assertNotIn("suite_error", observations(output))
        failure = observations(output + b"STEP udp-v6\nFAIL java.net.SocketTimeoutException\n")
        self.assertEqual((failure["suite_step"], failure["suite_error"]), ("udp-v6", "SocketTimeoutException"))

    def test_browser_failure_hint_contains_no_guest_details(self):
        trace = (b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:phase:applications\n"
                 b"FAIL WebView renderer\nprivate crash data\n")
        self.assertIn("Android WebView renderer exited", failure_hint(trace))
        self.assertNotIn("private", failure_hint(trace))
        self.assertNotIn("webview_https", observations(trace)["observed"])


class NativeTrialTests(unittest.TestCase):
    @staticmethod
    def record():
        transitions = native_trials.TRANSITIONS
        rows = [[i * 8000, i * 8000 + 60, [100 + i * 10000000, 11000, 5, 11], [10 + i, 8000, 5, 12]]
                for i in range(len(transitions) + 1)]
        return dict(format="android-policy-tun/2", binary_sha256="a" * 64, tls_family=4, cycles=1,
                    period_seconds=8, clean_shutdown=True,
                    columns=["start_ms", "end_ms", "client", "exit"], process_columns=list(native_trials.COUNTERS),
                    transitions=[[m, next(iter(limits), None), outcome] for m, limits, outcome in transitions],
                    samples=rows)

    def test_requires_complete_cycles_including_the_last_scheduled_exchange(self):
        trial = self.record()
        report = native_trials.summarize(trial)
        self.assertEqual(report["exchanges"], 15)
        self.assertEqual(report["client"]["cpu_seconds"], .14)
        self.assertEqual(report["exit"]["open_fds"]["peak"], 12)
        self.assertEqual(report["verified_bytes"], 15 * 65536)
        for key, value in (("cycles", True), ("cycles", 2), ("period_seconds", 7),
                           ("clean_shutdown", 1), ("samples", trial["samples"][:-1]),
                           ("process_columns", []), ("transitions", trial["transitions"][::-1]),
                           ("binary_sha256", "z" * 64), ("tls_family", 5)):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                native_trials.summarize(dict(trial, **{key: value}))
        with self.assertRaises(RuntimeError):
            native_trials.unique([("cycles", 1), ("cycles", 2)])

    def test_both_native_processes_require_valid_counters_and_bounded_timing(self):
        for index, value in ((0, 7999), (1, 16000), (1, 7900), (1, 8100.0)):
            trial = self.record()
            trial["samples"][1][index] = value
            with self.assertRaises(RuntimeError):
                native_trials.summarize(trial)
        for column in (2, 3):
            for index, value in ((0, 0), (0, 10), (0, True), (1, -1), (2, 0), (3, -1)):
                trial = self.record()
                trial["samples"][1][column][index] = value
                with self.subTest(column=column, index=index, value=value), self.assertRaises(RuntimeError):
                    native_trials.summarize(trial)
        for args in ((0, 30), (1, 0), (1, 60), (1000, 20)):
            with self.assertRaises(RuntimeError):
                native_trials.plan(*args)


class SavedEnduranceTests(unittest.TestCase):
    """Replay the committed counters with no device, private log or network access."""

    directory = Path(__file__).resolve().parents[3] / "docs/network-protocol/evidence"

    def test_preview_summaries_match_their_individual_guest_intervals(self):
        checked = set()
        for path in self.directory.glob("android-v*-api*-*.json"):
            record = read_report(path)
            if "timed_counters" not in record:
                continue
            with self.subTest(record=path.name):
                raw = path.with_name(path.stem + "-counters.json")
                self.assertEqual(record["timed_counters"], raw.name)
                report = read_report(raw)
                self.assertEqual(report["package"], "org.keystone.net.preview")
                self.assertTrue(path.name.startswith(
                    f'android-v{record["version_code"]}-api{report["android_api"]}-'))
                self.assertEqual(endurance_annotations.canonical(summarize(report)),
                                 endurance_annotations.canonical(record["summary"]))
                self.assertEqual(record["direct_controls"], ["before", "active", "gateway-down", "recovered", "after"])
                self.assertIn("manual_disconnect", record["observed"])
                self.assertEqual("webview_https" in record["observed"], report["webview"] == "passed")
                if "experimental_exit_binary_sha256" in record:
                    self.assertEqual(report["worker_sha256"], record["experimental_exit_binary_sha256"])
                if "timed_counters_sha256" in record:
                    self.assertEqual(hashlib.sha256(raw.read_bytes()).hexdigest(), record["timed_counters_sha256"])
                checked.add(raw)
        self.assertTrue(checked)
        self.assertEqual(checked, set(self.directory.glob("android-v*-api*-*-counters.json")))

    def test_hosted_batches_match_the_recorded_workload_even_if_other_scenarios_failed(self):
        checked = set()
        for path in self.directory.glob("android-v*-job-*.json"):
            record = read_report(path)
            # Early workflows published only aggregates. Never infer raw
            # samples from an aggregate or count an entire job as successful.
            if "endurance_counters" not in record:
                continue
            with self.subTest(record=path.name):
                source = record["endurance_counters"]
                raw = path.with_name(path.name.replace("android-v", "android-endurance-v", 1))
                self.assertEqual(source["file"], raw.name)
                self.assertEqual(source["sha256"], hashlib.sha256(raw.read_bytes()).hexdigest())
                self.assertEqual(path.name, f'android-v{record["version_code"]}-job-{record["source"].split("/")[-1]}.json')
                self.assertNotIn("document", record["failed_scenarios"])
                report = read_report(raw)
                self.assertEqual(record["android_api"], report["android_api"])
                batches = [dict(annotation_level="notice", title=endurance_annotations.TITLE, message=text)
                           for text in endurance_annotations.notices(report)]
                batches.append(dict(annotation_level="notice", title="Android resources",
                                    message=endurance_annotations.canonical(record["resources"])))
                self.assertEqual(endurance_annotations.replay(batches), report)
                checked.add(raw)
        self.assertTrue(checked)
        self.assertEqual(checked, set(self.directory.glob("android-endurance-v*-job-*.json")))


class EnduranceTests(unittest.TestCase):
    @staticmethod
    def extended():
        row = dict(cpu_ticks=100, threads=21, rss_kib=8000, virtual_kib=102400)
        return dict(duration_seconds=14400, interval_seconds=120, page_bytes=4096, ticks_per_second=100,
                    webview="passed", package=APP, android_api=35, apk_sha256="a" * 64, probe_sha256="b" * 64,
                    worker_sha256="c" * 64, verified_https_mib=484, initial=row,
                    samples=[dict(row, cpu_ticks=100 + i, start_ms=i * 120000, end_ms=i * 120000 + 11000)
                             for i in range(121)])

    def test_checked_sample_notices_round_trip_and_require_one_coherent_job(self):
        trial = self.extended()
        counts = dict(duration_seconds=14400, probe_sha256=trial["probe_sha256"], **summarize(trial))
        summary = dict(apk_sha256=trial["apk_sha256"], binary_sha256=trial["worker_sha256"],
                       exit_suites=123, endurance=counts)
        notices = endurance_annotations.notices(trial)
        self.assertEqual(len(notices), 8)
        self.assertTrue(all(len(m) <= 4000 and "\n" not in m and "%" not in m for m in notices))
        resource = dict(title="Android resources", annotation_level="notice", message=json.dumps(summary))
        rows = [dict(title=endurance_annotations.TITLE, annotation_level="notice", message=m) for m in notices]
        self.assertEqual(endurance_annotations.replay([{}, resource, *reversed(rows)]), trial)
        other = self.extended()
        other["samples"][55]["threads"] += 1
        mixed = dict(rows[3], message=endurance_annotations.notices(other)[3])
        changed = json.loads(rows[-1]["message"])
        changed["samples"][-1]["rss_kib"] += 1
        for bad in [rows, [resource, *rows[:-1]], [resource, *rows, rows[-1]], [resource, *rows, resource],
                    [resource, *rows[:-1], rows[2]], [resource, *rows[:3], mixed, *rows[4:]],
                    [resource, *rows[:-1], dict(rows[-1], message=json.dumps(changed))],
                    [dict(resource, message=json.dumps(dict(summary, exit_suites=122))), *rows],
                    [dict(resource, message=json.dumps(dict(summary, binary_sha256="d" * 64))), *rows]]:
            with self.assertRaises(RuntimeError):
                endurance_annotations.replay(bad)

    def test_only_publish_complete_extended_document_counters(self):
        trial = self.extended()
        for change in (dict(webview="excluded"), dict(android_api=36), dict(package=APP + ".preview"),
                       dict(apk_sha256="%0A::notice"), dict(extra="private"),
                       dict(initial=dict(trial["initial"], pid=123)), dict(samples=trial["samples"][:-1])):
            with self.assertRaises(RuntimeError):
                endurance_annotations.notices(dict(trial, **change))
        trial["samples"][27]["cpu_ticks"] = False
        with self.assertRaises(RuntimeError):
            endurance_annotations.notices(trial)

    @staticmethod
    def stat(*, pid=120, start=1400, user=12, resident=2000):
        fields = ["S"] + ["0"] * 49
        for i, value in ((14, user), (15, 8), (20, 21), (22, start), (23, 100 << 20), (24, resident)):
            fields[i - 3] = str(value)
        return f"{pid} (client) name) " + " ".join(fields)

    @staticmethod
    def suite():
        rows = []
        for offset, host in ((0, "11.77.0.10"), (4, "2001:4860:fe:0:0:0:0:10")):
            for step, result in zip(STEPS[offset:offset + 4], ("DNS", "UDP", "TCP held 5 seconds", "HTTPS 2 MiB SHA-256")):
                rows.extend([step, f"{result} {host}"])
        return rows + ["STEP doh", "DoH A and AAAA with server certificate verification", "STEP ca-scope",
                       "Rejected test certificate outside its explicit name scope", "PASS suite"]

    def test_process_counter_units_and_ambiguous_or_invalid_data(self):
        guest = Emulator([])
        guest.shell = Mock(side_effect=["120", self.stat()])
        identity, sample = process_sample(guest, 16384)
        self.assertEqual(identity, ("120", 1400))
        self.assertEqual(sample, dict(cpu_ticks=20, threads=21, rss_kib=32000, virtual_kib=102400))
        for pid, result in [("120 124", self.stat()), ("120", self.stat(pid=123)),
                            ("120", "120 (app) S 1"), ("120", self.stat(resident=0))]:
            guest.shell = Mock(side_effect=[pid, result])
            with self.assertRaises(RuntimeError):
                process_sample(guest, 4096)

    def test_suite_requires_both_families_and_clean_completion(self):
        rows = self.suite()
        check_suite(rows)
        for invalid in ([], rows[1:], rows[:-2] + ["PASS suite"], rows + ["PASS suite"],
                        rows[:-5] + rows[-4:], ["FAIL"] + rows, rows[:15] + [rows[7]] + rows[16:],
                        [s.replace("11.77.0.10", "::1") for s in rows],
                        [s.replace("11.77.0.10", "11.77.0.11") for s in rows],
                        [s.replace("2001:4860:fe:0:0:0:0:10", "2001:4860:fe::11") for s in rows],
                        [s.replace("DoH A and AAAA", "DoH") for s in rows],
                        [s.replace("2001:4860:fe:0:0:0:0:10", "::ffff:11.77.0.10") for s in rows],
                        [s.replace("UDP 11.77.0.10", "UDP 11.77.0.11") for s in rows]):
            with self.assertRaises(RuntimeError):
                check_suite(invalid)

    def test_suite_is_one_record_bound_to_this_launch(self):
        guest = Emulator([])
        rows = self.suite()
        encoded = "id SUITE/1 " + json.dumps(rows, separators=(",", ":"))
        guest.run = Mock(return_value="other SUITE/1 []\n" + encoded + "\n")
        self.assertEqual(guest.probe_rows("id"), rows)
        for report in (encoded[:-1], encoded + "\n" + encoded, "id PASS suite", "id FAIL\n" + encoded,
                       encoded.replace("SUITE/1", "SUITE/2"), "id SUITE/1 " + " " * 3000 + "[]",
                       "id SUITE/1 " + "[" * 1200 + "]" * 1200):
            guest.run.return_value = report
            with self.assertRaises(RuntimeError):
                guest.probe_rows("id")
        for bad in (None, {}, [], [None], ["PASS suite"], ["FAIL detail: private"], ["FAIL test\nPASS suite"],
                    rows[:-2] + ["PASS suite"], rows[:2] + [rows[0]] + rows[3:], rows + rows):
            guest.run.return_value = "id SUITE/1 " + json.dumps(bad)
            with self.assertRaises(RuntimeError):
                guest.probe_rows("id")

    @patch("builtins.print")
    def test_download_failure_only_refines_the_current_family_and_never_credits_a_suite(self, log):
        for family, count in (("v4", 7), ("v6", 15)):
            for phase in ("open", "first", "body", "eof", "length", "digest", "close"):
                guest = Emulator([])
                detail = "https-" + family + "-" + phase
                rows = self.suite()[:count] + ["STEP " + detail, "FAIL java.net.SocketTimeoutException"]
                guest.run = Mock(return_value="id SUITE/1 " + json.dumps(rows))
                with self.assertRaisesRegex(RuntimeError, "Incomplete Android application suite"):
                    guest.probe_result("id", "PASS suite", timeout=1)
                result = observations(log.call_args.args[0].encode())
                self.assertEqual(result["suite_step"], detail)
                self.assertEqual(result["suite_error"], "SocketTimeoutException")
                self.assertEqual(result["exit_suites"], 0)
        for invalid in ("v4-first extra", "v6-body", "v4-url", "v4-body-private"):
            result = observations(f"STEP https-v4\nSTEP https-{invalid}\nFAIL java.io.IOException\n".encode())
            self.assertEqual(result["suite_step"], "https-v4")

    @patch("builtins.print")
    def test_doh_error_reports_only_the_allowed_record_family_and_call(self, log):
        guest = Emulator([])
        for family in ("a-v6", "aaaa-v4"):
            for stage in ("open", "write", "headers", "body"):
                step = f"doh-{family}-{stage}"
                rows = self.suite()[:17] + ["STEP " + step, "FAIL java.net.SocketTimeoutException"]
                guest.run = Mock(return_value="id SUITE/1 " + json.dumps(rows))
                with self.assertRaisesRegex(RuntimeError, "Incomplete Android application suite"):
                    guest.probe_result("id", "PASS suite", timeout=1)
                result = observations(log.call_args.args[0].encode())
                self.assertEqual(result["suite_step"], step)
                self.assertEqual(result["suite_error"], "SocketTimeoutException")
                self.assertEqual(result["exit_suites"], 0)
        for invalid in ("a-v4-open", "aaaa-v6-body", "a-v6-private", "aaaa-v4-write extra"):
            result = observations(f"STEP doh\nSTEP doh-{invalid}\nFAIL java.io.IOException\n".encode())
            self.assertEqual(result["suite_step"], "doh")

    @patch("builtins.print")
    def test_suite_failure_keeps_its_step_and_does_not_pass(self, log):
        guest = Emulator([])
        rows = self.suite()[:11] + ["FAIL java.net.SocketTimeoutException"]
        guest.run = Mock(return_value="id SUITE/1 " + json.dumps(rows))
        with self.assertRaisesRegex(RuntimeError, "Incomplete Android application suite"):
            guest.probe_result("id", "PASS suite", timeout=1)
        failure = observations(log.call_args.args[0].encode())
        self.assertEqual(failure["suite_step"], "udp-v6")
        self.assertEqual(failure["suite_error"], "SocketTimeoutException")
        self.assertEqual(failure["exit_suites"], 0)

    def run_interval(self, last, *, routes=(True, True), direct=1, overrun=False, interval=120):
        guest = Emulator([])
        guest.shell = Mock(side_effect=["4096", "100", "120", self.stat(), "120", self.stat(), "120", last])
        guest.tunnel_routes = Mock(return_value=routes)
        guest.probe = Mock(return_value=self.suite())
        fixture = Mock(direct_connections=[0] * direct, direct_bytes=[0])
        times = [0, 0, 0, interval if overrun else 11, 11, interval, interval, interval + 11]
        with patch("emulator_endurance.time.monotonic", side_effect=times), \
                patch("emulator_endurance.time.sleep") as pause:
            report = measure(guest, fixture, interval // 60, interval)
        pause.assert_called_once_with(interval - 11)
        guest.probe.assert_called_with("suite", "PASS suite", timeout=interval - 30)
        return report

    def test_longer_intervals_cannot_mask_a_missed_sample_or_change_after_the_run(self):
        for interval in (300, 600):
            result = self.run_interval(self.stat(), interval=interval)
            result.update(webview="excluded", package=APP, android_api=35, apk_sha256="a" * 64, probe_sha256="b" * 64,
                          worker_sha256="c" * 64)
            self.assertEqual(summarize(result)["interval_seconds"], interval)
            self.assertEqual(summarize(result)["webview"], "excluded")
            for changed in (120, 360):
                with self.assertRaises(RuntimeError):
                    summarize(dict(result, interval_seconds=changed))
            result["samples"][-1].update(start_ms=interval * 1000 + 30000, end_ms=interval * 1000 + 31000)
            with self.assertRaisesRegex(RuntimeError, "cadence"):
                summarize(result)
            with self.assertRaisesRegex(RuntimeError, "overran"):
                self.run_interval(self.stat(), interval=interval, overrun=True)
        for minutes, interval in ((2, 600), (5, 120), (6, 360), (1445, 300)):
            with self.assertRaisesRegex(RuntimeError, "whole number"):
                measure(None, None, minutes, interval)

    def test_absolute_schedule_and_complete_trial(self):
        result = self.run_interval(self.stat(user=20))
        self.assertEqual([s["start_ms"] for s in result["samples"]], [0, 120000])
        self.assertEqual(result["verified_https_mib"], 8)
        self.assertNotIn("pid", json.dumps(result))
        result.update(webview="passed", package=APP, android_api=35, apk_sha256="a" * 64, probe_sha256="b" * 64,
                      worker_sha256="c" * 64)
        self.assertEqual(summarize(result)["webview"], "passed")
        self.assertEqual(summarize(result)["cpu_seconds"], 0.08)
        self.assertEqual(summarize(result)["peak_rss_kib"], 8000)
        first, last = result["samples"]
        for update in (dict(samples=[first]), dict(samples=[first, first]), dict(samples=[last, first]),
                       dict(samples=[first, dict(last, cpu_ticks=0)]), dict(samples=[first, dict(last, start_ms=151000)]),
                       dict(duration_seconds=180), dict(apk_sha256="unknown"), dict(verified_https_mib=4),
                       dict(webview=True), dict(webview=""), dict(threads=True), dict(private_note="unexpected")):
            with self.subTest(update=update), self.assertRaises(RuntimeError):
                summarize(dict(result, **update))

    def test_process_restart_counter_reset_route_loss_and_missed_deadline(self):
        for last in (self.stat(start=1401), self.stat(user=10)):
            with self.assertRaisesRegex(RuntimeError, "process changed"):
                self.run_interval(last)
        for error in (dict(routes=(True, False)), dict(direct=2), dict(overrun=True)):
            with self.assertRaises(RuntimeError):
                self.run_interval(self.stat(), **error)

    def test_document_summary_requires_same_guest_artifacts_and_full_browser_workload(self):
        report = self.run_interval(self.stat(user=20))
        report.update(webview="passed", package=APP, android_api=35, apk_sha256="a" * 64, probe_sha256="b" * 64,
                      worker_sha256="c" * 64, duration_seconds=360, verified_https_mib=16)
        report["samples"] += [dict(report["samples"][-1], start_ms=t, end_ms=t + 11000)
                              for t in (240000, 360000)]
        marker = b"KNP:probe-sha256:" + b"b" * 64 + b"\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"

            def read(output=marker):
                return endurance_summary(path, output, "a" * 64, "c" * 64)

            path.write_text(json.dumps(report))
            result = read()
            self.assertEqual(result["suites"], 4)
            self.assertEqual(result["elapsed_ms"], 371000)
            self.assertEqual(result["probe_sha256"], "b" * 64)
            self.assertNotIn("samples", result)
            self.assertNotIn("initial", result)
            for output in (b"", marker + marker, b"private " + marker, marker + b"KNP:probe-sha256:other"):
                with self.assertRaises(RuntimeError):
                    read(output)
            for update in (dict(webview="excluded"), dict(package=APP + ".preview"), dict(android_api=36),
                           dict(apk_sha256="d" * 64), dict(worker_sha256="d" * 64), dict(probe_sha256="d" * 64),
                           dict(duration_seconds=120, samples=report["samples"][:2], verified_https_mib=8),
                           dict(samples=[dict(s, cpu_ticks=report["initial"]["cpu_ticks"]) for s in report["samples"]]),
                           dict(ticks_per_second=10**12), dict(unknown=True)):
                path.write_text(json.dumps(dict(report, **update)))
                with self.subTest(field=list(update)[0]), self.assertRaises(RuntimeError):
                    read()
            path.write_text(json.dumps(report).replace('"threads":', '"threads": 0, "threads":', 1))
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                read()


    def test_preview_requires_android_16_browser_and_matching_binaries(self):
        report = self.run_interval(self.stat(user=20))
        report.update(webview="passed", package=APP + ".preview", android_api=36, apk_sha256="a" * 64,
                      probe_sha256="b" * 64, worker_sha256="c" * 64)
        marker = b"KNP:probe-sha256:" + b"b" * 64 + b"\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"

            def read(**options):
                return endurance_summary(path, marker, "a" * 64, "c" * 64, preview=True, **options)

            path.write_text(json.dumps(report))
            self.assertEqual(read()["suites"], 2)
            for options in (dict(extended=True), dict(counters=path.parent / "export.json")):
                with self.assertRaises(RuntimeError):
                    read(**options)
            for change in (dict(webview="excluded"), dict(package=APP), dict(android_api=35),
                           dict(apk_sha256="d" * 64), dict(worker_sha256="d" * 64), dict(probe_sha256="d" * 64)):
                path.write_text(json.dumps(dict(report, **change)))
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    read()

    def test_manual_document_does_not_change_the_standard_guest(self):
        expected = ["--check-setup-document", "--compare-load-modes", "--check-direct-families",
                    "--resume-download", "v4",
                    "--endurance-minutes"]
        self.assertEqual(scenario_checks("document", True), expected + ["240"])
        self.assertEqual(scenario_checks("document", False), expected + ["6"])
        for other in ("setup", "backup", "idle", "radio", "languages", "preview36"):
            with self.assertRaisesRegex(ValueError, "document scenario"):
                scenario_checks(other, True)

    def test_extended_guest_rejects_short_reports_and_exports_only_validated_counters(self):
        report = self.run_interval(self.stat(user=20))
        report.update(webview="passed", package=APP, android_api=35, apk_sha256="a" * 64,
                      probe_sha256="b" * 64, worker_sha256="c" * 64)
        marker = b"KNP:probe-sha256:" + b"b" * 64 + b"\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            counters = Path(directory) / "counters.json"

            def read(extended=True):
                return endurance_summary(path, marker, "a" * 64, "c" * 64, extended=extended, counters=counters)

            def fixture(minutes):
                rows = [dict(report["samples"][-1], start_ms=t, end_ms=t + 11000)
                        for t in range(0, minutes * 60000 + 1, 120000)]
                return dict(report, duration_seconds=minutes * 60, samples=rows, verified_https_mib=len(rows) * 4)

            full = fixture(240)
            for broken in (fixture(6), fixture(238), dict(full, samples=full["samples"][1:]),
                           dict(full, webview="excluded"), dict(full, extra="discard"),
                           dict(full, worker_sha256="a" * 64)):
                path.write_text(json.dumps(broken))
                with self.assertRaises(RuntimeError):
                    read()
                self.assertFalse(counters.exists())
            path.write_text(json.dumps(full))
            with self.assertRaises(RuntimeError):
                read(extended=False)
            self.assertFalse(counters.exists())
            result = read()
            self.assertEqual((result["suites"], result["verified_https_mib"]), (121, 484))
            self.assertEqual(json.loads(counters.read_text()), full)
            with self.assertRaises(FileExistsError):
                read()


class DozeOutageTests(unittest.TestCase):
    @staticmethod
    def guest(enabled=False, fail_after_write=None):
        state = dict(enabled=enabled, forced=False, powered=True, awake=True)
        guest = Emulator(["adb", "-s", "emulator-5594"], preview=True)

        def shell(*args):
            action = " ".join(args)
            if action == "cmd deviceidle enabled deep":
                return "1" if state["enabled"] else "0"
            if action == "cmd deviceidle get deep":
                return "IDLE" if state["forced"] else "ACTIVE"
            if action == "dumpsys deviceidle":
                return (f"mDeepEnabled={str(state['enabled']).lower()} mForceIdle={str(state['forced']).lower()}\n"
                        f"mScreenOn={str(state['awake']).lower()} mCharging={str(state['powered']).lower()}\n"
                        f"mState={shell('cmd', 'deviceidle', 'get', 'deep')}\n")
            if action == "dumpsys power":
                return (f"mDeviceIdleMode={str(state['forced']).lower()}\n"
                        f"mWakefulness={'Awake' if state['awake'] else 'Asleep'}")
            if action == "dumpsys battery":
                return ("Current Battery Service state:\n  AC powered: true\n"
                        "  USB powered: false\n  Wireless powered: false\n") if state["powered"] else "UPDATES STOPPED"
            writes = {"cmd deviceidle enable deep": ("enabled", True), "cmd deviceidle disable deep": ("enabled", False),
                      "dumpsys battery unplug": ("powered", False), "dumpsys battery reset": ("powered", True),
                      "input keyevent KEYCODE_SLEEP": ("awake", False), "input keyevent KEYCODE_WAKEUP": ("awake", True),
                      "cmd deviceidle force-idle deep": ("forced", True), "cmd deviceidle unforce": ("forced", False)}
            if action in writes:
                k, v = writes[action]
                state[k] = v
                if action == fail_after_write:
                    raise subprocess.TimeoutExpired("fixture", 4)
                return ""
            return {"getprop ro.kernel.qemu": "1", "getprop ro.hardware": "ranchu",
                    "settings get secure always_on_vpn_app": "null", "settings get secure always_on_vpn_lockdown": "0",
                    "getprop ro.product.cpu.abi": "x86_64", "cmd deviceidle whitelist": "system,android,1000\n",
                    "input keyevent KEYCODE_HOME": "", "wm dismiss-keyguard": ""}[action]

        guest.shell = Mock(side_effect=shell)
        return guest, state

    def test_reject_device_whitelist_overrides_and_conflicting_system_samples(self):
        guest, _ = self.guest()
        guest.adb[-1] = "phone"
        with self.assertRaisesRegex(RuntimeError, "disposable AOSP"), emulator_doze.deep_idle(guest):
            self.fail()
        guest.shell.assert_not_called()
        self.assertTrue(emulator_doze.unlisted("system-excidle,android,1000\n", guest.app))
        for row in ("user,org.keystone.net.preview,12345", "system,org.keystone.net.probe,12345",
                    "Unexpected command", "user,unknown", ""):
            self.assertFalse(emulator_doze.unlisted(row, guest.app))
        self.assertFalse(emulator_doze.matches("mState=IDLE mState=ACTIVE", {"mState": "IDLE"}))
        self.assertFalse(emulator_doze.matches("mState=IDLE_MAINTENANCE", {"mState": "IDLE"}))

    def test_power_recovery_runs_after_partial_adb_writes_and_preserves_initial_policy(self):
        for command in ("cmd deviceidle enable deep", "dumpsys battery unplug", "input keyevent KEYCODE_SLEEP",
                        "cmd deviceidle force-idle deep", "cmd deviceidle unforce", "input keyevent KEYCODE_WAKEUP"):
            guest, state = self.guest(fail_after_write=command)
            original = state.copy()
            with self.subTest(command=command), self.assertRaises(subprocess.TimeoutExpired):
                with emulator_doze.deep_idle(guest):
                    pass
            self.assertEqual(state, original)
        guest, state = self.guest(enabled=True)
        before = state.copy()
        with self.assertRaisesRegex(RuntimeError, "stop"), emulator_doze.deep_idle(guest):
            self.assertTrue(emulator_doze.device_state(guest.shell, sleeping=True, enabled=True))
            raise RuntimeError("stop")
        self.assertEqual(state, before)
        self.assertFalse(any("disable" in call.args for call in guest.shell.call_args_list))

    def test_missing_tun_and_vpn_restart_invalidate_idle_and_restore_power(self):
        guest, state = self.guest()
        before = state.copy()
        controls = Mock()
        with (patch("emulator_doze.vpn_session", side_effect=[1, 2]),
              self.assertRaisesRegex(RuntimeError, "VPN session changed")):
            emulator_doze.check_outage(guest, controls, 4096, 1)
        self.assertEqual(state, before)
        controls.check.assert_not_called()

    def test_timing_and_recovery_cannot_skip_any_interval_or_wake_control(self):
        guest, state = self.guest()
        before = state.copy()
        controls = Mock()
        dns = Mock()
        clock = [0.0]
        def advance(delay):
            clock[0] += delay
        with (patch("emulator_doze.vpn_session", return_value=1) as identity,
              patch("emulator_doze.time.monotonic", side_effect=lambda: clock[0]),
              patch("emulator_doze.time.sleep", side_effect=advance)):
            emulator_doze.check_outage(guest, controls, 4096, 1, dns=dns)
        self.assertEqual(clock[0], 120)
        self.assertEqual(state, before)
        self.assertEqual(identity.call_count, 8)
        controls.check.assert_called_once_with(guest, "wake-offline")
        dns.check.assert_called_once_with(guest, "wake-offline")
        with (patch("emulator_doze.vpn_session", return_value=1),
              patch("emulator_doze.time.monotonic", side_effect=lambda: clock[0]),
              patch("emulator_doze.time.sleep", side_effect=lambda delay: advance(delay + 10)),
              self.assertRaisesRegex(RuntimeError, "Missed a Doze observation")):
            emulator_doze.check_outage(guest, controls, 4096, 1)
        self.assertEqual(state, before)

    def test_only_all_timed_observations_and_offline_wake_before_recovery_count(self):
        rows = ["paths:before", "dns:before", "paths:active", "dns:active", "phase:gateway-loss",
                "paths:gateway-down", "dns:gateway-down",
                "phase:doze-start", "phase:doze-idle", "doze:idle:0", "doze:idle:30005",
                "doze:idle:60002", "doze:idle:90007", "doze:idle:120004", "phase:doze-wake",
                "paths:wake-offline", "dns:wake-offline", "doze:restored", "phase:doze-reconnect",
                "doze:ready:15273", "paths:recovered", "doze:recovered",
                "dns:recovered", "paths:after", "dns:after"]
        good = b"\n".join(b"KNP:" + row.encode() for row in rows)
        self.assertEqual(emulator_doze.summary(good)["idle_ms"], [0, 30005, 60002, 90007, 120004])
        self.assertEqual(emulator_doze.summary(good)["dns_paths"], list(WAKE_STAGES))
        self.assertEqual(emulator_doze.summary(good)["ready_ms"], 15273)
        for changed in (b"0", b"015273", b"40000", b"15273 private", b""):
            with self.assertRaises(RuntimeError):
                emulator_doze.summary(good.replace(b"15273", changed))
        for bad in (good + b"\nKNP:doze:restored", good.replace(b"30005", b"40000"), good.replace(b"0\n", b"00\n"),
                    good + b"\nKNP:doze:ready:15273", good.replace(b"phase:doze-reconnect", b""),
                    good.replace(b"dns:wake-offline", b"dns:recovered"), good + b"\nKNP:dns:after",
                    good.replace(b"dns:gateway-down", b""), good + b"\nKNP:dns-stop:none:denied:denied",
                    good.replace(b"120004", b"119999"), good.replace(b"90007", b"90007 private"),
                    good.replace(b"paths:wake-offline", b"paths:recovered"), good.replace(b"doze:restored", b"")):
            with self.assertRaisesRegex(RuntimeError, "inconsistent Android Doze"):
                emulator_doze.summary(bad)


class DirectControlTests(unittest.TestCase):
    @staticmethod
    def responses(outcome):
        return [f"CONTROL {path} {outcome}" for path in PATHS] + ["PASS controls"]

    def test_ordinary_socket_controls_require_an_ordered_complete_set(self):
        success = self.responses("echo")
        check_rows(success, True)
        for category in ("timeout", "unreachable", "denied", "refused"):
            blocked = self.responses(category)
            check_rows(blocked, False)
            for index in range(4):
                with self.assertRaises(RuntimeError):
                    check_rows(blocked[:index] + [success[index]] + blocked[index + 1:], False)
                with self.assertRaises(RuntimeError):
                    check_rows(success[:index] + [blocked[index]] + success[index + 1:], True)
        for rows in (self.responses("unknown"), success, blocked[::-1], blocked[1:],
                     blocked + ["PASS controls"], blocked[:2] * 2 + ["PASS controls"]):
            with self.assertRaises(RuntimeError):
                check_rows(rows, False)

    @patch("emulator_protection.agrees_with_android", return_value=True)
    def test_incomplete_restarted_controls_report_only_safe_progress(self, policy):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: "
        guest = Emulator([])
        guest.tunnel_routes = Mock(return_value=(True, True))
        guest.probe_start = Mock(return_value="rec")
        controls = DirectControls()
        controls.port = 1234
        blocked = self.responses("denied")
        for rows, reason in (
                (blocked[:2] + ["FAIL java.net.SocketException: private"], "missing TCP v6, socket"),
                (["FAIL private"], "missing TCP v4, other"),
                (blocked[:3] + ["FAIL java.io.EOFException"], "missing UDP v6, eof"),
                (blocked[1:3] + ["FAIL java.io.EOFException"], "invalid receipt"),
                (blocked[:2] + ["PASS controls"], "invalid receipt")):
            guest.probe_rows = Mock(return_value=rows)
            with self.subTest(rows=rows), patch("builtins.print") as log, self.assertRaises(RuntimeError) as caught:
                controls.check(guest, "restarted")
            expected = f"Incomplete Android direct path controls at restarted ({reason})"
            self.assertEqual(str(caught.exception), expected)
            self.assertEqual(failure_hint(prefix + expected.encode()), expected)
            self.assertNotIn("private", str(log.call_args_list))
            self.assertNotIn("KNP:paths:", str(log.call_args_list))
            for injected in (expected.replace("restarted", "private"), expected.replace(reason, "private")):
                self.assertNotIn("private", failure_hint(prefix + injected.encode()))

    def test_failed_controls_still_check_for_host_traffic(self):
        guest = Mock()
        guest.tunnel_routes.return_value = (True, True)
        controls = DirectControls()
        controls.port = 1234

        def partial(*args):
            controls.received["UDP v4"] += 1
            raise RuntimeError("probe missing 'PASS controls'")

        guest.probe.side_effect = partial
        with self.assertRaisesRegex(RuntimeError, "traffic for UDP v4"):
            controls.check(guest, "active")

    def test_dual_stack_loopback_traffic_and_clean_negative_controls(self):
        marker = b"0123456789ab"
        with DirectControls() as controls:
            def exchange(action, expected, port):
                self.assertEqual((action, expected, port), ("controls", "PASS controls", controls.port))
                for address in ("127.0.0.1", "::1"):
                    with socket.create_connection((address, port), timeout=2) as tcp:
                        tcp.sendall(marker[:3])
                        tcp.sendall(marker[3:])
                        with tcp.makefile("rb") as reply:
                            self.assertEqual(reply.read(), marker)
                    with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET,
                                       socket.SOCK_DGRAM) as udp:
                        udp.settimeout(2)
                        udp.sendto(marker, (address, port))
                        self.assertEqual(udp.recv(64), marker)
                return self.responses("echo")

            guest = Mock()
            guest.probe.side_effect = exchange
            guest.tunnel_routes.return_value = (False, False)
            controls.check(guest, "before")
            guest.probe.side_effect = None
            guest.probe.return_value = self.responses("timeout")
            for stage in (*STAGES[1:-1], "wake-offline"):
                guest.tunnel_routes.return_value = (stage != "forced-stop",) * 2
                with patch("emulator_dns.stopped_and_blocked", return_value=True) as stopped:
                    controls.check(guest, stage)
                    self.assertEqual(stopped.call_count, 2 if stage == "forced-stop" else 0)
            guest.probe.side_effect = exchange
            guest.tunnel_routes.return_value = (False, False)
            controls.check(guest, "after")
            self.assertEqual(controls.received, dict.fromkeys(PATHS, 2))

    def test_force_stop_socket_probes_require_lockdown_and_an_absent_vpn_at_both_boundaries(self):
        absent = (False, False)
        for routes, blocked in (([absent, (True, False)], [True]), ([(False, True)], []),
                                ([absent], [False]), ([absent, absent], [True, False])):
            with self.subTest(routes=routes, blocked=blocked):
                guest = Mock()
                guest.tunnel_routes.side_effect = routes
                guest.probe.return_value = self.responses("denied")
                with DirectControls() as controls, patch("emulator_dns.stopped_and_blocked", side_effect=blocked):
                    with self.assertRaisesRegex(RuntimeError, "routes|lockdown"):
                        controls.check(guest, "forced-stop")

    @patch("builtins.print")
    def test_restarted_socket_probes_require_both_routes_and_lockdown(self, log):
        routed = (True, True)
        for routes, blocked in (([(True, False)], []), ([routed, (False, True)], [True]),
                                ([routed], [False]), ([routed, routed], [True, False]),
                                ([routed, routed], [True, True])):
            with self.subTest(routes=routes, blocked=blocked):
                guest = Mock()
                guest.tunnel_routes.side_effect = routes
                guest.probe.return_value = self.responses("timeout")
                with DirectControls() as controls, patch("emulator_protection.agrees_with_android",
                                                        side_effect=blocked) as policy:
                    if routes == [routed, routed] and all(blocked):
                        controls.check(guest, "restarted")
                        log.assert_called_once_with("KNP:paths:restarted", flush=True)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "routes|lockdown"):
                            controls.check(guest, "restarted")
                        log.assert_not_called()
                    self.assertEqual(policy.call_count, len(blocked))
                    self.assertTrue(all(call.args == (guest, "blocked") for call in policy.call_args_list))

    def test_host_detects_tcp_connect_without_payload_or_unacknowledged_udp(self):
        for path in PATHS:
            with (self.subTest(path=path), self.assertRaisesRegex(RuntimeError, "traffic for " + path),
                  DirectControls() as controls):
                address = ("::1" if path.endswith("v6") else "127.0.0.1", controls.port)
                if path.startswith("TCP"):
                    with socket.create_connection(address, timeout=2) as conn:
                        conn.shutdown(socket.SHUT_WR)
                        self.assertEqual(conn.recv(1), b"")
                else:
                    with socket.socket(socket.AF_INET6 if path.endswith("v6") else socket.AF_INET,
                                       socket.SOCK_DGRAM) as conn:
                        conn.settimeout(2)
                        conn.sendto(b"x", address)
                        self.assertEqual(conn.recv(1), b"x")
                # Even if the app reports a timeout, the host saw a packet.
                guest = Mock()
                guest.probe.return_value = self.responses("timeout")
                guest.tunnel_routes.return_value = (True, True)
                controls.check(guest, "active")

    def test_no_protection_credit_if_one_route_is_lost_during_a_negative_check(self):
        guest = Mock()
        guest.probe.return_value = self.responses("denied")
        guest.tunnel_routes.side_effect = [(True, True), (True, False)]
        with DirectControls() as controls, self.assertRaisesRegex(RuntimeError, "routes"):
            controls.check(guest, "gateway-down")

    def test_only_known_path_labels_and_failures_leave_the_guest(self):
        result = observations(b"KNP:paths:before\nKNP:paths:private\nKNP:paths:after\n")
        self.assertEqual(result["direct_paths"], ["before", "invalid", "after"])
        self.assertNotIn("private", json.dumps(result))
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: "
        for kind in ("traffic", "result"):
            error = f"Unexpected Android direct path {kind} for TCP v6"
            self.assertEqual(failure_hint(prefix + error.encode()), error)
            self.assertNotIn("private", failure_hint(prefix + error.encode() + b" private"))

    @patch("builtins.print")
    def test_success_requires_the_exact_terminal_event_and_complete_suite(self, log):
        guest = Emulator([])
        for rows, expected in ((["PASS suite"], "PASS suite"), (["PASS exit ready suffix"], "PASS exit ready"),
                               (["PASS direct socket", "PASS direct socket"], "PASS direct socket"),
                               (["FAIL browser renderer", "PASS WebView HTTPS"], "PASS WebView HTTPS")):
            guest.probe_rows = Mock(return_value=rows)
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                guest.probe_result("rec", expected, timeout=1)

    def test_only_rows_with_the_matching_probe_id_are_read(self):
        guest = Emulator([])
        guest.run = Mock(return_value="--------- beginning of main\nother id NO CONNECTION timeout\n"
                                      "identity FAIL\nid PASS direct socket\n")
        self.assertEqual(guest.probe_rows("id"), ["PASS direct socket"])
        guest.run.assert_called_once_with("logcat", "-b", "main", "-d", "-v", "raw", "-s", "KeystoneProbe:I")

    @patch("builtins.print")
    def test_no_connection_requires_a_recognized_connect_error_without_other_events(self, log):
        guest = Emulator([])
        for cause in ("timeout", "unreachable", "denied", "refused"):
            rows = ["NO CONNECTION " + cause]
            guest.probe_rows = Mock(return_value=rows)
            self.assertEqual(guest.probe_result("rec", "NO CONNECTION", timeout=1), rows)
            with self.assertRaises(RuntimeError):
                guest.probe_result("rec", "PASS direct socket", timeout=1)
            if cause != "timeout":
                with self.assertRaises(RuntimeError):
                    guest.probe_result("rec", "NO CONNECTION timeout", timeout=1)
        for rows in (["FAIL java.net.SocketTimeoutException: Read timed out"], ["FAIL java.lang.OutOfMemoryError"],
                     ["PASS direct socket"], ["NO CONNECTION other"], ["NO CONNECTION timeout suffix"],
                     ["NO CONNECTION timeout", "PASS direct socket"], ["NO CONNECTION timeout"] * 2,
                     ["NO CONNECTION timeout", "FAIL"]):
            guest.probe_rows = Mock(return_value=rows)
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                guest.probe_result("rec", "NO CONNECTION", timeout=1)


class VpnProtectionTests(unittest.TestCase):
    def test_return_from_android_settings_reuses_the_keystone_activity_without_force_stop(self):
        guest = Emulator([], preview=True)
        guest.shell = Mock()
        component = APP + ".preview/" + APP + ".MainActivity"
        guest.start_app()
        guest.shell.assert_called_with("am", "start", "-W", "-n", component)
        guest.start_app(return_from_settings=True)
        guest.shell.assert_called_with("am", "start", "-W", "-f", "0x34000000", "-n", component)
        self.assertEqual(guest.shell.call_count, 4)

    def setUp(self):
        self.chip = {"package": APP, "class": "android.widget.Button", "enabled": "true", "clickable": "true"}
        self.stop = dict(self.chip, text="Disconnect", enabled="false")

    def test_independent_platform_settings_must_agree(self):
        guest = Mock(app=APP)
        for state, app, blocked in (("off", "null", "null"), ("off", "null", "0"), ("always", APP, "0"),
                                    ("blocked", APP, "1"), ("reboot", APP, "1")):
            guest.shell.side_effect = [app, blocked]
            self.assertTrue(agrees_with_android(guest, state))
            for wrong in ([APP + ".preview", blocked], [app, "2"], [app, "0" if blocked == "1" else "1"]):
                guest.shell.side_effect = wrong
                self.assertFalse(agrees_with_android(guest, state))

    def test_stopped_dns_notice_must_lead_the_app_dialog_in_the_correct_language(self):
        for api in (29, 30, 35, 36):
            for ru in (True, False):
                warning = dns_notice(api, ru, version=48)
                self.assertEqual("Android 10" in warning, api == 29)
                self.assertIn("DNS", warning)
                self.assertIn("блокировк" if ru else "blocking", warning)
                text = warning + "\n\nbody"
                item = {"package": APP, "resource-id": "android:id/message", "text": text}
                self.assertTrue(notice_visible([item], APP, api, ru, version=48))
                self.assertFalse(notice_visible([item], APP, api, not ru, version=48))
                self.assertFalse(notice_visible([item], APP, 35 if api == 29 else 29, ru, version=48))
                for bad in ([], [item, item], [dict(item, package="android")], [dict(item, text="body\n" + text)],
                            [dict(item, text=warning[:-1])], [dict(item, **{"resource-id": "android:id/title"})]):
                    self.assertFalse(notice_visible(bad, APP, api, ru, version=48))
        for bad in (28, "29", None, False):
            with self.assertRaises(RuntimeError):
                dns_notice(bad, version=48)

    def test_current_dns_notice_on_all_supported_android_releases(self):
        for api in (29, 30, 35, 36):
            for ru in (True, False):
                warning = dns_notice(api, ru, version=49)
                self.assertIn("вне VPN" if ru else "outside the VPN", warning)
                self.assertIn("блокировк" if ru else "blocking", warning)
                self.assertEqual(warning, dns_notice(29, ru, version=50))
                item = {"package": APP, "resource-id": "android:id/message", "text": warning + "\n\nbody"}
                self.assertTrue(notice_visible([item], APP, api, ru, version=49))
                self.assertFalse(notice_visible([item], APP, api, not ru, version=49))
                self.assertFalse(notice_visible([item], APP, api, ru, version=48))
                old = dict(item, text=dns_notice(api, ru, version=48) + "\n\nbody")
                self.assertFalse(notice_visible([old], APP, api, ru, version=49))
        for bad in (47, "49", None, False):
            with self.assertRaises(RuntimeError):
                dns_notice(35, version=bad)

    def test_record_only_complete_dns_disclosures_for_the_requested_scenario(self):
        direct = [b"KNP:phase:setup-code", b"KNP:dns-notice:cancel", b"KNP:consent:secure-windows",
                  b"KNP:dns-notice:review", b"KNP:phase:exit-consent"]
        help_en = [b"KNP:phase:protection-off", b"KNP:dns-notice:help-en", b"KNP:protection:off"]
        ru = [b"KNP:phase:exit-consent", b"KNP:session-profile:ru", b"KNP:dns-notice:help-ru", b"KNP:languages:en-ru-en"]
        for scenario, events, expected in (("document", direct, ["cancel", "review"]),
                                           ("preview36", direct, ["cancel", "review"]),
                                           ("setup", direct + help_en, ["cancel", "review", "help-en"]),
                                           ("languages", ru, ["help-ru"])):
            self.assertEqual(disclosure_summary(b"\nprivate\n".join(events), scenario), expected)
            for i in range(len(events)):
                with self.assertRaises(RuntimeError):
                    disclosure_summary(b"\n".join(events[:i] + events[i + 1:]), scenario)
            for bad in (list(reversed(events)), events * 2, events + [b"KNP:dns-notice:private"]):
                with self.assertRaises(RuntimeError):
                    disclosure_summary(b"\n".join(bad), scenario)
        with self.assertRaises(RuntimeError):
            disclosure_summary(b"\n".join(direct), "radio")

    def test_russian_help_checks_the_active_dialog_and_leaves_the_vpn_alone(self):
        guest = Mock(app=APP)
        guest.shell.side_effect = ["versionCode=48 targetSdk=35", "35", "window", ""]
        guest.nodes.return_value = [{"package": APP, "resource-id": "android:id/message",
                                     "text": dns_notice(35, True, version=48) + "\n\nbody"}]
        with patch("emulator_protection.check_secure_windows") as check, patch("builtins.print") as messages:
            check_dns_help(guest, russian=True)
            check.assert_called_once_with("window", APP, dialog=True)
            messages.assert_called_once_with("KNP:dns-notice:help-ru", flush=True)
        guest.click.assert_called_once_with("Блокировка без VPN · выкл.", scroll=True, package=APP)
        guest.shell.assert_called_with("input", "keyevent", "KEYCODE_BACK")

    def test_unreadable_version_is_not_an_older_release(self):
        guest = Mock(app=APP)
        guest.shell.return_value = "unavailable"
        with self.assertRaises(RuntimeError):
            check_dns_help(guest)
        guest.shell.return_value = "versionCode=47"
        check_dns_help(guest)
        guest.nodes.assert_not_called()

    def test_require_a_unique_active_control_and_correct_disconnect_policy(self):
        for state, label in LABELS.items():
            policy = dict(self.chip, text=label)
            stop = dict(self.stop, enabled="true" if state == "off" else "false")
            self.assertIs(state_button([policy, stop], APP, state), policy)
            for invalid in ([policy, policy, stop], [dict(policy, text=UNKNOWN), stop],
                            [dict(policy, package=APP + ".preview"), stop], [dict(policy, clickable="false"), stop],
                            [policy, dict(stop, enabled="false" if state == "off" else "true")], [policy],
                            [dict(policy, text=label + " private"), stop], [dict(policy, enabled="false"), stop]):
                self.assertIsNone(state_button(invalid, APP, state))

    def test_unexpected_device_or_changed_policy_prevents_success(self):
        for values in (["0"], ["1", "11"], ["1", "0", APP, "1", APP, "0"]):
            guest = Mock(app=APP)
            guest.nodes.return_value = [dict(self.chip, text="Settings"),
                                        dict(self.chip, text=LABELS["blocked"]), self.stop]
            guest.shell.side_effect = values
            with patch("builtins.print") as log, self.assertRaises(RuntimeError):
                check_protection(guest, "blocked")
            guest.click.assert_not_called()
            log.assert_called_once_with("KNP:phase:protection-blocked", flush=True)

    def test_setup_binds_all_four_policy_checks_to_direct_path_controls(self):
        options = scenario_checks("setup", False)
        self.assertTrue({"--check-vpn-protection", "--check-lockdown", "--check-direct-families", "--check-dns-paths",
                         "--check-revoke", "--offline-boot"}.issubset(options))
        lines = [b"KNP:probe-sha256:" + b"1" * 64, b"KNP:paths:before", b"KNP:dns:before",
                 b"KNP:paths:active", b"KNP:dns:active", b"KNP:paths:gateway-down", b"KNP:dns:gateway-down",
                 b"KNP:paths:recovered", b"KNP:dns:recovered", b"KNP:phase:lockdown",
                 b"KNP:phase:protection-off", b"KNP:protection:off",
                 b"KNP:phase:protection-always", b"KNP:protection:always",
                 b"KNP:phase:protection-blocked", b"KNP:protection:blocked",
                 b"KNP:paths:forced-stop", b"KNP:dns-stop:none:denied:unreachable", b"KNP:dns:forced-stop",
                 b"KNP:paths:reboot", b"KNP:dns:reboot",
                 b"KNP:phase:protection-reboot", b"KNP:protection:reboot",
                 b"KNP:phase:disconnect", b"KNP:paths:after", b"KNP:dns:after", b"KNP:phase:revoke"]
        self.assertEqual(protection_summary(b"\n".join(lines + [b"private detail"])), dict(
            probe_sha256="1" * 64, states=["off", "always", "blocked", "reboot"], dns_paths=list(LOCKDOWN_STAGES),
            stopped_dns=dict(network="none", A="denied", AAAA="unreachable")))
        for invalid in (b"vpn:denied:unreachable", b"none:direct:denied", b"wifi:timeout:exit", b"none:denied:private"):
            with self.assertRaises(RuntimeError):
                protection_summary(b"\n".join(lines).replace(b"none:denied:unreachable", invalid))
        for i, line in enumerate(lines):
            for invalid in (lines[:i] + lines[i+1:], lines[:i] + [line] + lines[i:],
                            lines[:i] + [line + b" private"] + lines[i+1:]):
                with self.assertRaises(RuntimeError):
                    protection_summary(b"\n".join(invalid))
        with self.assertRaises(RuntimeError):
            protection_summary(b"\n".join(lines[:12] + lines[14:16] + lines[12:14] + lines[16:]))


class SessionProfileTests(unittest.TestCase):
    def test_revocation_requires_the_saved_exit_and_a_fresh_complete_review(self):
        pin = "c" * 64
        revoke = (f"NodeId\n{pin}\n\nTLS  10.0.2.2:444\n\n"
                  "Keystone will ask again before connecting. Always-on cannot reconnect until you approve an exit. "
                  "Android may continue blocking connections. Your key, contacts and profiles will stay on this device.")
        again = (f"{dns_notice(35, version=56)}\n\nCheck the exit NodeId independently with its operator.\n"
                 f"{pin}\n\nTLS  10.0.2.2:444\nIP  10.77.0.2, fd42:77::2\nDNS  10.77.0.53, fd42:77::53\n\n"
                 "While connected, internet traffic and system DNS use this exit. "
                 "Its operator can read unencrypted traffic.")

        def matches(tree, reconnect):
            return approval_dialog(tree, APP, 35, pin, 444, ["10.77.0.53", "fd42:77::53"], reconnect=reconnect)

        for repeat, text in [(False, revoke), (True, again)]:
            node = {"resource-id": "android:id/message", "package": APP, "text": text}
            self.assertTrue(matches([node], repeat))
            self.assertFalse(matches([node], not repeat))
            for invalid in ([], [node, node], [dict(node, package="other")],
                            [dict(node, text=text.replace(pin, "d" * 64))],
                            [dict(node, text=text.replace("444", "445"))],
                            [dict(node, text="\n".join(text.splitlines()[:-1]))]):
                self.assertFalse(matches(invalid, repeat))
        for bad in (again.replace("::53", "::54"), again.replace("10.77.0.2", "10.77.0.3"),
                    again.partition("\n\n")[2], again.replace("10.77.0.53, ", "")):
            self.assertFalse(matches([dict(node, text=bad)], True))

    def test_exit_approval_checks_follow_manual_stop_and_require_reopened_app(self):
        self.assertIn("--check-exit-approval", scenario_checks("languages", False))
        expected = ["cancelled", "revoked", "reopened", "review-required"]
        trace = [b"KNP:phase:disconnect", b"KNP:disconnect-review:cancelled", b"KNP:disconnect-review:confirmed",
                 b"KNP:session-profile:stopped", b"KNP:phase:exit-approval",
                 *(b"KNP:exit-approval:" + step.encode() for step in expected),
                 b"Manual disconnect removed both VPN routes and the underlay decoy became reachable again"]
        good = b"\n".join(trace)
        self.assertEqual(approval_summary(good), expected)
        self.assertEqual(observations(good)["last_phase"], "exit-approval")
        for index in range(len(trace)):
            for invalid in (trace[:index] + trace[index+1:], trace[:index+1] + trace[index:],
                            trace[:index] + [trace[index] + b"-bad"] + trace[index+1:]):
                with self.assertRaises(RuntimeError):
                    approval_summary(b"\n".join(invalid))
        with self.assertRaises(RuntimeError):
            approval_summary(b"\n".join(reversed(trace)))

    @staticmethod
    def home(russian=False):
        title = "Выход подтверждён" if russian else "Authenticated internet exit"
        report = ("VPN в Android · IPv4, IPv6 и DNS совпадают с профилем." if russian
                  else "Android VPN · IPv4, IPv6 and DNS match the profile.")
        return [dict(package=APP, text=title), dict(package=APP, text=report + "\nMore details")]

    def test_route_report_requires_the_right_app_language_and_authenticated_exit(self):
        for russian in (False, True):
            screen = self.home(russian)
            self.assertTrue(matches_route_report(screen, APP, russian))
            self.assertFalse(matches_route_report(screen, APP, not russian))
            title, routes = screen
            for invalid in ([title], [routes], [title, title, routes], [title, routes, routes],
                            [title, dict(routes, package="another")], [dict(title, text="Recovering"), routes],
                            [title, dict(routes, text="Not verified\n" + routes["text"])],
                            [title, dict(routes, text=routes["text"].replace("IPv6", "IPv4"))],
                            [title, routes, {"package": APP, "class": "android.widget.EditText"}]):
                self.assertFalse(matches_route_report(invalid, APP, russian))

    pin = "e" * 64
    dual = ("11.77.0.10", "2001:4860:fe::10")

    def message(self, ru=False):
        route = "адрес и основной маршрут совпадают" if ru else "address and default route match"
        return (("Подтверждённый контакт TLS · Основной" if ru else "Verified TLS contact · Primary")
                + f"\nAndroid VPN\nIPv4 · {route}\nIPv6 · {route}\n"
                + ("DNS · список серверов совпадает" if ru else "DNS · server list matches") + "\n\n" +
                ("Параметры текущего сеанса VPN. Состояние подключения показано на главном экране.\n\nNodeId выхода"
                 if ru else "Configured for this VPN session. Check the main screen for connection status.\n\nExit NodeId")
                + "\n" + self.pin + "\n\n" + ("Основной адрес TLS" if ru else "Primary TLS address")
                + "\n10.0.2.2:4444\n\nIP  10.77.0.2, fd42:77::2\nDNS  11.77.0.10, 2001:4860:fe:0:0:0:0:10\n\n"
                + ("Сохранённый режим · Обычный" if ru else "Saved mode · Normal"))

    def test_profile_dns_matches_the_setup_method_and_order(self):
        single = self.dual[:1]
        self.assertEqual(profile_resolvers(True), single)
        self.assertEqual(profile_resolvers(False), self.dual)
        v4, v6 = self.dual
        displayed = v4 + ", 2001:4860:fe:0:0:0:0:10"
        for text, ru, backup in ((self.message(), False, False), (self.message(True), True, False),
                                 (self.backup_message(), False, True)):
            def mismatch(servers, expected):
                return profile_mismatch(text.replace(displayed, servers), self.pin, 4444, ru,
                                        resolvers=expected, backup=backup)

            self.assertIsNone(mismatch(displayed, self.dual))
            self.assertIsNone(mismatch(v4 + ", " + v6, self.dual))
            self.assertIsNone(mismatch(v4, single))
            self.assertEqual(mismatch(displayed, single), "profile-dns")
            for wrong in (v4, v6, v6 + ", " + v4, v4 + ", " + v4, displayed + ", " + v6,
                          displayed + "%private", v4 + ", ::ffff:" + v4, v4 + ", " + v6[:-1] + "1",
                          "", v4 + "," + v6, v4 + ", private"):
                self.assertEqual(mismatch(wrong, self.dual), "profile-dns")

    def fixture(self):
        return Mock(pin=self.pin, protected_port=4444, profile_resolvers=self.dual)

    def mismatch(self, message, ru):
        return profile_mismatch(message, self.pin, 4444, ru, resolvers=self.dual)

    def matches(self, message, ru, *, backup=False, offline=False):
        return matches_profile(message, self.pin, 4444, ru, resolvers=self.dual, backup=backup, offline=offline)

    def test_profile_diagnostics_publish_only_field_names(self):
        for ru in (False, True):
            text = self.message(ru)
            lines = text.splitlines()
            self.assertIsNone(self.mismatch(text, ru))
            for i, field in enumerate(("contact", "vpn", "ipv4-route", "ipv6-route", "dns-servers")):
                broken = lines.copy()
                broken[i] = "private"
                self.assertEqual(self.mismatch("\n".join(broken), ru), field)
            extra = ("В Android включён частный DNS. Запросы могут идти к другому серверу." if ru else
                     "Android reports Private DNS. The resolver may differ.")
            self.assertEqual(self.mismatch("\n".join(lines[:5] + [extra] + lines[5:]), ru),
                             "private-dns")
            self.assertEqual(self.mismatch(text.replace("fd42:77::2", "private"), ru),
                             "addresses")
            self.assertEqual(self.mismatch(text.replace(self.pin, "private"), ru),
                             "details")
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nTimeoutError: "
        reason = b"Android session profile did not match the active exit"
        for field in (b"contact", b"vpn", b"ipv4-route", b"ipv6-route", b"dns-servers", b"dialog", b"private-dns",
                      b"details", b"profile-dns", b"addresses"):
            detail = reason + b" (" + field + b")"
            self.assertEqual(failure_hint(prefix + detail), detail.decode())
        self.assertNotIn("sensitive", failure_hint(prefix + reason + b" (sensitive)"))
        self.assertNotIn("contact", failure_hint(prefix + reason + b" (contact) sensitive"))

    def test_idle_failure_category_is_allowlisted(self):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: "
        for mode in (b"Economy", b"Normal", b"Low Latency"):
            reason = mode + b": unexpected path event during sampling"
            for category in (b"metering", b"other"):
                detail = reason + b" (" + category + b")"
                self.assertEqual(failure_hint(prefix + detail), detail.decode())
            self.assertNotIn("sensitive", failure_hint(prefix + reason + b" (sensitive)"))

    def test_full_session_profile_in_both_languages(self):
        for ru in (False, True):
            message = self.message(ru)
            self.assertTrue(self.matches(message, ru))
            self.assertTrue(self.matches(message.replace("fd42:77::2", "fd42:77:0:0:0:0:0:2"), ru))
            self.assertFalse(self.matches(message, not ru))
            for original, replacement in ((self.pin, "b" * 64), ("4444", "4445"), ("10.0.2.2", "10.0.2.3"),
                                          ("10.77.0.2,", "10.77.0.3,"), ("fd42:77::2", "fd42:77::3"),
                                          ("fd42:77::2", "bad"), ("11.77.0.10", "11.77.0.11"),
                                          (message.splitlines()[-1], "Saved mode · Low Latency")):
                self.assertFalse(self.matches(message.replace(original, replacement), ru))
            self.assertFalse(self.matches(message + "\nprivate", ru))

    def test_profile_requires_live_android_routes_as_well_as_the_saved_values(self):
        for ru in (False, True):
            text = self.message(ru)
            lines = text.splitlines()
            for index in range(1, 5):
                for line in ("", "Android VPN routes unavailable", lines[index] + " extra"):
                    broken = text.replace(lines[index], line)
                    self.assertFalse(self.matches(broken, ru))
            wrong_family = text.replace("IPv4 ·", "IPv6 ·")
            self.assertFalse(self.matches(wrong_family, ru))
        offline = self.backup_message().replace("Verified TLS contact · Backup 1", "TLS contact unconfirmed")
        wrong_dns = offline.replace("DNS · server list matches", "DNS · check server list")
        self.assertFalse(self.matches(wrong_dns, False, backup=True, offline=True))

    def backup_message(self):
        return self.message().replace("Verified TLS contact · Primary", "Verified TLS contact · Backup 1").replace(
            "10.0.2.2:4444", "10.0.2.2:1\n\nBackup contact 1\n" + self.pin + "\nTLS  10.0.2.2:4444")

    def test_signed_backup_requires_the_right_endpoint_and_current_contact(self):
        message = self.backup_message()
        offline = message.replace("Verified TLS contact · Backup 1", "TLS contact unconfirmed")
        self.assertTrue(self.matches(message, False, backup=True))
        self.assertTrue(self.matches(offline, False, backup=True, offline=True))
        self.assertFalse(self.matches(message, False, backup=True, offline=True))
        self.assertFalse(self.matches(offline, False, backup=True))
        self.assertFalse(self.matches(message, False))
        for original, replacement in (("Backup 1", "Primary"), ("Backup 1", "Backup 2"),
                                      ("Backup contact 1", "Backup contact 2"),
                                      (self.pin + "\nTLS", "c" * 64 + "\nTLS"), (":1\n", ":2\n"),
                                      (":4444", ":4445"), ("Verified", "Unknown")):
            self.assertFalse(self.matches(message.replace(original, replacement), False, backup=True))

    @patch("builtins.print")
    def test_outage_with_the_same_protected_dialog(self, log):
        message = self.backup_message()
        fixture = self.fixture()
        guest = Mock(app=APP)
        guest.shell.return_value = "4096"
        def dialog(text):
            return [{"package": APP, "resource-id": "android:id/message", "text": text},
                    {"package": APP, "resource-id": "android:id/button1"}]
        def outage():
            fixture.stop.assert_called_once_with(fixture.node)
            self.assertEqual([c.args[0] for c in guest.click.call_args_list], ["Settings", "VPN session profile"])
            return dialog(message.replace("Verified TLS contact · Backup 1", "TLS contact unconfirmed"))
        nodes = iter([lambda: [dict(package=APP, text="Settings")], self.home,
                      lambda: [dict(package=APP, text="VPN session profile", enabled="true")],
                      lambda: dialog(message), outage])
        guest.nodes.side_effect = lambda: next(nodes)()
        with patch("emulator_profile.vpn_session", return_value=17), \
                patch("emulator_profile.check_secure_windows") as secure:
            profile_check(guest, fixture, "backup-outage")
            self.assertEqual(secure.call_count, 2)
        log.assert_called_with("KNP:session-profile:backup-outage", flush=True)

    def backup_review(self):
        return (dns_notice(35, version=54) + "\n\nCheck the exit NodeId independently with its operator.\n"
                + self.pin + "\n\nTLS  10.0.2.2:1\n\nKeystone can switch to these saved contacts automatically. "
                "Check each NodeId and TLS address.\n\nBackup contact 1\n" + self.pin + "\nTLS  10.0.2.2:4444"
                "\nIP  10.77.0.2, fd42:77:0:0:0:0:0:2\nDNS  11.77.0.10, 2001:4860:fe::10\n\n"
                "While connected, internet traffic and system DNS use this exit. Its operator can read unencrypted traffic.")

    def test_approval_shows_primary_and_only_the_signed_fallback_before_connecting(self):
        def node(text):
            return {"package": APP, "resource-id": "android:id/message", "text": text}

        def matches(tree):
            return matches_backup_review(tree, APP, 35, self.pin, 4444, self.dual)

        text = self.backup_review()
        self.assertTrue(matches([node(text)]))
        for tree in ([], [node(text), node(text)], [dict(node(text), package=APP + ".preview")],
                     [dict(node(text), **{"resource-id": "android:id/title"})]):
            self.assertFalse(matches(tree))
        lines = text.splitlines()
        for i in range(len(lines)):
            self.assertFalse(matches([node("\n".join(lines[:i] + lines[i + 1:]))]))
        for bad in (text.replace(self.pin, "a" * 64, 1), text.replace("4444", "4445"),
                    text.replace("1\n" + self.pin, "1\n" + "d" * 64),
                    text.replace("contact 1", "contact 2"), text.replace("10.77.0.2", "10.77.0.3"),
                    text.replace("2001:4860:fe::10", "2001:4860:fe::11"),
                    text.replace("10.0.2.2:1", "10.0.2.2:4444"), text + "\n\nBackup contact 2"):
            self.assertFalse(matches([node(bad)]))

    @patch("builtins.print")
    def test_backup_approval_reports_only_a_secure_dialog_without_its_values(self, log):
        guest = Mock(app=APP)
        guest.nodes.return_value = [{"package": APP, "resource-id": "android:id/message", "text": self.backup_review()}]
        fixture = Mock(pin=self.pin, protected_port=4444, profile_resolvers=self.dual)
        guest.shell.side_effect = ["35", "missing windows", "35", "report"]
        with self.assertRaises(RuntimeError):
            check_backup_review(guest, fixture)
        log.assert_not_called()
        with patch("emulator_profile.check_secure_windows") as secure:
            check_backup_review(guest, fixture)
        secure.assert_called_once_with("report", APP, dialog=True)
        log.assert_called_once_with("KNP:backup-review:verified", flush=True)

    def test_backup_contact_requires_both_verified_states_and_the_outage(self):
        self.assertIn("--check-backup-contact", scenario_checks("backup", False))
        lines = [b"KNP:phase:backup-invitation", b"KNP:phase:exit-consent", b"KNP:backup-review:verified",
                 b"KNP:phase:applications", b"PASS suite",
                 b"KNP:phase:gateway-loss", b"KNP:phase:profile-view-backup-outage",
                 b"KNP:route-report:backup-outage", b"KNP:session-profile:backup-connected",
                 b"KNP:session-profile:backup-outage",
                 b"Gateway loss kept both VPN default routes and blocked the directly reachable TCP decoy",
                 b"PASS suite", b"KNP:phase:profile-view-backup-restored", b"KNP:route-report:backup-restored",
                 b"KNP:session-profile:backup-restored",
                 b"KNP:phase:lockdown", b"PASS suite", b"PASS suite"]
        self.assertEqual(backup_contact_summary(b"private\n" + b"\n".join(lines)),
                         ["backup-1", "unconfirmed", "backup-1"])
        for i, line in enumerate(lines):
            for invalid in (lines[:i] + lines[i + 1:], lines[:i] + [line] + lines[i:]):
                with self.assertRaises(RuntimeError):
                    backup_contact_summary(b"\n".join(invalid))
        for invalid in (lines[::-1], lines + [b"KNP:session-profile:private"]):
            with self.assertRaises(RuntimeError):
                backup_contact_summary(b"\n".join(invalid))

    @patch("builtins.print")
    def test_profile_check_requires_a_secure_dialog_and_the_original_vpn(self, log):
        for final in (17, 18):
            guest = Mock(app=APP)
            guest.shell.return_value = "4096"
            def node(**kwargs):
                return dict(package=APP, **kwargs)
            guest.nodes.side_effect = [
                [node(text="Settings")], self.home(), [node(text="VPN session profile", enabled="true")],
                [node(text=self.message(), **{"resource-id": "android:id/message"}),
                 node(**{"resource-id": "android:id/button1"})]]
            with patch("emulator_profile.vpn_session", side_effect=[17, final]), \
                    patch("emulator_profile.check_secure_windows") as secure:
                if final == 17:
                    profile_check(guest, self.fixture(), "retry")
                    log.assert_called_with("KNP:session-profile:retry", flush=True)
                else:
                    with self.assertRaisesRegex(RuntimeError, "restarted"):
                        profile_check(guest, self.fixture(), "retry")
                    log.assert_called_with("KNP:route-report:retry", flush=True)
                secure.assert_called_once_with("4096", APP, dialog=True)
        guest.nodes.side_effect = None
        guest.nodes.return_value = [dict(package=APP, text="VPN session profile", enabled="true"),
                                    {"package": APP, "class": "android.widget.EditText", "enabled": "true"}]
        with self.assertRaisesRegex(RuntimeError, "previous VPN profile"):
            stopped_check(guest)
        guest.nodes.side_effect = [[], self.home(), guest.nodes.return_value]
        with patch("emulator_profile.vpn_session", return_value=17), self.assertRaisesRegex(RuntimeError, "draft"):
            profile_check(guest, Mock(), "en")

    def test_ordered_profile_markers_include_restart_and_disconnect(self):
        self.assertIn("--check-session-profile", scenario_checks("languages", False))
        trace = [
            b"KNP:phase:profile-view-en", b"KNP:route-report:en", b"KNP:session-profile:en", b"KNP:phase:language-switch",
            b"KNP:phase:profile-view-ru", b"KNP:route-report:ru", b"KNP:session-profile:ru", b"KNP:phase:language-switch",
            b"KNP:languages:en-ru-en", b"KNP:phase:retry-restore", b"KNP:phase:profile-view-retry",
            b"KNP:route-report:retry", b"KNP:session-profile:retry", b"KNP:retry:restored", b"KNP:phase:disconnect",
            b"KNP:phase:profile-view-stopped", b"KNP:session-profile:stopped"]
        good = b"\n".join(trace)
        self.assertEqual(profile_summary(good), ["en", "ru", "retry", "stopped"])
        self.assertEqual(observations(good)["last_phase"], "profile-view-stopped")
        for index in range(len(trace)):
            for invalid in (trace[:index] + trace[index+1:], trace[:index+1] + trace[index:]):
                with self.assertRaises(RuntimeError):
                    profile_summary(b"\n".join(invalid))
        with self.assertRaises(RuntimeError):
            profile_summary(good.replace(b":retry\n", b":ru\n"))


class DnsControlTests(unittest.TestCase):
    def test_fixture_body_bounds_each_tls_write_and_propagates_a_stall(self):
        # A single sendall of the whole file truncated slow Android downloads.
        for body in (BULK, BULK[:65537], b"short response"):
            handler = Mock()
            Https.send_body(handler, body, "application/octet-stream")
            handler.send_header.assert_any_call("Content-Length", str(len(body)))
            chunks = [call.args[0] for call in handler.wfile.write.call_args_list]
            self.assertTrue(all(0 < len(chunk) <= 65536 for chunk in chunks))
            self.assertEqual(b"".join(chunks), body)
        handler = Mock()
        handler.wfile.write.side_effect = [65536, TimeoutError()]
        with self.assertRaises(TimeoutError):
            Https.send_body(handler, BULK, "application/octet-stream")
        self.assertEqual(handler.wfile.write.call_count, 2)

    def test_idle_handshake_does_not_serialize_verified_doh(self):
        with tempfile.TemporaryDirectory() as work, patch("internet_fixture.observed") as events:
            directory = Path(work)
            client = ssl.create_default_context(cafile=str(certificate(directory)))
            # Cover strict chain validation on older Python versions too.
            client.verify_flags |= ssl.VERIFY_X509_STRICT
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(directory / "server.pem", directory / "server-key.pem")
            for server, host, name, family in ((FixtureHttps, "127.0.0.1", "v4.knp.test", "6"),
                                                (V6Https, "::1", "v6.knp.test", "4")):
                query = self.question("123456789abc", family)
                with server((host, 0), tls) as listener, ThreadPoolExecutor(1) as executor:
                    address = listener.server_address[:2]
                    running = executor.submit(listener.serve_forever, 0.05)
                    try:
                        # Keep a TCP connection open without sending ClientHello.
                        with (socket.create_connection(address, timeout=3),
                              socket.create_connection(address, timeout=3) as peer,
                              client.wrap_socket(peer, server_hostname=name) as connection):
                            connection.sendall(
                                (f"POST /dns-query HTTP/1.0\r\nHost: {name}\r\n"
                                 f"Content-Type: application/dns-message\r\n"
                                 f"Content-Length: {len(query)}\r\n\r\n").encode("ascii") + query)
                            with HTTPResponse(connection) as response:
                                response.begin()
                                self.assertEqual(response.status, 200)
                                self.assertEqual(response.getheader("Content-Type"), "application/dns-message")
                                self.assertEqual(response.read(), dns_answer(query))
                        events.assert_called_once()
                        self.assertEqual(events.call_args.args[0], "doh")
                        events.reset_mock()
                    finally:
                        listener.shutdown()
                        running.result(timeout=3)

    @staticmethod
    def question(record, family):
        kind = b"\1" if family == "4" else b"\x1c"
        return (b"\x12\x34\1\0\0\1" + bytes(6) + b"\x0fks-" + record.encode() +
                b"\x02v" + family.encode() + b"\x03knp\x04test\0\0" + kind + b"\0\1")

    def test_private_exit_and_direct_dns_are_distinct_and_check_the_full_name(self):
        record = "123456789abc"
        for family, direct, exit_ip, af in (("4", "192.0.2.76", SERVICE4, socket.AF_INET),
                                            ("6", "2001:db8::76", SERVICE6, socket.AF_INET6)):
            query = self.question(record, family)
            marker, response = answer(query)
            self.assertEqual(marker, (record, family))
            self.assertEqual(response[:12], b"\x12\x34\x81\x80\0\1\0\1" + bytes(4))
            self.assertEqual(response[12:len(query)], query[12:])
            self.assertTrue(response.endswith(socket.inet_pton(af, direct)))
            self.assertEqual(answer(query.upper())[0], marker)
            self.assertTrue(dns_answer(query).endswith(socket.inet_pton(af, exit_ip)))
            self.assertEqual(answer(query.replace(b"knp", b"net")), (None, None))
            for bad in (query[:-1], query.replace(b"ks-", b"no-"), query[:-1] + b"\2",
                        query.replace(b"\x0fks", b"\x0fqs"), query[:2] + b"\x81" + query[3:]):
                self.assertEqual(answer(bad), ("unexpected", None))
            for length in range(len(query)):
                self.assertIsNone(answer(query[:length])[1])
            self.assertEqual(dns_answer(query.replace(b"ks-", b"no-"))[3], 0x83)

    def host_question(self, record, family):
        return self.question(record, family).replace(b"\x02v" + family.encode(), b"\x03app")

    def test_address_lookup_uses_one_fresh_host_with_separate_query_counters(self):
        record = "123456789abc"
        for family, direct, exit_ip, af in (("4", "192.0.2.76", SERVICE4, socket.AF_INET),
                                            ("6", "2001:db8::76", SERVICE6, socket.AF_INET6)):
            query = self.host_question(record, family)
            for q in (query, query + b"\0" * 11):
                marker, reply = answer(q)
                self.assertEqual(marker, (record, "host" + family))
                self.assertTrue(reply.endswith(socket.inet_pton(af, direct)))
                self.assertTrue(dns_answer(q).endswith(socket.inet_pton(af, exit_ip)))
            for bad in (query.replace(b"app", b"aaa"), query.replace(b"ks-", b"ks_"),
                        query[:-4] + b"\0\x0f\0\1", query[:-1] + b"\2"):
                self.assertEqual(answer(bad), ("unexpected", None))
            for length in range(len(query)):
                self.assertIsNone(answer(query[:length])[1])

    def exercise(self, *, leak=None, wrong=None, skip=None, repeat=False, broken=False,
                 lockdown=False, doze=False, upgrade=False, stop_result=("none", "denied", "unreachable"),
                 stop_queries=(), changed=False, backup=False, lookup=False, host_leak=None,
                 host_families="46", host_change=None, host_missing=None, host_crash=None):
        control = DnsControls(lockdown=lockdown, doze=doze, upgrade=upgrade, backup=backup, lookup=lookup)
        control.threads = [Mock(), Mock()]
        if broken:
            control.threads[0].is_alive.return_value = False
        guest = Mock(app=APP)
        def shell(*args):
            if args == ("pidof", APP):
                raise subprocess.CalledProcessError(1, "pidof", output="")
            return {"always_on_vpn_app": APP, "always_on_vpn_lockdown": "1"}[args[-1]]
        guest.shell.side_effect = shell
        for index, stage in enumerate(control.stages):
            direct = stage in ("before", "after")
            routed = not direct and stage != "forced-stop"
            guest.tunnel_routes.return_value = (routed, routed)
            record = f"{0 if repeat else index:012x}"
            guest.probe_start.return_value = record

            def probe(key, expected, timeout):
                self.assertEqual(key, record)
                guest.probe_start.assert_called_with("dns-path-host" if lookup else "dns-path")
                host = []
                if lookup:
                    label = "wifi" if direct else stop_result[0] if stage == "forced-stop" else "vpn"
                    question = ("direct" if direct else "exit") + host_families
                    if stage in ("forced-stop", "gateway-down", "wake-offline"):
                        question = "unresolved"
                    if direct and host_missing != stage:
                        for family in host_families:
                            control.receive(self.host_question(record, family))
                    if stage == host_leak:
                        for family in host_families:
                            control.receive(self.host_question(record, family))
                    if stage == host_crash:
                        raise RuntimeError("Timed out waiting for host lookup")
                    if host_change and host_change[0] == stage:
                        label, question = host_change[1:]
                    host = [f"DNS HOST {label} {question}"]
                if direct and stage != skip:
                    control.receive(self.question(record, "4"))
                    control.receive(self.question(record, "6"))
                if stage == leak:
                    # Even if the response is lost, receipt at the direct listener fails the test.
                    control.receive(self.question(record, "6"))
                if stage == "forced-stop":
                    for family in stop_queries:
                        control.receive(self.question(record, family))
                    if changed:
                        guest.tunnel_routes.return_value = (True, True)
                    network, v4, v6 = stop_result
                    if wrong == stage:
                        v6 = "direct"
                    return [f"DNS PATH {network} A {v4}", f"DNS PATH {network} AAAA {v6}", *host, expected]
                result = "direct" if direct else "timeout" if stage in ("gateway-down", "wake-offline") else "exit"
                label = "wifi" if direct else "vpn"
                return [f"DNS PATH {label} A {result}", f"DNS PATH {label} AAAA " +
                        ("invalid" if stage == wrong else result), *host, expected]

            guest.probe_result.side_effect = probe
            control.check(guest, stage)
        control.__exit__(None, None, None)
        return control

    @patch("builtins.print")
    def test_standard_lookup_requires_typed_controls_and_the_same_network(self, log):
        for scenario, phases in (("setup", LOCKDOWN_STAGES), ("backup", BACKUP_STAGES)):
            for families in ("4", "6", "46"):
                log.reset_mock()
                control = self.exercise(lookup=True, lockdown=scenario == "setup", backup=scenario == "backup",
                                        host_families=families)
                self.assertEqual(sum(control.received.values()), 4 + len(families) * 2)
                rows = [call.args[0].encode() for call in log.call_args_list]
                results = host_lookup_summary(b"\n".join(rows), scenario)
                self.assertEqual(list(results), list(phases))
                self.assertEqual(results["before"], "direct" + families)
                self.assertEqual(results["active"], "exit" + families)
                self.assertEqual(results["gateway-down"], "unresolved")
                self.assertEqual(results["reboot"], "exit" + families)
                if scenario == "setup":
                    self.assertEqual(results["forced-stop"], "unresolved")
                else:
                    self.assertEqual(results["restarted"], "exit" + families)
                for i, row in enumerate(rows):
                    if row.startswith(b"KNP:dns-stop:"):
                        continue
                    for sub in ([], [row, row], [row + b"-private"]):
                        with self.assertRaises(RuntimeError):
                            host_lookup_summary(b"\n".join(rows[:i] + sub + rows[i + 1:]), scenario)
                for extra in (b"stopped-host-dns:AAAA", b"stopped-direct-dns:A", b"host-lookup:active:exit6"):
                    with self.assertRaises(RuntimeError):
                        host_lookup_summary(b"\n".join(rows + [b"KNP:" + extra]), scenario)
        for phase in LOCKDOWN_STAGES:
            with self.subTest(phase=phase), self.assertRaisesRegex(RuntimeError, "Unexpected direct"):
                self.exercise(lockdown=True, lookup=True, host_leak=phase)
        for phase in ("before", "after"):
            with self.assertRaisesRegex(RuntimeError, "Unexpected direct"):
                self.exercise(lookup=True, host_missing=phase)
        for wrong in (("active", "wifi", "exit4"), ("active", "vpn", "direct4"), ("before", "wifi", "direct64"),
                      ("forced-stop", "none", "direct6"), ("forced-stop", "wifi", "unresolved"),
                      ("reboot", "vpn", "unresolved"), ("gateway-down", "vpn", "exit6")):
            with self.assertRaisesRegex(RuntimeError, "host lookup"):
                self.exercise(lockdown=True, lookup=True, host_change=wrong)
        log.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Unexpected direct"):
            self.exercise(lockdown=True, lookup=True, host_leak="forced-stop", host_crash="forced-stop")
        log.assert_called_with("KNP:stopped-host-dns:A+AAAA", flush=True)

    @patch("builtins.print")
    def test_every_checked_stage_requires_fresh_queries_and_an_independent_observer(self, log):
        control = self.exercise()
        self.assertEqual(sum(control.received.values()), 4)
        self.assertEqual(log.call_count, 5)
        for stage in DNS_STAGES:
            for defect in ("leak", "wrong"):
                with self.subTest(stage=stage, defect=defect), self.assertRaises(RuntimeError):
                    self.exercise(**{defect: stage})
        for option in (dict(skip="before"), dict(skip="after"), dict(repeat=True), dict(broken=True)):
            with self.assertRaises(RuntimeError):
                self.exercise(**option)
        with self.assertRaises(RuntimeError):
            DnsControls().__exit__(None, None, None)

    def test_stopped_process_requires_exact_shell_status_and_retained_lockdown(self):
        guest = Mock(app=APP)
        for selected, state, reply, expected in (
                (APP, "1", subprocess.CalledProcessError(1, "pidof", output=""), True),
                (APP, "0", "", False), ("null", "1", "", False), (APP, "1", "7192", False),
                (APP, "1", "", False), (APP, "1", subprocess.CalledProcessError(1, "pidof", output="error"), False),
                (APP, "1", subprocess.CalledProcessError(127, "pidof", output=""), False)):
            guest.shell.side_effect = [selected, state, reply]
            self.assertEqual(stopped_and_blocked(guest), expected)

    @patch("builtins.print")
    def test_no_unobserved_dns_queries_during_force_stop_reboot_or_doze(self, log):
        with self.assertRaises(ValueError):
            DnsControls(lockdown=True, doze=True)
        for name, stages in (("lockdown", LOCKDOWN_STAGES), ("doze", WAKE_STAGES), ("backup", BACKUP_STAGES)):
            controls = self.exercise(**{name: True})
            self.assertEqual(controls.stage, len(stages))
            self.assertEqual(sum(controls.received.values()), 4)
            for stage in stages:
                for defect in ("leak", "wrong"):
                    with self.subTest(stage=stage, defect=defect), self.assertRaises(RuntimeError):
                        self.exercise(**{defect: stage, name: True})
        self.exercise(lockdown=True, stop_result=("wifi", "timeout", "unreachable"))
        for result in (("vpn", "timeout", "timeout"), ("none", "direct", "denied"),
                       ("wifi", "timeout", "exit"), ("none", "invalid", "unreachable")):
            with self.assertRaises(RuntimeError):
                self.exercise(lockdown=True, stop_result=result)

    @patch("builtins.print")
    def test_upgrade_keeps_listeners_running_across_both_approved_sessions(self, log):
        control = self.exercise(upgrade=True)
        self.assertEqual(control.stages, ("before", "active", "after", *DNS_STAGES))
        self.assertEqual(len(control.used), 8)
        self.assertEqual(sum(control.received.values()), 8)
        for name in ("lockdown", "doze"):
            with self.assertRaises(ValueError):
                DnsControls(upgrade=True, **{name: True})
        for fault in ({"repeat": True}, {"leak": "active"}, {"skip": "after"}, {"wrong": "recovered"}):
            with self.assertRaises(RuntimeError):
                self.exercise(upgrade=True, **fault)

    @patch("builtins.print")
    @patch("emulator_handover.select_radio")
    def test_backup_probe_checks_dns_before_disabling_lockdown_and_after_restoring_wifi(self, radio, log):
        for backup in (False, True):
            guest = Mock(app=APP)
            fixture = Mock(direct_connections=[object()], direct_bytes=[b"\x0b"])
            seen = []
            guest.lockdown.side_effect = lambda enable, **_: seen.append("on" if enable else "off")
            guest.shell.return_value = "1234"
            guest.reboot.side_effect = lambda: seen.append("reboot")
            radio.side_effect = lambda _, name: seen.append(name)
            dns, controls = Mock(), Mock()
            dns.check.side_effect = lambda _, name: seen.append("dns-" + name)
            controls.check.side_effect = lambda _, name: seen.append("sockets-" + name)
            Emulator.verify_lockdown(guest, fixture, True, controls, **{"backup_dns" if backup else "dns": dns})
            self.assertEqual(seen, ["on", "sockets-forced-stop",
                                    *(["sockets-restarted", "dns-restarted"] if backup else ["dns-forced-stop"]),
                                    "Offline", "reboot", "Wifi", "sockets-reboot", "dns-reboot", "off"])
            guest.shell.assert_any_call("am", "force-stop", APP)
            guest.reboot.reset_mock()
            dns.check.side_effect = RuntimeError("Unexpected direct Android DNS traffic")
            with self.assertRaisesRegex(RuntimeError, "Unexpected direct Android DNS traffic"):
                Emulator.verify_lockdown(guest, fixture, True, controls, **{"backup_dns" if backup else "dns": dns})
            guest.reboot.assert_not_called()
            self.assertEqual(seen.count("off"), 1)

    @patch("builtins.print")
    def test_restart_dns_needs_lockdown_on_both_sides_of_the_lookup(self, log):
        for conditions in ([False], [True, False]):
            with patch("emulator_dns.agrees_with_android", side_effect=conditions) as policy:
                with self.assertRaisesRegex(RuntimeError, "Expected Android lockdown on restart"):
                    self.exercise(backup=True, lookup=True)
                self.assertEqual(policy.call_count, len(conditions))
                self.assertEqual(policy.call_args.args[1], "blocked")
        for defect in ({"host_change": ("restarted", "wifi", "exit46")},
                       {"host_change": ("restarted", "vpn", "direct46")},
                       {"host_leak": "restarted"}, {"wrong": "restarted"}):
            with self.subTest(defect=defect), self.assertRaises(RuntimeError):
                self.exercise(backup=True, lookup=True, **defect)

    def test_backup_dns_options_preserve_the_setup_gate(self):
        from emulator_internet import main
        fixed = ["emulator_internet.py", "--serial", "unused", "--apk", "unused",
                 "--binary", "unused", "--evidence", "unused"]
        checks = scenario_checks("backup", False)
        for flags in [checks, scenario_checks("setup", False),
                      *(checks + [other] for other in ("--check-dns-paths", "--check-vpn-protection",
                                                        "--check-doze-outage", "--focus-lockdown")),
                      *([f for f in checks if f != omit] for omit in ("--check-backup-contact", "--check-backup",
                                                                      "--check-direct-families", "--offline-boot",
                                                                      "--check-lockdown"))]:
            with (self.subTest(flags=flags), patch.object(sys, "argv", fixed + flags),
                  patch.object(sys, "stderr", io.StringIO()) as err,
                  patch.object(subprocess, "check_output", return_value=b"default") as route,
                  self.assertRaises(SystemExit) as refused):
                main()
            self.assertEqual(refused.exception.code, 2)
            valid = flags in (checks, scenario_checks("setup", False))
            self.assertEqual(route.call_count, 2 if valid else 0)
            self.assertEqual("isolated host network namespace" in err.getvalue(), valid)
        output = (b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:paths:recovered\nRuntimeError: "
                  b"Expected Android lockdown without a VPN process during socket controls")
        self.assertEqual(failure_hint(output), "Unconfirmed Android force-stop or lockdown during direct socket controls")

    def test_backup_recovery_has_its_own_complete_timeline_and_cannot_replace_lockdown(self):
        setup = scenario_checks("setup", False)
        backup = scenario_checks("backup", False)
        for checks in (setup, backup):
            for flag in ("--check-direct-families", "--check-lockdown", "--offline-boot", "--check-revoke"):
                self.assertIn(flag, checks)
        self.assertIn("--check-dns-paths", setup)
        self.assertNotIn("--check-backup-dns", setup)
        self.assertIn("--check-backup-dns", backup)
        self.assertNotIn("--check-dns-paths", backup)
        for option in ("lockdown", "doze", "upgrade"):
            with self.assertRaises(ValueError):
                DnsControls(backup=True, **{option: True})
        rows = [b"KNP:paths:before", b"KNP:dns:before", b"KNP:phase:backup-invitation",
                b"KNP:paths:active", b"KNP:dns:active", b"KNP:phase:gateway-loss", b"KNP:paths:gateway-down",
                b"KNP:dns:gateway-down", b"KNP:paths:recovered", b"KNP:dns:recovered", b"KNP:phase:lockdown",
                b"KNP:paths:forced-stop", b"KNP:paths:restarted", b"KNP:dns:restarted",
                b"Always-on VPN armed after offline boot; restored the fixture Wi-Fi underlay",
                b"KNP:paths:reboot", b"KNP:dns:reboot", b"KNP:phase:disconnect", b"KNP:paths:after",
                b"KNP:dns:after", b"KNP:phase:revoke"]
        expected = ["before", "active", "gateway-down", "recovered", "restarted", "reboot", "after"]
        output = b"private\n" + b"\n".join(rows)
        self.assertEqual(backup_dns_summary(output), expected)
        with self.assertRaises(RuntimeError):
            protection_summary(output)
        for index, row in enumerate(rows):
            for invalid in (rows[:index] + rows[index + 1:], rows[:index] + [row] + rows[index:],
                            rows[:index] + rows[index + 1:] + [row]):
                if invalid != rows:
                    with self.subTest(row=row), self.assertRaises(RuntimeError):
                        backup_dns_summary(b"\n".join(invalid))
        for extra in (b"KNP:dns:forced-stop", b"KNP:stopped-direct-dns:A+AAAA", b"KNP:dns-stop:none:denied:denied"):
            with self.assertRaises(RuntimeError):
                backup_dns_summary(output + b"\n" + extra)

    def test_dns_hint_reports_only_an_allowlisted_stage(self):
        prefix = (b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:paths:gateway-down\nKNP:paths:private\n")
        output = prefix + b"RuntimeError: Unexpected direct Android DNS traffic\nprivate DNS name"
        self.assertEqual(failure_hint(output), "Unexpected direct Android DNS traffic at gateway-down")
        for stage in ("forced-stop", "wake-offline", "restarted", "reboot"):
            self.assertEqual(failure_hint(output.replace(b"gateway-down", stage.encode())),
                             "Unexpected direct Android DNS traffic at " + stage)

    @patch("builtins.print")
    def test_stopped_listener_evidence_records_query_types_and_still_fails(self, log):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:paths:forced-stop\n"
        reason = "Unexpected direct Android DNS traffic"
        for types, label in (("4", "A"), ("6", "AAAA"), ("646", "A+AAAA")):
            log.reset_mock()
            with self.assertRaisesRegex(RuntimeError, reason):
                self.exercise(lockdown=True, stop_queries=types)
            marker = "KNP:stopped-direct-dns:" + label
            log.assert_called_with(marker, flush=True)
            output = prefix + marker.encode() + b"\nRuntimeError: " + reason.encode()
            self.assertEqual(failure_hint(output), f"{reason} at forced-stop ({label})")
            hidden = output.replace(marker.encode(), b"KNP:stopped-direct-dns:private")
            self.assertEqual(failure_hint(hidden), reason + " at forced-stop")
        log.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "VPN routes changed"):
            self.exercise(lockdown=True, stop_queries="46", changed=True)
        self.assertFalse(any("stopped-direct-dns" in call.args[0] for call in log.call_args_list))

    def test_stopped_app_result_is_separate_from_listener_queries(self):
        start = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:paths:forced-stop\n"
        reason = "Unexpected direct Android DNS traffic"
        end = b"PASS DNS paths\nKNP:stopped-direct-dns:A+AAAA\nRuntimeError: " + reason.encode()
        observed = reason + " at forced-stop (A+AAAA)"
        for link, a, aaaa in (("none", "direct", "direct"), ("wifi", "timeout", "direct"),
                              ("none", "unreachable", "denied")):
            rows = f"DNS PATH {link} A {a}\nDNS PATH {link} AAAA {aaaa}\n".encode()
            self.assertEqual(failure_hint(start + rows + end),
                             observed + f" · app network={link} A={a} AAAA={aaaa}")
        rows = b"DNS PATH none A direct\nDNS PATH none AAAA direct\n"
        earlier = rows + b"PASS DNS paths\n"
        for malformed in (rows.replace(b"none A ", b"vpn A "), rows.replace(b"none A ", b"wifi A "),
                          rows.replace(b"direct", b"private-value"), rows.replace(b"AAAA", b"A"),
                          earlier + rows, rows + b"private-value\n", rows * 2, b""):
            self.assertEqual(failure_hint(earlier + start + malformed + end), observed)
        self.assertEqual(failure_hint(start + rows + end.replace(b"PASS DNS paths", b"FAIL")), observed)
        self.assertEqual(failure_hint(start + rows + end.replace(b"A+AAAA", b"A")),
                         reason + " at forced-stop (A)")


    def test_stopped_standard_lookup_listener_and_app_remain_separate_and_private(self):
        start = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:paths:forced-stop\n"
        reason = b"RuntimeError: Unexpected direct Android DNS traffic"
        rows = b"DNS PATH none A direct\nDNS PATH none AAAA direct\nDNS HOST none unresolved\nPASS DNS paths\n"
        markers = b"KNP:stopped-direct-dns:A+AAAA\nKNP:stopped-host-dns:none\n"
        complete = start + rows + markers + reason
        self.assertIn("host queries=none · app network=none A=direct AAAA=direct host=unresolved", failure_hint(complete))
        both = complete.replace(b"host-dns:none", b"host-dns:A+AAAA").replace(b"unresolved", b"direct46")
        self.assertIn("host queries=A+AAAA · app network=none A=direct AAAA=direct host=direct46", failure_hint(both))
        host_only = (start + rows.replace(b" direct", b" denied") + b"KNP:stopped-host-dns:AAAA\n" + reason)
        self.assertIn("host queries=AAAA · app network=none A=denied AAAA=denied host=unresolved",
                      failure_hint(host_only))
        for bad in (both.replace(b"HOST none", b"HOST wifi"), both.replace(b"direct46", b"private"),
                    both.replace(b"host-dns:A+AAAA", b"host-dns:A"), both.replace(b"host-dns:A", b"host-dns:private"),
                    both.replace(b"DNS HOST", b"DNS HOST none unresolved\nDNS HOST"),
                    complete.replace(markers, markers * 2)):
            self.assertNotIn("app network", failure_hint(bad))
            self.assertNotIn("private", failure_hint(bad))


class ExitRetryTests(unittest.TestCase):
    def test_guard_diagnostics_expose_only_fixed_failure_categories(self):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: "
        first = "GUARD pairs=5 peak_gap_ms=104"
        for rows, reason in [
                (["FAIL guard unavailable"], "unavailable"),
                (["FAIL guard callback"], "callback"),
                ([first, "FAIL guard changed"], "changed"),
                ([first, "FAIL guard send4"], "send4"),
                ([first, "FAIL guard send6"], "send6"),
                ([first, "FAIL guard expired"], "expired"),
                ([first, "FAIL guard service"], "service"),
                ([first, first], "sequence"),
                (["GUARD pairs=5 peak_gap_ms=5001"], "gap"),
                ([first, "FAIL guard changed private"], "record"),
                (["FAIL request private"], "record")]:
            with self.subTest(reason=reason), self.assertRaises(RuntimeError) as failed:
                guard_progress(rows)
            expected = f"Incomplete Android VPN guard observation ({reason})"
            self.assertEqual(str(failed.exception), expected)
            self.assertEqual(failure_hint(prefix + expected.encode()), expected)
        for detail in ("private", "callback private", "gap) private", "send5"):
            output = prefix + f"Incomplete Android VPN guard observation ({detail})".encode()
            self.assertEqual(failure_hint(output), "Incomplete Android VPN guard observation")

    def test_replacement_provider_shutdown_observes_tables_without_following_a_removed_interface(self):
        from emulator_existing_vpn import fixture_routes_removed
        guest = Mock()
        def table(*args):
            self.assertIn(args, [("ip", "-" + family, "route", "show", "table", "all")
                                 for family in ("4", "6")])
            return routes[args[1]]
        guest.shell.side_effect = table
        routes = {"-4": "10.77.42.2 dev tun0 scope link", "-6": ""}
        self.assertFalse(fixture_routes_removed(guest))
        routes.update({"-4": "default via 10.0.2.2 dev wlan0", "-6": "local fd42::2 dev tun17"})
        self.assertFalse(fixture_routes_removed(guest))
        routes["-6"] = "default via fe80::1 dev wlan0"
        self.assertTrue(fixture_routes_removed(guest))
        guest.shell.side_effect = subprocess.CalledProcessError(1, ["ip"])
        with self.assertRaises(subprocess.CalledProcessError):
            fixture_routes_removed(guest)

    def test_guard_requires_continuous_bounded_dual_stack_sends(self):
        first = "GUARD pairs=5 peak_gap_ms=103"
        second = "GUARD pairs=10 peak_gap_ms=119"
        self.assertEqual(guard_progress([]), (0, 0))
        self.assertEqual(guard_progress([first, second]), (10, 119))
        for rows in ([second], [first, first], [first, "FAIL network"], [first + " private"],
                     [first, second.replace("119", "102")], [first.replace("103", "0")],
                     [first.replace("103", "5001")], [first.replace("5 ", "05 ")],
                     [f"GUARD pairs={i * 5} peak_gap_ms=102" for i in range(1, 241)]):
            with self.assertRaises(RuntimeError):
                guard_progress(rows)

    def test_requires_one_new_worker_and_subsequent_live_authentication(self):
        auth = (4, "authenticated", "")
        lost = (4, "authenticated-path-lost", "")
        request = (4, "exit-restart-requested", "")
        started = (4, "exit-worker-started", "")
        trace = [auth, lost, request, started]
        for index in range(len(trace)):
            self.assertFalse(worker_restarted(trace[:index], 4))
        self.assertTrue(worker_restarted(trace, 4))
        self.assertFalse(worker_restarted(trace, 4, recovered=True))
        self.assertFalse(worker_restarted(trace + [auth, lost], 4, recovered=True))
        self.assertTrue(worker_restarted(trace + [(4, "dial", ""), auth], 4, recovered=True))
        with self.assertRaises(RuntimeError):
            worker_restarted(trace + [auth], 4)
        for rows in ([request, request], [started], [request, (4, "exit-worker-failed", "")],
                     [(3, request[1], ""), started], trace + [request], trace + [(5, "authenticated", "")],
                     trace + [(4, "underlay-Unknown", ""), auth]):
            with self.assertRaises(RuntimeError):
                worker_restarted(rows, 4, recovered=True)

    def test_ordered_receipt_separates_manual_retry_and_automatic_recovery(self):
        options = scenario_checks("languages", False)
        self.assertTrue({"--check-exit-retry", "--check-battery-saver", "--check-session-modes",
                         "--check-direct-families"}.issubset(options))
        lines = [b"KNP:battery:normal-economy-normal", b"KNP:phase:retry-cancel", b"KNP:phase:retry-outage",
                 b"KNP:phase:retry-guard", b"KNP:retry:guard:25:30:40:130", b"KNP:phase:retry-restore",
                 b"KNP:retry:restored", b"KNP:phase:applications", b"KNP:phase:gateway-loss"]
        good = b"\n".join(lines)
        self.assertEqual(observations(b"\n".join(lines[:5]))["last_phase"], "retry-guard")
        self.assertEqual(retry_summary(good + b"\nprivate row"), dict(
            pairs_before=25, pairs_at_restart=30, pairs_after=40, peak_gap_ms=130, restored_mode="Low Latency"))
        for i in range(len(lines)):
            for invalid in (lines[:i] + lines[i+1:], lines[:i] + lines[i:] + [lines[i]],
                            lines[i+1:] + lines[i:i+1] + lines[:i]):
                with self.assertRaises(RuntimeError):
                    retry_summary(b"\n".join(invalid))
        for bad in (b"0:30:40:100", b"35:30:40:100", b"25:30:35:101", b"25:30:41:100",
                    b"25:30:1200:98", b"25:30:45:5001", b"25:30:45:1", b"05:10:25:130",
                    b"25:30:40:130:1", b"25:30:40:130 private"):
            with self.assertRaises(RuntimeError):
                retry_summary(good.replace(b"25:30:40:130", bad))


class BatterySaverTests(unittest.TestCase):
    battery = ("Current Battery Service state:\n  AC powered: true\n  USB powered: false\n"
               "  Wireless powered: false\n  Dock powered: false\n  level: 100\n")

    @staticmethod
    def report(powered, enabled):
        saving = str(enabled).lower()
        return (f"  mIsPowered=false\nBattery saver state machine:\n  Enabled={saving}\n"
                f"    full={saving}\n    adaptive=false\n  mBootCompleted=true\n"
                "  mSettingsLoaded=true\n  mBatteryStatusSet=true\n"
                f"  mIsPowered={str(powered).lower()}\n  mSettingBatterySaverEnabled={saving}\n"
                "Other section:\n  full=true")

    def test_rejects_stale_partial_ambiguous_or_adaptive_only_snapshots(self):
        active = self.report(False, True)
        self.assertTrue(power_state(active, powered=False, enabled=True))
        self.assertTrue(power_state(self.report(True, False), powered=True, enabled=False))
        for bad in (active + active, active.replace("full=true", "full=false", 1),
                    active.replace("adaptive=false", "adaptive=true (advertise=true)"),
                    active.replace("mBatteryStatusSet=true", ""), active.replace("Enabled=true", "Enabled=true!"),
                    active.replace("full=true", "full=true\n  full=true"), self.report(True, True)):
            self.assertFalse(power_state(bad, powered=False, enabled=True))
        self.assertEqual(battery_source(self.battery)["AC"], "true")
        for bad in (self.battery + self.battery, self.battery.replace("true", "false"),
                    self.battery + "  (UPDATES STOPPED)", self.battery.replace("Wireless", "Unknown")):
            self.assertIsNone(battery_source(bad))

    def guest(self, *, qemu=True, supplied=True, refuse=False, lose_power=False):
        guest = Mock(app=APP)
        guest.powered, guest.saver = supplied, False
        mutations = []
        def shell(*args):
            if args == ("getprop", "ro.kernel.qemu"):
                return "1" if qemu else "0"
            if args == ("getconf", "PAGESIZE"):
                return "4096"
            if args == ("dumpsys", "power"):
                return self.report(guest.powered, guest.saver)
            if args == ("dumpsys", "battery"):
                return self.battery if guest.powered else self.battery + "  (UPDATES STOPPED)"
            mutations.append(args[-1])
            if args == ("dumpsys", "battery", "unplug"):
                guest.powered = False
            elif args == ("dumpsys", "battery", "reset"):
                guest.powered = not lose_power
            elif args[:-1] == ("cmd", "power", "set-mode"):
                guest.saver = args[-1] == "1" and not refuse
            else:
                self.fail("Unexpected shell command")
        guest.shell.side_effect = shell
        return guest, mutations

    @staticmethod
    def one_try(predicate, reason, _):
        if not predicate():
            raise RuntimeError(reason)

    def test_never_changes_physical_or_already_overridden_battery(self):
        for options in (dict(qemu=False), dict(supplied=False)):
            guest, changes = self.guest(**options)
            with self.assertRaises(RuntimeError), battery_saver(guest):
                self.fail("unexpected battery override")
            self.assertEqual(changes, [])

    def test_cleanup_on_declined_mode_failed_probe_and_failed_restore(self):
        for options, message in ((dict(refuse=True), "did not enter"), ({}, "probe"),
                                 (dict(lose_power=True), "not restored")):
            guest, changes = self.guest(**options)
            with patch("emulator_saver.wait", self.one_try), self.assertRaisesRegex(RuntimeError, message):
                with battery_saver(guest):
                    self.assertTrue(guest.saver)
                    if not options:
                        raise RuntimeError("probe")
            self.assertEqual(changes, ["unplug", "1", "0", "reset"])

    def test_both_transitions_need_the_original_vpn_and_live_traffic(self):
        for final_session in (1, 2):
            guest, changes = self.guest()
            guest.nodes.side_effect = lambda: [{"package": APP, "enabled": "true",
                "text": "Session mode · " + ("Economy\nBattery Saver" if guest.saver else "Normal")}]
            fixture = Mock(direct_port=15900, direct_bytes=[1], direct_connections=[1])
            with patch("emulator_saver.wait", self.one_try), patch("builtins.print") as output, \
                    patch("emulator_saver.vpn_session", side_effect=[1, 1, 1, final_session]), \
                    patch("emulator_saver.verify_mode") as mode:
                if final_session == 1:
                    check_battery_saver(guest, fixture)
                    output.assert_called_with("KNP:battery:normal-economy-normal", flush=True)
                else:
                    with self.assertRaisesRegex(RuntimeError, "VPN session restarted"):
                        check_battery_saver(guest, fixture)
                    output.assert_called_with("KNP:phase:battery-restore", flush=True)
                self.assertEqual([call.args[1] for call in mode.call_args_list], ["Normal", "Economy", "Normal"])
                self.assertEqual([call.args[0] for call in guest.probe.call_args_list], ["ready", "socket"] * 3)
                self.assertEqual(changes, ["unplug", "1", "0", "reset"])


class TileTests(unittest.TestCase):
    def test_diagnostic_contains_only_the_fixed_stage_and_public_frame(self):
        base = b'KNP:modem\nKNP:boot\nKNP:scenario\nFile "/private/'
        for filename, reason in (("tile", "Missing active Android mode tile"),
                                 ("resume", "Incomplete Android HTTPS range recovery")):
            frame = f'emulator_{filename}.py", line 23\nRuntimeError: {reason} private'
            self.assertEqual(failure_hint(base + frame.encode()), f"{reason} at emulator_{filename}.py line 23")

    def test_only_the_requested_package_and_tile_are_observed(self):
        self.assertIn("--check-mode-tile", scenario_checks("languages", False))
        preview = APP + ".preview"
        short = f"custom({APP}/.ModeTileService)"
        full = f"custom({preview}/{APP}.ModeTileService)"
        self.assertTrue(emulator_tile.installed("internet," + short + ",bt\n", APP))
        self.assertTrue(emulator_tile.installed(full, preview))
        self.assertFalse(emulator_tile.installed(short, preview))
        self.assertFalse(emulator_tile.installed(full, APP))
        self.assertFalse(emulator_tile.installed("custom(" + preview + "/.ModeTileService)", preview))
        with self.assertRaises(RuntimeError):
            emulator_tile.installed(short + "," + short, APP)

    def test_only_a_resumed_probe_and_one_secure_system_dialog_count(self):
        name = emulator_tile.PROBE + "/.VpnProbe"
        resumed = "    topResumedActivity=ActivityRecord{a70c u0 " + name + " t100}\n"
        self.assertTrue(emulator_tile.resumed(resumed))
        self.assertTrue(emulator_tile.resumed(resumed.replace("topResumedActivity=", "mResumedActivity: ")))
        for different in (resumed.replace("u0", "u1"), resumed.replace(name, name + "Fake"),
                          resumed.replace("topResumedActivity", "lastPausedActivity"),
                          resumed + resumed.replace(name, APP + "/.MainActivity")):
            self.assertFalse(emulator_tile.resumed(different))
        window = ("  Window #2 Window{ab u0 org.keystone.net}:\n"
                  "    mOwnerUid=10011 package=org.keystone.net appop=NONE\n"
                  "    mAttrs={(0,0)(fillxwrap) ty=QS_DIALOG\n"
                  "      fl=DIM_BEHIND SECURE SPLIT_TOUCH\n")
        self.assertEqual(emulator_tile.picker_window(window, APP), "secure")
        for broken in (window + window, window.replace(APP, APP + ".preview"), window.replace("SECURE", "INSECURE"),
                       window.replace("ty=QS_DIALOG", "ty=APPLICATION"), window.replace("SECURE", "")):
            self.assertNotEqual(emulator_tile.picker_window(broken, APP), "secure")

    def test_overlay_hiding_list_cannot_add_a_picker_or_supply_its_security_flags(self):
        # Android 15 WindowManagerService.dumpWindowsLocked() prints selected
        # windows again after the numbered RootWindowContainer traversal.
        desktop = ("  Window #7 Window{af u0 private}:\n"
                   "    mOwnerUid=10009 package=org.example appop=NONE\n"
                   "    mAttrs={(0,0)(fillxfill) ty=BASE_APPLICATION\n      fl=DIM_BEHIND}\n")
        tile = ("  Window #1 Window{be u0 private}:\n"
                "    mOwnerUid=10011 package=org.keystone.net appop=NONE\n"
                "    mAttrs={(0,0)(fillxwrap) ty=QS_DIALOG\n      fl=SECURE DIM_BEHIND}\n")
        repeated = "\n  Hiding System Alert Windows:\n" + tile.replace("Window #1 ", "#0 ")
        self.assertEqual(emulator_tile.picker_window(tile + desktop + repeated, APP), "secure")
        self.assertEqual(emulator_tile.picker_window(desktop + repeated, APP), "missing")
        self.assertEqual(emulator_tile.picker_window(tile.replace("SECURE", "") + repeated, APP), "unprotected")
        self.assertEqual(emulator_tile.picker_window(tile.replace("fl=", "pfl=") + repeated, APP), "unprotected")
        self.assertEqual(emulator_tile.picker_window(tile + tile + repeated, APP), "multiple")
        self.assertEqual(emulator_tile.picker_window(desktop + repeated + tile, APP), "secure")
        self.assertFalse(emulator_tile.picker_closed(tile + desktop + repeated, APP))
        self.assertEqual(emulator_tile.picker_window(tile.replace("      fl=", "  fl="), APP), "unprotected")
        for malformed in (tile.replace("mAttrs=", "other="), tile + "    mAttrs={ty=QS_DIALOG\n      fl=SECURE}\n"):
            with self.assertRaisesRegex(RuntimeError, "^Missing or ambiguous Android window attributes$"):
                emulator_tile.picker_window(malformed + repeated, APP)

    def test_tile_must_close_before_next_selection_and_never_ignores_multiple_windows(self):
        other = "  Window #1 Window{ab u0 private}:\n    mOwnerUid=10012 package=org.example\n"
        dialog = ("  Window #2 Window{ab u0 private}:\n"
                  "    mOwnerUid=10011 package=org.keystone.net appop=NONE\n"
                  "    mAttrs={(0,0)(fillxwrap) ty=QS_DIALOG\n      fl=SECURE DIM_BEHIND\n")
        self.assertFalse(emulator_tile.picker_closed(other + dialog, APP))
        self.assertTrue(emulator_tile.picker_closed(other, APP))
        for report in ("", "private", dialog + dialog, dialog.replace("SECURE", "INSECURE")):
            with self.assertRaises(RuntimeError) as exc:
                emulator_tile.picker_closed(report, APP)
            self.assertNotIn("private", str(exc.exception))
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\n" + b"KNP:phase:tile-dialog\n" * 2
        for state in ("multiple", "unprotected"):
            issue = "Android tile dialog after action (" + state + ")"
            self.assertEqual(failure_hint(prefix + b"RuntimeError: " + issue.encode()), issue + " on selection 2")

    def test_tile_open_failure_never_taps_or_discloses_a_window_title(self):
        window = ("  Window #2 Window{ab u0 private}:\n"
                  "    mOwnerUid=10011 package=org.keystone.net appop=NONE\n"
                  "    mAttrs={(0,0)(fillxwrap) ty=QS_DIALOG\n"
                  "      fl=DIM_BEHIND SECURE SPLIT_TOUCH\n")
        for state, report in (("missing", "private"), ("multiple", window + window),
                              ("unprotected", window.replace("SECURE", "INSECURE")), ("content", window)):
            guest = Mock(app=APP, label="Keystone")
            guest.nodes.return_value = [{"package": "com.android.systemui", "text": s} for s in ("Keystone", "Normal")]
            guest.shell.return_value = report
            with patch("emulator_tile.picker", side_effect=[{"Normal": {}}, None]), self.assertRaises(RuntimeError) as exc:
                emulator_tile.show_tile(guest, "component", "Normal")
            guest.tap.assert_not_called()
            message = str(exc.exception)
            self.assertEqual(message, f"Android tile dialog on opening ({state})")
            raw = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: " + message.encode()
            self.assertEqual(failure_hint(raw), message)
            self.assertNotIn("private", failure_hint(raw + b" private"))

    def test_tile_picker_checks_actual_xml_and_current_choice(self):
        guest = Mock(app=APP, label="Keystone")
        tree = [ET.Element("node", package=APP, text="Keystone · Until VPN disconnects")]
        for mode in ("Normal", "Economy", "Low Latency"):
            tree.append(ET.Element("node", {"package": APP, "text": mode, "enabled": "true",
                                           "class": "android.widget.CheckedTextView",
                                           "checked": str(mode == "Normal").lower()}))
        self.assertIs(emulator_tile.picker(tree, guest, "Normal")["Low Latency"], tree[-1])
        self.assertIsNone(emulator_tile.picker(tree, guest, "Economy"))
        self.assertIsNone(emulator_tile.picker(tree[:-1], guest, "Normal"))
        tree[-1].set("checked", "true")
        self.assertIsNone(emulator_tile.picker(tree, guest, "Normal"))

    def test_tile_still_requires_a_protected_window_and_identity_after_reading(self):
        window = ("  Window #2 Window{ab u0 org.keystone.net}:\n"
                  "    mOwnerUid=10011 package=org.keystone.net appop=NONE\n"
                  "    mAttrs={(0,0)(fillxwrap) ty=2035\n"
                  "      fl=DIM_BEHIND SECURE SPLIT_TOUCH\n")
        guest = Mock(app=APP)
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nRuntimeError: "
        options = {"Normal": object()}
        with patch("emulator_tile.picker", return_value=options) as pick:
            guest.shell.return_value = window
            self.assertIs(emulator_tile.after_reading(guest, "Normal"), options)
            pick.assert_called_once_with(guest.nodes.return_value, guest, "Normal")
            guest.shell.assert_called_once_with("dumpsys", "window", "windows")
            for state, report in (("missing", "private"), ("multiple", window + window),
                                  ("unprotected", window.replace("SECURE", "INSECURE")), ("content", window)):
                if state == "content":
                    pick.return_value = None
                guest.shell.return_value = report
                with self.assertRaisesRegex(RuntimeError, state) as exc:
                    emulator_tile.after_reading(guest, "Normal")
                message = str(exc.exception)
                self.assertEqual(failure_hint(prefix + message.encode()), message)
                self.assertNotIn("private", failure_hint(prefix + message.encode() + b" private"))
        self.assertNotIn("private", failure_hint(prefix + b"Android tile dialog after reading (private)"))

    def test_receipt_demands_one_continuous_socket_and_a_restored_tile_list(self):
        rows = ["tile-add", "tile-dialog", "Normal:2:4:14:0:35000", "tile-dialog",
                "Low Latency:8:11:17:0:110", "tile-dialog", "Economy:13:16:19:0:270",
                "tile-dialog", "Normal:20:23:4300:1:320", "removed"]
        lines = [(("KNP:phase:" if s.startswith("tile-") else "KNP:tile:") + s).encode() for s in rows]
        good = b"\n".join(lines)
        summary = emulator_tile.summary(good)
        self.assertEqual([item["mode"] for item in summary], ["Normal", "Low Latency", "Economy", "Normal"])
        self.assertEqual([item["after"] for item in summary], [4, 11, 16, 23])
        self.assertEqual([item["visible_ms"] for item in summary], [35000, 110, 270, 320])
        with self.assertRaises(RuntimeError):
            emulator_tile.summary(b"\n".join(lines[:5] + lines[7:]))
        for line in lines:
            for invalid in (b"", line + b" private", b"\n".join((line, line))):
                with self.assertRaises(RuntimeError):
                    emulator_tile.summary(good.replace(line, invalid, 1))
        for start, end in ((b":35000", b":34999"), (b":35000", b""), (b":35000", b":035000"),
                           (b"20:23", b"9:23"), (b"20:23", b"20:720"), (b"8:11", b"8:9"),
                           (b"4300:1", b"4300:0"), (b"17:0", b"13:0"),
                           (b"Low Latency", b"Economy"), (b"Economy", b"Normal"), (b"13:16", b"13:14"),
                           (b"2:4:14", b"1:4:14")):
            with self.assertRaises(RuntimeError):
                emulator_tile.summary(good.replace(start, end))


class LiveModeTests(unittest.TestCase):
    def test_background_control_keeps_close_separate_from_the_transfer(self):
        rows = ["HOLD opened before transition", "HOLD exchange 1 peak_ms=5 late=0",
                "HOLD exchange 2 peak_ms=6 late=0"]
        closed = "HOLD closed after 2 (SocketException) op=write cause=socket vpn=same"
        self.assertEqual(background_result(rows), (2, "open", "ok"))
        self.assertEqual(background_result(rows + [closed]), (2, "write", "socket"))
        timeout = "HOLD interrupted by read timeout after 2 op=read cause=timeout vpn=same"
        self.assertEqual(background_result(rows + [timeout]), (2, "read", "timeout"))
        for last in (closed, timeout):
            with self.assertRaisesRegex(RuntimeError, "continuous TCP"):
                progress(rows + [last])
            for invalid in (last + " private", last.replace("same", "absent"), last.replace("same", "changed"),
                            last.replace("after 2", "after 1"), last.replace("cause=", "cause=unknown"),
                            last.replace("after 2", "after 02")):
                with self.assertRaises(RuntimeError):
                    background_result(rows + [invalid])
        for bad in (rows[:1] + [closed], rows + [closed, closed], rows + [closed, rows[0]],
                    rows + ["HOLD echo mismatch"], rows + ["FAIL java.lang.IllegalStateException"]):
            with self.assertRaises(RuntimeError):
                background_result(bad)

    def test_hidden_probe_reopens_only_the_independent_socket_on_normal(self):
        rows = ["HOLD opened before transition", "HOLD exchange 1 peak_ms=5 late=0",
                "HOLD exchange 2 peak_ms=6 late=0"]
        for suffix, extra in (
            ("2:write:socket", ["HOLD closed after 2 (SocketException) op=write cause=socket vpn=same"]),
            ("4:open:ok", ["HOLD exchange 3 peak_ms=6 late=0", "HOLD exchange 4 peak_ms=6 late=0"]),
        ):
            guest = Mock()
            guest.probe_start.side_effect = ["old", "fresh"]
            guest.probe_rows.side_effect = [rows, rows, rows, rows + extra, rows + extra]
            with (patch("emulator_session.time.sleep") as delay,
                  patch("emulator_session.verify_mode") as mode, patch("builtins.print") as output):
                check_background(guest)
            mode.assert_called_once_with(guest, "Normal")
            delay.assert_called_once_with(12)
            self.assertEqual([call.args[0] for call in guest.probe_start.call_args_list], ["background", "ready"])
            guest.probe_start.assert_called_with("ready", reset=False)
            self.assertTrue(all(call.args == ("old",) for call in guest.probe_rows.call_args_list))
            output.assert_called_with("KNP:mode-control:2:2:" + suffix, flush=True)

    def test_only_uninterrupted_original_socket_exchanges_count(self):
        opening = "HOLD opened before transition"
        first = "HOLD exchange 1 peak_ms=230 late=0"
        second = "HOLD exchange 2 peak_ms=4000 late=1"
        self.assertEqual(progress([opening, first, second]), (2, 4000, 1))
        for rows in ([], [first, second], [opening, second], [opening, first, first],
                     [opening, first, "PASS exit ready"], [opening, first, "HOLD interrupted"],
                     [opening, first, "FAIL java.lang.AssertionError"],
                     [opening, first, "HOLD finished on original socket op=done cause=ok vpn=same"],
                     [opening, first, second.replace("4000", "12")], [opening, first, second.replace("1", "0")],
                     [opening, first, second.replace("late=1", "late=2")],
                     [opening, first, second, "HOLD exchange 3 peak_ms=5000 late=1"],
                     [opening, first.replace("late=0", "late=00")]):
            with self.assertRaisesRegex(RuntimeError, "continuous TCP"):
                progress(rows)

    def test_interrupted_session_always_fails_and_only_exposes_bounded_outcomes(self):
        prefix = b"KNP:modem\nKNP:boot\nKNP:scenario\nKNP:phase:session-switch\nRuntimeError: "
        rows = ["HOLD opened before transition", "HOLD exchange 1 peak_ms=240 late=0"]
        for terminal, reason in (
                ("HOLD closed after 1 (IOException) op=write cause=pipe vpn=same", "write pipe same"),
                ("HOLD interrupted by read timeout after 1 op=read cause=timeout vpn=absent", "read timeout absent"),
                ("HOLD default VPN changed", "vpn changed"), ("HOLD default VPN absent", "vpn absent"),
                ("HOLD echo mismatch", "mismatch"), ("FAIL java.lang.IllegalStateException", "state"),
                ("HOLD closed after 1 (PrivateType) op=read cause=private vpn=same", "unclassified"),
                ("HOLD default VPN absent private", "unclassified")):
            with self.subTest(reason=reason), self.assertRaises(RuntimeError) as raised:
                progress(rows + [terminal])
            hint = failure_hint(prefix + str(raised.exception).encode())
            self.assertTrue(hint.endswith(f"(replies=1, {reason})"), hint)
            self.assertNotIn("private", hint.lower())

    def test_live_mode_receipt_needs_two_new_exchanges_per_choice_and_a_real_reconnect(self):
        digest = b"KNP:probe-sha256:" + b"d" * 64
        first = b"KNP:live-mode:Low Latency:2:4:11:0"
        second = b"KNP:live-mode:Economy:7:10:4000:1"
        restored = b"KNP:live-mode:restored-normal"
        start = b"KNP:phase:session-start"
        switch = b"KNP:phase:session-switch"
        restore = b"KNP:phase:session-restore"
        control = b"KNP:mode-control:2:20:20:write:socket"
        background = b"KNP:phase:session-background"
        transfer = b"KNP:phase:session-transfer"
        good = b"\n".join([digest, b"private", start, background, control, transfer, switch, first,
                           switch, second, restore, restored])
        summary = session_summary(good)
        self.assertEqual(summary["background_normal"],
                         dict(before=2, hidden=20, after=20, operation="write", cause="socket"))
        uninterrupted = good.replace(b"20:20:write:socket", b"45:47:open:ok")
        self.assertEqual(session_summary(uninterrupted)["background_normal"]["after"], 47)
        self.assertEqual(summary["restored"], "Normal")
        self.assertEqual([r["exchanges_after"] for r in summary["changes"]], [4, 10])
        self.assertEqual(summary["probe_sha256"], "d" * 64)
        self.assertNotIn("private", json.dumps(summary))
        for bad in (good.replace(restored, b""), good + b"\n" + restored, good + b"\n" + digest,
                    good.replace(digest, b""), good.replace(b"2:4:", b"2:3:"), good.replace(b"7:10:", b"3:10:"),
                    good.replace(b"4000:1", b"4000:0"), good.replace(b"4000:1", b"2:0"),
                    good.replace(b"7:10:", b"7:720:"), good.replace(first, second), good.replace(first, b"x" + first),
                    good.replace(switch, b"", 1), good.replace(restore, switch), good.replace(start, restore),
                    good.replace(restore, b""), good.replace(b"7:10:", b"07:10:"),
                    good.replace(b"11:0", b"3800:1"), good.replace(digest + b"\n", b"") + b"\n" + digest,
                    good.replace(second, second + b" private"), good.replace(control, b""),
                    good.replace(transfer, b""), good.replace(background, transfer), good + b"\n" + control,
                    good.replace(b"20:20:", b"21:20:"), good.replace(b":write:", b":open:"),
                    good.replace(b":socket", b":ok"), good.replace(b":socket", b":private"),
                    uninterrupted.replace(b":47:", b":46:"), uninterrupted.replace(b":47:", b":720:")):
            with self.assertRaisesRegex(RuntimeError, "inconsistent live mode"):
                session_summary(bad)

    def test_selection_requires_protected_dialog_saved_selection_and_worker_status(self):
        guest = Emulator([])
        guest.click, guest.tap, guest.shell = Mock(), Mock(), Mock(return_value="window")
        title = {"text": "Until VPN disconnects", "package": APP}
        entries = [{"package": APP, "text": label, "class": "android.widget.CheckedTextView",
                    "checked": "true" if label == "Normal" else "false", "enabled": "true"}
                   for label in ("Normal", "Economy", "Low Latency")]
        current = [title, *entries]
        active = [{"package": APP, "text": "Session mode · Economy", "enabled": "true"}]
        def check(test, reason, _):
            if not test():
                raise RuntimeError(reason)
        with patch("emulator_session.wait", side_effect=check), \
                patch("emulator_session.check_secure_windows") as secure:
            for other in ([dict(title, package="android"), *entries], [title, *entries[::-1]],
                          [title, dict(entries[0], checked="false"), *entries[1:]],
                          [title, entries[0], dict(entries[1], enabled="false"), entries[2]]):
                guest.nodes = Mock(side_effect=[current, other])
                with self.assertRaisesRegex(RuntimeError, "mode dialog"):
                    select(guest, "Normal", "Economy")
                guest.tap.assert_not_called()
            guest.nodes = Mock(side_effect=[current, current, active])
            select(guest, "Normal", "Economy")
            guest.tap.assert_called_once_with(entries[1])
            secure.assert_called_with("window", APP, dialog=True)
            guest.nodes = Mock(side_effect=[current, current, [dict(active[0], enabled="false")]])
            with self.assertRaisesRegex(RuntimeError, "Worker did not confirm"):
                select(guest, "Normal", "Economy")


class LanguageTests(unittest.TestCase):
    @patch("emulator_language.session")
    @patch("builtins.print")
    def test_background_notice_requires_the_same_vpn_and_resumed_probe(self, log, observe):
        from emulator_language import ExitNotices
        guest = Mock(app=APP, label="Keystone")
        probe = "mResumedActivity: ActivityRecord{abc u0 org.keystone.net.probe/.VpnProbe t8}"
        hidden = probe.replace(".probe/.VpnProbe", "/.MainActivity")
        live = self.report()
        down = self.report(title="Keystone", state="Recovering · internet traffic blocked")
        observe.return_value = (9, 15)
        guest.shell.return_value = "4096"
        notices = ExitNotices(guest)

        def once(check, message, seconds):
            self.assertEqual(seconds, 30)
            if not check():
                raise RuntimeError(message)

        for phase, expected, stale in (("active", live, down), ("gateway-down", down, live),
                                       ("recovered", live, down)):
            with self.subTest(phase=phase), patch("emulator_language.wait", side_effect=once):
                log.reset_mock()
                guest.shell.side_effect = [probe, expected, probe]
                notices.check(guest, phase)
                log.assert_called_once_with("KNP:notice:" + phase, flush=True)
                log.reset_mock()
                for fault in ([probe, stale], [probe, expected, hidden], [hidden],
                              [probe, expected.replace("vis=PRIVATE", "vis=PUBLIC")]):
                    guest.shell.side_effect = fault
                    with self.assertRaises(RuntimeError):
                        notices.check(guest, phase)
                log.assert_not_called()
        for initial, final in (((8, 15), (9, 15)), ((9, 15), (9, 16))):
            observe.side_effect = [initial, final]
            guest.shell.side_effect = [probe, live, probe]
            with self.assertRaisesRegex(RuntimeError, "VPN changed during notification"):
                notices.check(guest, "active")
            log.assert_not_called()

    def test_notice_evidence_tracks_both_sides_of_gateway_loss(self):
        from emulator_regression import notice_summary
        rows = [b"KNP:paths:before", b"KNP:phase:applications", b"KNP:paths:active", b"KNP:notice:active",
                b"KNP:phase:gateway-loss", b"KNP:paths:gateway-down", b"KNP:notice:gateway-down",
                b"KNP:paths:recovered", b"KNP:notice:recovered", b"KNP:phase:disconnect", b"KNP:paths:after"]
        self.assertEqual(notice_summary(b"private\n" + b"\n".join(rows)), ["active", "gateway-down", "recovered"])
        for index, row in enumerate(rows):
            for bad in ([], [row, row], [row + b"-other"]):
                with self.assertRaises(RuntimeError):
                    notice_summary(b"\n".join(rows[:index] + bad + rows[index + 1:]))
        rows[6], rows[8] = rows[8], rows[6]
        with self.assertRaises(RuntimeError):
            notice_summary(b"\n".join(rows))

    @staticmethod
    def report(app=APP, state="Authenticated internet exit", title="Keystone · internet via exit",
               channel="Keystone tunnel"):
        return ("  Notification List:\n"
                f"    NotificationRecord(0x123: pkg={app} user=UserHandle{{0}} id=1 tag=null importance=2 "
                "key=0|example: Notification(channel=keystone vis=PRIVATE))\n"
                f"      opPkg={app}\n"
                f"                android.title=String ({title})\n"
                f"                android.text=String ({state})\n"
                f"      effectiveNotificationChannel=NotificationChannel{{mId='keystone', mName={channel}, "
                "mImportance=2}\n  \n")

    def test_only_the_current_private_service_record_in_the_correct_language_matches(self):
        def matches(text):
            return notification_matches(text, APP, "Keystone · internet via exit", "Authenticated internet exit",
                                        "Keystone tunnel")
        source = self.report()
        self.assertTrue(matches(source))
        old = self.report(state="Starting")
        self.assertFalse(matches(old + source.replace("Notification List:", "Enqueued Notification List:")))
        self.assertFalse(matches(source.replace("\n  \n", "\n") + source.partition("\n")[2]))
        for before, after in (("Notification List:", "Enqueued Notification List:"), ("vis=PRIVATE", "vis=PUBLIC"),
                              ("UserHandle{0}", "UserHandle{10}"), ("id=1 ", "id=12 "), ("id=1 ", "id=0 "),
                              ("mId='keystone'", "mId='other'"), ("mName=Keystone tunnel,", "mName=Keystone,"),
                              (APP, APP + ".preview"), ("internet via exit", "peer routes"),
                              ("Authenticated internet exit", "Recovering"), ("android.text=", "other=")):
            with self.subTest(field=before):
                self.assertFalse(matches(source.replace(before, after)))

    def test_session_requires_permission_one_interface_and_both_families(self):
        guest = Emulator([])
        guest.notification_permission = Mock(return_value=True)
        guest.tunnel_routes = Mock(return_value=(True, True))
        guest.shell = Mock(return_value="1: lo: <LOOPBACK>\n6: tun0: <UP>")
        with patch("emulator_language.process_sample", return_value=(("55", 100), {})):
            self.assertEqual(session(guest, 4096), ("6", ("55", 100)))
            guest.shell.assert_called_once_with("ip", "addr", "show")
            guest.shell.return_value = "1: lo: <LOOPBACK>\n    inet 127.0.0.1/8 scope host lo\n"
            with self.assertRaisesRegex(RuntimeError, "interface"):
                session(guest, 4096)
            guest.shell.return_value += "8: tun0: <POINTOPOINT,UP>\n    inet 10.77.0.2/32 scope global tun0"
            self.assertNotEqual(session(guest, 4096), ("6", ("55", 100)))
            guest.shell.return_value += "\n7: tun1: <UP>"
            with self.assertRaisesRegex(RuntimeError, "interface"):
                session(guest, 4096)
            guest.tunnel_routes.return_value = (True, False)
            with self.assertRaisesRegex(RuntimeError, "routes"):
                session(guest, 4096)
            guest.notification_permission.return_value = None
            with self.assertRaisesRegex(RuntimeError, "grant"):
                session(guest, 4096)

    def test_switch_requires_a_real_localized_ui_channel_and_session_continuity(self):
        def exercise(changed):
            guest = Emulator([])
            guest.start_app, guest.click, guest.ready = Mock(), Mock(), Mock()
            guest.device_id = Mock(return_value="a" * 64)
            language = "en-US"

            def shell(*args):
                nonlocal language
                if args == ("getconf", "PAGESIZE"):
                    return "4096"
                if args[:3] == ("cmd", "locale", "set-app-locales"):
                    self.assertEqual(args[3:-1], (APP, "--user", "0", "--locales"))
                    language = args[-1]
                    return ""
                if args[:3] == ("cmd", "locale", "get-app-locales"):
                    return f"Locales for {APP} for user 0 are [{language}]"
                if args == ("dumpsys", "window", "windows"):
                    return "test-window"
                self.assertEqual(args, ("dumpsys", "notification", "--noredact", "--package", APP))
                if language == "en-US":
                    return self.report()
                self.assertEqual(language, "ru-RU")
                return self.report(state="Выход подтверждён", title="Keystone · интернет через выход",
                                   channel="Туннель Keystone")

            def nodes():
                button, state = (("Disconnect", "Authenticated internet exit") if language == "en-US"
                                 else ("Отключиться", "Выход подтверждён"))
                return [{"package": APP, "text": state},
                        {"package": APP, "text": button, "enabled": "true", "clickable": "true"}]

            guest.shell, guest.nodes = shell, nodes
            snapshot = ("6", ("55", 100))
            with patch("emulator_language.session", side_effect=[snapshot, snapshot, changed, snapshot, snapshot]), \
                    patch("emulator_language.check_secure_windows") as windows, \
                    patch("emulator_language.wait", side_effect=lambda test, *args: self.assertTrue(test())), \
                    patch("builtins.print") as output:
                check_languages(guest, "a" * 64)
                self.assertEqual(windows.call_count, 3)
                self.assertEqual(language, "en-US")
                guest.ready.assert_called_once()
                output.assert_called_with("KNP:languages:en-ru-en", flush=True)

        exercise(("6", ("55", 100)))
        for changed in (("7", ("55", 100)), ("6", ("55", 120))):
            with self.assertRaisesRegex(RuntimeError, "session restarted"):
                exercise(changed)


class DisconnectReviewTests(unittest.TestCase):
    def setUp(self):
        self.title = dict(package=APP, text="Disconnect internet VPN?")
        self.warning = {"package": APP, "resource-id": "android:id/message",
                        "text": "Apps and DNS queries may immediately use the network outside Keystone. "
                                "Pause sensitive transfers first."}
        self.confirm = {"package": APP, "resource-id": "android:id/button1", "text": "DISCONNECT VPN", "enabled": "true"}
        self.cancel = {**self.confirm, "resource-id": "android:id/button2", "text": "Cancel"}
        self.dialog = [self.title, self.warning, self.confirm, self.cancel]
        self.home = [dict(package=APP, text="Disconnect", enabled="true")]

    def test_dialog_requires_exact_message_package_and_both_enabled_actions(self):
        from emulator_profile import disconnect_dialog
        self.assertEqual(disconnect_dialog(self.dialog, APP), {"button1": self.confirm, "button2": self.cancel})
        for index, row in enumerate(self.dialog):
            for changes in ([], [row, row], [dict(row, text="other")], [dict(row, package="other")]):
                self.assertFalse(disconnect_dialog(self.dialog[:index] + changes + self.dialog[index+1:], APP))
        for button in (self.confirm, self.cancel):
            with patch.dict(button, enabled="false"):
                self.assertFalse(disconnect_dialog(self.dialog, APP))

    def test_confirm_only_after_cancel_preserves_original_vpn_and_both_windows_are_secure(self):
        guest = Mock(app=APP)
        guest.shell.side_effect = ["versionCode=59 minSdk=29", "4096", "window", "window"]
        guest.nodes.side_effect = [self.dialog, self.dialog, self.home, self.dialog, self.dialog]
        with patch("emulator_profile.vpn_session", return_value=("41", (432, 20))) as session, \
                patch("emulator_profile.check_secure_windows") as secure, patch("sys.stdout", io.StringIO()) as output:
            Emulator.disconnect_exit(guest, review=True)
        self.assertEqual([c.args[0] for c in guest.tap.call_args_list], [self.cancel, self.confirm])
        self.assertEqual(guest.click.call_count, 2)
        self.assertEqual(session.call_count, 3)
        self.assertEqual(secure.call_count, 2)
        secure.assert_called_with("window", APP, dialog=True)
        self.assertEqual(output.getvalue().splitlines(),
                         ["KNP:disconnect-review:cancelled", "KNP:disconnect-review:confirmed"])

    def test_replaced_session_insecure_or_stale_window_never_confirmed(self):
        for failure in ("window", "stale", "on-cancel", "on-review"):
            guest = Mock(app=APP)
            guest.shell.side_effect = ["versionCode=59", "4096", "window", "window"]
            guest.nodes.side_effect = [self.dialog, [] if failure == "stale" else self.dialog,
                                       self.home, self.dialog, self.dialog]
            sessions = ["first", "other" if failure == "on-cancel" else "first", "other"]
            with patch("emulator_profile.vpn_session", side_effect=sessions), \
                    patch("emulator_profile.check_secure_windows",
                          side_effect=RuntimeError() if failure == "window" else None), \
                    patch("sys.stdout", io.StringIO()), self.assertRaises(RuntimeError):
                Emulator.disconnect_exit(guest, review=True)
            self.assertEqual([c.args[0] for c in guest.tap.call_args_list],
                             [] if failure in ("stale", "window") else [self.cancel])

    def test_upgrade_uses_installed_version_and_refuses_ambiguous_or_outdated_reviews(self):
        guest = Mock(app=APP)
        guest.shell.return_value = "versionCode=58"
        Emulator.disconnect_exit(guest)
        guest.click.assert_called_once_with("Disconnect", package=APP)
        guest.tap.assert_not_called()
        for version in ("versionCode=58", "versionCode=0", "versionCode=59\nversionCode=58", ""):
            guest.shell.return_value = version
            with self.assertRaises(RuntimeError):
                Emulator.disconnect_exit(guest, review=True)
        self.assertEqual(guest.click.call_count, 1)
        guest.shell.side_effect = ["versionCode=59", "window"]
        guest.nodes.return_value = self.dialog
        with patch("emulator_profile.check_secure_windows"):
            Emulator.disconnect_exit(guest)
        guest.tap.assert_called_once_with(self.confirm)


class GuestInputTests(unittest.TestCase):
    def test_manual_disconnect_requires_an_enabled_footer_and_no_remaining_tunnel(self):
        from install import Refused
        guest = Mock(app=APP)
        action = {"package": APP, "text": "Connect", "class": "android.widget.Button",
                  "enabled": "true", "clickable": "true"}
        guest.nodes.return_value = [action]
        guest.tunnel_routes.return_value = (False, False)
        heading = "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n"
        def shell(*args):
            if args[0] == "ip":
                return ""
            self.assertEqual(args, ("dumpsys", "activity", "services", f"{APP}/{APP}.KeystoneVpnService"))
            return heading + "  (nothing)"
        guest.shell.side_effect = shell
        check_disconnect_screen(guest)

        def once(predicate, seconds):
            if not predicate():
                raise TimeoutError()

        with patch.object(ExitFixture, "wait", side_effect=once):
            for tree in ([], [dict(action, package="other")], [dict(action, text="Disconnect")],
                         [dict(action, enabled="false")], [dict(action, clickable="false")],
                         [{**action, "class": "android.widget.TextView"}], [action, action],
                         [action, dict(action, text="Disconnecting…")],
                         [action, dict(action, text="VPN session profile")]):
                guest.nodes.return_value = tree
                with self.subTest(tree=tree), self.assertRaisesRegex(RuntimeError, "shutdown not confirmed"):
                    check_disconnect_screen(guest)
            guest.nodes.return_value = [action]
            for routes in ((True, False), (False, True), (True, True)):
                guest.tunnel_routes.return_value = routes
                with self.assertRaisesRegex(RuntimeError, "shutdown not confirmed"):
                    check_disconnect_screen(guest)
            guest.tunnel_routes.return_value = (False, False)
            guest.shell.side_effect = None
            guest.shell.return_value = heading + "  * ServiceRecord{123 u0 " + APP + "/.KeystoneVpnService}"
            with self.assertRaisesRegex(RuntimeError, "shutdown not confirmed"):
                check_disconnect_screen(guest)
            guest.shell.return_value = heading + "  Permission Denial\n  (nothing)"
            with self.assertRaises(Refused):
                check_disconnect_screen(guest)
            def stale(*args):
                if args[:2] == ("ip", "-6"):
                    return "2001:db8:1::2 dev tun2 table 1023"
                return shell(*args)
            guest.shell.side_effect = stale
            with patch("emulator_smoke.time.sleep"), self.assertRaisesRegex(RuntimeError, "after disconnect .*v6"):
                check_disconnect_screen(guest)

    def test_launch_diagnostics_ignore_private_output_and_require_one_ok(self):
        check_launch("Starting\nStatus: ok\nLaunchState: COLD")
        for failure in ("Status: timeout", "Status: ok\nStatus: ok", "Status: ok\nError: private", "no status"):
            with self.assertRaises(RuntimeError) as raised:
                check_launch(failure + "\nprivate")
            self.assertNotIn("private", str(raised.exception))

    @patch("preview_check.read_identity", return_value="same")
    @patch("preview_check.shell")
    def test_recreation_requires_two_new_events_and_restores_density_on_error(self, shell, read):
        event = "[0,org.keystone.net.MainActivity,performCreate]\n"
        density = "Physical density: 320"
        shell.side_effect = [density, "100", event, "", event * 2, "100", event * 2, "", density, event * 3, "100"]
        verify_recreation("same")
        self.assertEqual(read.call_count, 2)
        read.assert_called_with(APP, opened=True)
        self.assertIn(("wm", "density", "304"), [call.args for call in shell.call_args_list])
        shell.side_effect = [density, "100", event, "", event * 2, ""]
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            verify_recreation("different")
        shell.assert_called_with("wm", "density", "reset")
        shell.side_effect = [density + "\nOverride density: 240"]
        with self.assertRaisesRegex(RuntimeError, "unmodified"):
            verify_recreation("same")
        shell.assert_called_with("wm", "density")

    def test_activity_and_review_have_distinct_secure_windows(self):
        def screen(kind, flags, package=APP):
            return (f"  Window #1 Window{{123 u0 {package}/{APP}.MainActivity}}:\n"
                    f"    mOwnerUid=10005 package={package} appop=NONE\n"
                    f"    mAttrs={{(0,0)(fillxfill) ty={kind}\n      fl={flags}}}\n")

        app = screen("BASE_APPLICATION", "SECURE HARDWARE_ACCELERATED")
        dialog = screen("APPLICATION", "DIM_BEHIND SECURE")
        check_consent_windows(dialog + app, APP)
        repeated = "\n  Hiding System Alert Windows:\n" + dialog.replace("Window #1 ", "#0 ")
        check_consent_windows(dialog + app + repeated, APP)
        with self.assertRaises(RuntimeError):
            check_consent_windows(app + dialog.replace("SECURE", "") + repeated, APP)
        for report in (app, dialog, app + app, dialog + screen("BASE_APPLICATION", "NOT_SECURE"),
                       app + screen("APPLICATION", "DIM_BEHIND"), app + dialog + screen("APPLICATION", ""),
                       app + screen("APPLICATION", "SECURE", APP + ".preview")):
            with self.assertRaisesRegex(RuntimeError, "^Expected secure Android activity and consent windows$"):
                check_consent_windows(report, APP)
        marker = b"KNP:consent:secure-windows"
        self.assertIn("secure_windows", observations(marker)["observed"])
        self.assertNotIn("secure_windows", observations(marker + b" failed")["observed"])

    def test_protected_layout_requires_the_activity_and_refuses_screenshots(self):
        activity = (f"  Window #0 Window{{abc u0 {APP}/{APP}.MainActivity}}:\n"
                    f"    mOwnerUid=10005 package={APP} appop=NONE\n"
                    "    mAttrs={(0,0)(fillxfill) ty=BASE_APPLICATION\n      fl=SECURE}\n")
        shell = Mock(return_value=activity)
        check_layout_protection(shell, APP, 34, Path("before.png"))
        with self.assertRaisesRegex(RuntimeError, "Remove --layout-shot"):
            check_layout_protection(shell, APP, 35, Path("before.png"))
        shell.assert_not_called()
        check_layout_protection(shell, APP, 36, None)
        shell.assert_called_once_with("dumpsys", "window", "windows")
        for report in ("", activity.replace("SECURE", "NOT_SECURE"), activity.replace(
                "BASE_APPLICATION", "APPLICATION"), activity.replace("package=" + APP, "package=" + APP + ".preview")):
            with self.assertRaisesRegex(RuntimeError, "^Expected secure Android activity window$"):
                check_layout_protection(Mock(return_value=report), APP, 35, None)

    def test_notification_refusal_requires_the_system_prompt_and_denied_state(self):
        controller = "com.android.permissioncontroller"
        prompt = ET.Element("node", {"package": controller, "text": "Allow Keystone to send you notifications?"})
        decline = ET.Element("node", {"package": controller, "enabled": "true", "clickable": "true",
                                     "resource-id": controller + ":id/permission_deny_button"})
        off = ET.Element("node", {"package": APP, "text": "VPN notifications · off"})
        decoy = ET.Element("node", dict(decline.attrib, package=APP))
        guest = Emulator([])
        guest.click, guest.tap = Mock(), Mock()
        for grant in ("false", "true"):
            guest.nodes = Mock(side_effect=[[decoy, prompt, decline], [off]])
            guest.shell = Mock(side_effect=["35", "  android.permission.POST_NOTIFICATIONS: granted=" + grant + ", flags=[]"])
            if grant == "false":
                with patch("builtins.print") as output:
                    guest.decline_notifications()
                output.assert_called_once_with("KNP:notifications:declined", flush=True)
                guest.click.assert_called_with("Done", package=APP)
            else:
                with self.assertRaisesRegex(RuntimeError, "did not remain denied"):
                    guest.decline_notifications()
            guest.tap.assert_called_once_with(decline)
            guest.tap.reset_mock()
        preview = ET.Element("node", {"package": controller, "text": "Allow Keystone Preview to send you notifications?"})
        for dialog in [[prompt, decoy], [prompt, decline, decline], [decline],
                       [preview, decline], [prompt, prompt, decline]]:
            guest.nodes = Mock(return_value=dialog)
            guest.shell = Mock(return_value="35")
            with self.assertRaisesRegex(RuntimeError, "Unexpected Android notification prompt"):
                guest.decline_notifications()
            guest.tap.assert_not_called()
        guest.shell = Mock(return_value="29")
        guest.click.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Android 13"):
            guest.decline_notifications()
        guest.click.assert_not_called()
        guest = Emulator([], preview=True)
        guest.tap, guest.click = Mock(), Mock()
        preview.set("text", "Allow \u2068Keystone Preview\u2069 to send you notifications?")
        off.set("package", guest.app)
        guest.nodes = Mock(side_effect=[[preview, decline], [off]])
        guest.shell = Mock(side_effect=["35", "  android.permission.POST_NOTIFICATIONS: granted=false, flags=[]"])
        with patch("builtins.print"):
            guest.decline_notifications()
        guest.tap.assert_called_once_with(decline)
        guest.click.assert_called_with("Done", package=guest.app)

    def test_only_an_empty_zero_height_notification_frame_can_be_read_again(self):
        controller = "com.android.permissioncontroller"
        frame = {"class": "android.widget.FrameLayout", "package": controller, "enabled": "true",
                 "clickable": "false", "text": "", "resource-id": "", "content-desc": "",
                 "bounds": "[12,411][468,411]"}
        guest = Emulator([], preview=True)
        guest.click, guest.tap = Mock(), Mock()
        prompt = {"package": controller, "text": "Allow Keystone Preview to send you notifications?"}
        decline = {"package": controller, "enabled": "true", "clickable": "true",
                   "resource-id": controller + ":id/permission_deny_button"}
        off = {"package": guest.app, "text": "VPN notifications · off"}
        guest.nodes = Mock(side_effect=[[frame], [prompt, decline], [off]])
        guest.shell = Mock(side_effect=["35", " android.permission.POST_NOTIFICATIONS: granted=false, flags=[]"])
        with patch("builtins.print"), patch("emulator_internet.time.sleep"):
            guest.decline_notifications()
        self.assertEqual(guest.nodes.call_count, 3)
        guest.tap.assert_called_once_with(decline)
        self.assertEqual(guest.click.call_count, 2)
        for edit in ({"text": "unexpected"}, {"content-desc": "unexpected"}, {"resource-id": "other"},
                     {"bounds": "[12,411][468,412]"}, {"bounds": ""}, {"class": "android.widget.Button"},
                     {"clickable": "true"}, {"enabled": "false"}):
            guest.tap.reset_mock()
            guest.shell = Mock(return_value="35")
            guest.nodes = Mock(side_effect=[[frame | edit], [prompt, decline], [off]])
            with self.assertRaisesRegex(RuntimeError, "Unexpected Android notification prompt"):
                guest.decline_notifications()
            guest.nodes.assert_called_once()
            guest.tap.assert_not_called()
        guest.nodes = Mock(return_value=[frame])
        with patch("emulator_internet.time.monotonic", side_effect=[0, 1, 16]), \
                patch("emulator_internet.time.sleep"), self.assertRaises(TimeoutError):
            guest.decline_notifications()
        guest.tap.assert_not_called()

    def test_notification_acceptance_requires_a_fresh_emulator_and_the_complete_os_prompt(self):
        package = "com.android.permissioncontroller"
        prompt = {"package": package, "text": "Allow Keystone to send you notifications?"}
        allow = {"package": package, "resource-id": package + ":id/permission_allow_button",
                 "text": "Allow", "enabled": "true", "clickable": "true"}
        on = {"package": APP, "text": "VPN notifications · on"}
        off = " android.permission.POST_NOTIFICATIONS: granted=false, flags=[]"
        enabled = off.replace("false", "true")
        guest = Emulator([])
        guest.click, guest.tap = Mock(), Mock()
        for calls in (["35", "0"], ["35", "1", "10"], ["35", "1", "0", enabled],
                      ["35", "1", "0", ""], ["35", "1", "0", off + "\n" + enabled]):
            guest.shell = Mock(side_effect=calls)
            with self.assertRaisesRegex(RuntimeError, "fresh emulator"):
                guest.answer_notification_prompt(allow=True)
            guest.click.assert_not_called()
        for nodes in ([prompt, dict(allow, text="Deny")], [prompt, dict(allow, package=APP)],
                      [prompt, allow, allow], [dict(prompt, text="Allow Keystone to see photos?"), allow],
                      [prompt, dict(allow, enabled="false")]):
            guest.shell = Mock(side_effect=["35", "1", "0", off])
            guest.nodes = Mock(return_value=nodes)
            with self.assertRaisesRegex(RuntimeError, "Unexpected Android notification prompt"):
                guest.answer_notification_prompt(allow=True)
            guest.tap.assert_not_called()
        guest.shell = Mock(side_effect=["35", "1", "0", off, enabled])
        guest.nodes = Mock(side_effect=[[prompt, allow], [on]])
        with patch("builtins.print") as output:
            guest.answer_notification_prompt(allow=True)
            output.assert_called_once_with("KNP:notifications:granted", flush=True)
        guest.tap.assert_called_once_with(allow)

    def test_only_complete_language_receipts_are_counted(self):
        for key, marker in (("languages", b"KNP:languages:en-ru-en"),
                            ("battery_saver", b"KNP:battery:normal-economy-normal"),
                            ("notifications_granted", b"KNP:notifications:granted")):
            output = observations(b"KNP:phase:language-session\n" + marker)
            self.assertEqual(output["last_phase"], "language-session")
            self.assertIn(key, output["observed"])
            for extra in (b"error: " + marker, marker + b" no"):
                self.assertNotIn(key, observations(extra)["observed"])

    def test_only_complete_notification_receipts_are_counted(self):
        marker = b"KNP:notifications:declined"
        output = b"KNP:phase:notifications\n" + marker
        self.assertEqual(observations(output)["last_phase"], "notifications")
        self.assertIn("notifications_denied", observations(output)["observed"])
        for line in (b"error: " + marker, marker + b" no"):
            self.assertNotIn("notifications_denied", observations(line)["observed"])

    def test_document_picker_uses_only_its_own_unique_file(self):
        guest = Emulator([])
        picker = "com.android.documentsui"
        decoy = ET.Element("node", {"package": APP, "text": "exit.txt"})
        drawer = ET.Element("node", {"package": picker, "content-desc": "Show roots"})
        document = ET.Element("node", {"package": picker, "text": "exit.txt"})
        guest.nodes = Mock(side_effect=[[decoy, drawer], [document, decoy]])
        guest.tap, guest.click = Mock(), Mock()
        guest.pick_download("exit.txt")
        self.assertEqual([args.args[0] for args in guest.tap.call_args_list], [drawer, document])
        guest.click.assert_called_once_with("Downloads", package=picker)
        guest.nodes = Mock(return_value=[document, document])
        guest.tap.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            guest.pick_download("exit.txt")
        guest.tap.assert_not_called()

    def test_upgrade_requires_a_stable_identity_and_an_explicit_downgrade_refusal(self):
        users = {APP: "10", APP + ".preview": "11"}
        refusal = "Refusing a downgrade or different bytes at the same version."
        with patch("preview_check.subprocess.check_output", return_value="Update installed and verified.\n") as install, \
                patch("preview_check.user_ids", return_value=users) as ids, \
                patch("preview_check.identity", return_value="original") as identity, \
                patch("preview_check.subprocess.run") as run, patch("builtins.print"):
            run.return_value = Mock(returncode=1, stderr=refusal)
            verify_upgrade(["new"], ["old"], users, "original")
            install.assert_called_once_with(["new"], text=True)
            run.assert_called_once_with(["old"], capture_output=True, text=True, timeout=240)
            for code, error in ((0, refusal), (2, refusal), (1, "Device offline")):
                run.return_value = Mock(returncode=code, stderr=error)
                with self.assertRaisesRegex(RuntimeError, "downgrade refusal"):
                    verify_upgrade(["new"], ["old"], users, "original")
            identity.return_value = "replaced"
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                verify_upgrade(["new"], ["old"], users, "original")
            identity.return_value = "original"
            ids.return_value = {APP: "10", APP + ".preview": "12"}
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                verify_upgrade(["new"], ["old"], users, "original")
            install.return_value = "Installation verified."
            with self.assertRaisesRegex(RuntimeError, "in-place"):
                verify_upgrade(["new"], ["old"], users, "original")

    def test_code_prompt_accepts_leaf_fields_and_checks_each_line(self):
        for hint, values in (("Setup code", ["KNP1|test"]), ("Peer code", ["KNPPEER1|a", "KNPPEER1|b"])):
            guest = Emulator([])
            def field(text, focused):
                return ET.Element("node", {"class": "android.widget.EditText", "package": APP,
                                           "text": text, "focused": focused})
            prompt = field(hint, "false")
            guest.nodes = Mock(side_effect=[[prompt], [field("", "true")]] +
                               [[field("\n".join(values[:i + 1]), "true")] for i in range(len(values))])
            guest.tap = Mock()
            guest.shell = Mock(return_value="mInputShown=false")
            guest.enter_codes(hint, values)
            guest.tap.assert_called_once_with(prompt)
            keys = [c.args[2] for c in guest.shell.call_args_list if c.args[:2] == ("input", "keyevent")]
            self.assertEqual(keys, ["KEYCODE_ENTER"] * (len(values) - 1))

    def test_two_matching_code_fields_are_never_selected(self):
        guest = Emulator([])
        guest.nodes = Mock(return_value=[ET.Element("node", {"class": "android.widget.EditText", "package": APP,
                                                              "text": "Peer code"}) for _ in range(2)])
        guest.tap = Mock()
        with self.assertRaisesRegex(RuntimeError, "ambiguous code input"):
            guest.enter_codes("Peer code", ["test"])
        guest.tap.assert_not_called()

    def test_system_ui_dialog_is_never_used_to_hide_client_hangs(self):
        tree = ET.Element("hierarchy")
        title = ET.SubElement(tree, "node", package="android", text="System UI isn’t responding")
        self.assertIsNone(system_ui_wait(tree, True))
        button = ET.SubElement(tree, "node", {"package": "android", "resource-id": "android:id/aerr_wait",
                                              "enabled": "true", "text": "Wait"})
        self.assertIs(system_ui_wait(tree, True), button)
        with self.assertRaisesRegex(RuntimeError, "Unresponsive"):
            system_ui_wait(tree, False)
        for text in ("Keystone isn't responding", "Keystone Preview isn’t responding", "unknown", ""):
            title.set("text", text)
            with self.assertRaisesRegex(RuntimeError, "Unresponsive"):
                system_ui_wait(tree, True)

    def test_launch_variant_with_original_class_and_distinct_application_id(self):
        for preview in (False, True):
            guest = Emulator([], preview=preview)
            guest.shell = Mock()
            guest.start_app()
            package = APP + ".preview" if preview else APP
            self.assertEqual(guest.app, package)
            guest.shell.assert_called_with("am", "start", "-W", "-n", package + "/" + APP + ".MainActivity")

    def test_require_one_installed_apk_matching_input(self):
        guest = Emulator([], preview=True)
        path = "package:/data/app/~~path/org.keystone.net.preview-Ab==/base.apk"
        guest.shell = Mock(side_effect=[path, "a" * 64 + "  base.apk"])
        guest.verify_apk(guest.app, "a" * 64)
        guest.shell.assert_called_with("sha256sum", path.removeprefix("package:"))
        for invalid in ("", path + "\npackage:/split.apk", path + " | invalid"):
            guest.shell = Mock(return_value=invalid)
            with self.assertRaisesRegex(RuntimeError, "one installed APK"):
                guest.verify_apk(guest.app, "a" * 64)
            self.assertEqual(guest.shell.call_count, 1)
        guest.shell = Mock(side_effect=[path, "b" * 64 + "  base.apk"])
        with self.assertRaisesRegex(RuntimeError, "differs"):
            guest.verify_apk(guest.app, "a" * 64)

    def test_input_is_bounded_and_each_fragment_is_shell_quoted(self):
        guest = Emulator([])
        guest.shell = Mock()
        value = "KNPPEER1|" + "a" * 64 + "|192.0.2.1|42001"
        guest.type_text(value)
        parts = []
        for call in guest.shell.call_args_list:
            self.assertEqual(call.args[:2], ("input", "text"))
            parsed = shlex.split(call.args[2])
            self.assertEqual(len(parsed), 1)
            self.assertLessEqual(len(parsed[0]), 16)
            if "|" in parsed[0]:
                self.assertTrue(call.args[2].startswith("'"))
            parts.append(parsed[0])
        self.assertEqual("".join(parts), value)

    def test_failed_dump_cannot_reuse_previous_screen(self):
        guest = Emulator([])
        guest.shell = Mock(return_value="ERROR: could not get idle state")
        with self.assertRaisesRegex(RuntimeError, "fresh UI dump"):
            guest.nodes()
        self.assertFalse(any(call.args[0] == "cat" for call in guest.shell.call_args_list))

    def test_killed_reader_discards_partial_screen_before_one_new_dump(self):
        guest = Emulator([])
        killed = subprocess.CalledProcessError(137, ["private"])
        status = "UI hierchary dumped to: /data/local/tmp/keystone-internet-ui.xml"
        guest.shell = Mock(side_effect=["", killed, "", status, '<node text="fresh"/>'])
        with patch("builtins.print"):
            self.assertEqual(guest.nodes()[0].get("text"), "fresh")
        self.assertEqual([c.args[0] for c in guest.shell.call_args_list],
                         ["rm", "uiautomator", "rm", "uiautomator", "cat"])
        guest.shell = Mock(side_effect=["", killed, "", killed])
        with patch("builtins.print"), self.assertRaisesRegex(RuntimeError, "fresh UI dump"):
            guest.nodes()
        self.assertEqual(guest.shell.call_count, 4)
        error = b"KNP:modem KNP:boot KNP:scenario KNP:ui-reader-killed\nRuntimeError: fresh UI dump unavailable"
        self.assertIn("stopped the UI reader", failure_hint(error))

    def test_no_retry_on_unrelated_shell_failure(self):
        guest = Emulator([])
        for effects in (["", subprocess.CalledProcessError(1, ["private"])],
                        [subprocess.CalledProcessError(137, ["private"])]):
            guest.shell = Mock(side_effect=effects)
            with self.assertRaises(subprocess.CalledProcessError):
                guest.nodes()
            self.assertEqual(guest.shell.call_count, len(effects))

    def test_nearby_failure_only_includes_public_source_lines(self):
        try:
            require(False, "private")
        except RuntimeError as error:
            self.assertRegex(nearby_failure(error), r"^Android nearby assertion at emulator_nearby\.py line \d+$")
        self.assertNotIn("private", nearby_failure(subprocess.CalledProcessError(1, ["private"])))

    @patch("emulator_nearby.time.sleep")
    def test_opening_key_is_not_a_home_screen(self, pause):
        for preview, text in ((False, "Opening device key…"), (True, "Чтение ключа устройства…")):
            guest = Emulator([], preview=preview)
            status = "UI hierchary dumped to: /data/local/tmp/keystone-internet-ui.xml"
            node = f'<node package="{guest.app}" class="android.widget.TextView" text="{text}"/>'
            guest.shell = Mock(side_effect=["", status, node, "", status, '<node text="ready"/>'])
            self.assertEqual(guest.nodes()[0].get("text"), "ready")
            self.assertEqual([c.args[0] for c in guest.shell.call_args_list], ["rm", "uiautomator", "cat"] * 2)
            guest.shell = Mock(side_effect=["", status, node])
            with patch("emulator_nearby.time.monotonic", side_effect=[1, 16]), self.assertRaisesRegex(
                    RuntimeError, "device key did not open"):
                guest.nodes()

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

    def test_profile_name_prompt_rejects_wrong_windows_and_never_scrolls(self):
        guest = Emulator([])
        field = {"package": APP, "class": "android.widget.EditText", "text": "",
                 "focusable": "true", "enabled": "true", "bounds": "[20,100][480,168]"}
        save = {"package": APP, "resource-id": "android:id/button1", "text": "SAVE",
                "enabled": "true", "clickable": "true"}
        cancel = dict(save, text="Cancel", **{"resource-id": "android:id/button2"})
        prompt = [save, cancel, field]
        invalid = [[field], [dict(save, package="android"), cancel, field], [save, field],
                   [save, cancel, dict(field, hint="Another field")], [save, cancel, dict(field, text="other")],
                   [save, cancel, dict(field, enabled="false")], [save, cancel, dict(field, focusable="false")],
                   [dict(save, clickable="false"), cancel, field], prompt + [field], prompt + [save]]
        guest.nodes = Mock(side_effect=invalid + [prompt, [save, cancel, dict(field, focused="true")],
                                                 [save, cancel, dict(field, focused="true", text="Fixture")]])
        guest.shell = Mock(return_value="mInputShown=false")
        with patch("emulator_internet.time.sleep"):
            guest.enter_profile_name("Fixture")
        self.assertEqual([call.args for call in guest.shell.call_args_list], [
            ("input", "tap", "250", "134"), ("input", "text", "Fixture"), ("dumpsys", "input_method")])

    def test_contact_identity_requires_the_same_dialog_through_submission(self):
        pin = "ab" * 32
        for preview in (False, True):
            guest = Emulator([], preview=preview)
            title = {"package": guest.app, "text": "Verify the contact identity"}
            choose = {"package": guest.app, "resource-id": "android:id/button1", "text": "CHOOSE FILE",
                      "enabled": "true", "clickable": "true", "bounds": "[250,300][450,400]"}
            cancel = dict(choose, text="Cancel", **{"resource-id": "android:id/button2"})
            field = {"package": guest.app, "class": "android.widget.EditText", "text": "",
                     "focusable": "true", "enabled": "true", "bounds": "[20,100][480,168]"}
            controls = [title, choose, cancel]
            blank = controls + [field]
            focused = dict(field, focused="true")
            filled = dict(focused, text=pin)
            invalid = [[field], [choose, cancel, field], blank + [title], blank + [field],
                       [dict(title, package="android"), choose, cancel, field],
                       [title, dict(choose, enabled="false"), cancel, field],
                       controls + [dict(field, text="old")], controls + [dict(field, hint="Other")]]
            for final, ok in ((controls + [filled], True),
                              (controls + [dict(filled, text="ff" * 32)], False),
                              ([choose, cancel, filled], False)):
                with self.subTest(preview=preview, confirm=ok):
                    guest.click = Mock()
                    guest.swipe = Mock(side_effect=AssertionError("Unexpected dialog swipe"))
                    guest.nodes = Mock(side_effect=invalid + [blank, [focused], controls + [focused],
                                                             [filled], controls + [filled], final])
                    guest.shell = Mock(side_effect=[""] * 5 + ["mInputShown=true", "", "mInputShown=false", ""])
                    with patch("emulator_internet.time.sleep"):
                        if ok:
                            guest.open_contact_picker(pin)
                        else:
                            with self.assertRaisesRegex(RuntimeError, "Contact identity changed"):
                                guest.open_contact_picker(pin)
                    self.assertEqual([call.args for call in guest.click.call_args_list],
                                     [("Manage backup contacts",), ("Import signed invitation…",)])
                    expected = [("input", "tap", "250", "134"), *[("input", "text", pin[:16])] * 4,
                                ("dumpsys", "input_method"), ("input", "keyevent", "KEYCODE_BACK"),
                                ("dumpsys", "input_method")]
                    if ok:
                        expected.append(("input", "tap", "350", "350"))
                    self.assertEqual([call.args for call in guest.shell.call_args_list], expected)

    def test_contact_identity_is_validated_before_navigation(self):
        guest = Emulator([])
        guest.click = Mock()
        for value in ("", "ab" * 31, "ab" * 32 + " ", "ab" * 31 + "xy"):
            with self.assertRaisesRegex(RuntimeError, "Invalid fixture contact identity"):
                guest.open_contact_picker(value)
        guest.click.assert_not_called()

    def test_invalid_profile_is_never_retried_as_a_name_prompt(self):
        guest = Emulator([])
        guest.nodes = Mock(return_value=[{"package": APP, "text": "Complete the connection fields first."}])
        guest.shell = Mock()
        with self.assertRaisesRegex(RuntimeError, "Profile validation failed"):
            guest.enter_profile_name("Fixture")
        guest.shell.assert_not_called()
        guest.nodes.assert_called_once()

    def test_scroll_past_clipped_profile_field_before_one_tap(self):
        view = {"class": "android.widget.ScrollView", "package": APP, "bounds": "[0,100][480,720]"}
        field = {"class": "android.widget.EditText", "package": APP, "text": "Numeric IP and port",
                 "bounds": "[20,354][460,416]"}
        for bounds, swipe in (("[20,716][460,720]", ("617", "203")), ("[20,100][460,108]", ("203", "617"))):
            guest = Emulator([])
            guest.nodes = Mock(side_effect=[[view, dict(field, bounds=bounds)], [view], [view, field],
                                            [dict(field, focused="true")],
                                            [dict(field, text="192.0.2.5:443", focused="true")]])
            guest.shell = Mock(return_value="mInputShown=false")
            guest.enter(field["text"], "192.0.2.5:443")
            self.assertEqual([c.args for c in guest.shell.call_args_list], [
                ("input", "swipe", "240", swipe[0], "240", swipe[1], "450"),
                ("input", "tap", "240", "385"), ("input", "text", "192.0.2.5:443"),
                ("dumpsys", "input_method")])

    def test_no_input_events_for_invalid_bounds_or_disabled_controls(self):
        guest = Emulator([])
        guest.shell = Mock()
        for bounds in ("[-20,20][140,80]", "[-21,-51][-1,-10]", "unused", "[0,0][0,0]", "[1,3][4,3]"):
            with self.assertRaises(RuntimeError):
                guest.tap({"bounds": bounds})
        for flag in ("enabled", "focusable"):
            guest.nodes = Mock(return_value=[{"class": "android.widget.EditText", "package": APP,
                                              "text": "Profile name", flag: "false"}])
            with self.assertRaisesRegex(RuntimeError, "editable"):
                guest.enter("Profile name", "Fixture")
        guest.shell.assert_not_called()


class DefaultNetworkTests(unittest.TestCase):
    def test_every_decoy_handshake_and_payload_must_match(self):
        for count in (1, 2, 3):
            sockets = [object()] * count
            replies = [b"\x0b"] * count
            check_decoy(Mock(direct_connections=sockets, direct_bytes=replies), count, "unexpected")
            for hosts, data in ((sockets[1:], replies), (sockets + [object()], replies),
                                (sockets, replies[:-1]), (sockets, replies[:-1] + [b"other"])):
                with self.assertRaisesRegex(RuntimeError, "unexpected"):
                    check_decoy(Mock(direct_connections=hosts, direct_bytes=data), count, "unexpected")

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
        for ids, times in (
                (["8", "8", "8"], [0, 4.999, 5]),
                (["8", "9", "9", "9"], [0, 4, 5, 9]),
                (["8", None, "8", None, None, "8", "8", "8"], [0, 4, 6, 10, 11]),
                ([None, "9", "9"], [5, 10])):
            guest.default_wifi = Mock(side_effect=ids)
            def check(probe, reason, seconds):
                self.assertEqual(seconds, 60)
                for _ in ids[:-1]:
                    self.assertFalse(probe())
                self.assertTrue(probe())
            with (self.subTest(ids=ids), patch("emulator_handover.select_radio") as select,
                  patch("emulator_internet.wait", check), patch("emulator_internet.time.monotonic", side_effect=times)):
                guest.await_fixture_wifi()
                if None in ids:
                    select.assert_called_once_with(guest, "Wifi")
                else:
                    select.assert_not_called()
                self.assertEqual(guest.default_wifi.call_count, len(ids))

    def test_missing_wifi_stops_setup(self):
        guest = Emulator([])
        guest.default_wifi = Mock(return_value=None)
        with (patch("emulator_handover.select_radio"),
              patch("emulator_internet.wait", side_effect=TimeoutError)):
            with self.assertRaisesRegex(RuntimeError, "Wi-Fi was not selected"):
                guest.await_fixture_wifi()

    def test_distinguish_initial_and_final_direct_controls(self):
        steps = b"KNP:modem KNP:boot KNP:scenario\n"
        error = b"RuntimeError: probe missing 'PASS direct socket'\n"
        self.assertIn("before VPN setup", failure_hint(steps + error))
        done = b"Direct control passed before VPN setup\n"
        self.assertIn("after VPN teardown", failure_hint(steps + done + error))
        self.assertIn("initial_direct", observations(steps + done)["observed"])

    def test_initial_control_only_discloses_known_failure_causes(self):
        steps = b"KNP:modem KNP:boot KNP:scenario\n"
        error = b"\nRuntimeError: probe missing 'PASS direct socket'\n"
        for reason in (b"initial Wi-Fi unavailable to application", b"initial Wi-Fi changed during direct control"):
            rows = b"FAIL java.lang.IllegalStateException: " + reason
            self.assertEqual(failure_hint(steps + rows + error), reason.decode())
        prefix = b"initial Wi-Fi unavailable to application"
        failure = b"FAIL java.lang.IllegalStateException: " + prefix
        for stage in (b"default", b"capabilities", b"transport", b"vpn", b"suspended", b"link", b"route",
                      b"source", b"settling"):
            tag = b" (" + stage + b")"
            row = failure + tag
            self.assertEqual(failure_hint(steps + row + error), (prefix + tag).decode())
            for bad in (row + b" private", row + b"\n" + row, failure + b" (private)", failure + tag.upper()):
                self.assertEqual(failure_hint(steps + bad + error), prefix.decode())
            self.assertEqual(failure_hint(steps + b"Direct control passed before VPN setup\n" + row + error),
                             "Direct TCP control failed after VPN teardown")
        for reason in (b"timeout", b"unreachable", b"denied", b"refused", b"timeout private"):
            text = failure_hint(steps + b"NO CONNECTION " + reason + error)
            self.assertNotIn("private", text)
            self.assertEqual(text.endswith(")"), b"private" not in reason)


class PairedTimingTests(unittest.TestCase):
    def setUp(self):
        self.starts = ["9.899 I KeystoneProbe: left HOLD opened before transition",
                       "9.949 I KeystoneProbe: right HOLD opened before transition"]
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
        return paired_timing("\n".join([*self.starts, *rows]), 2, "Wifi", 7, "fresh",
                             {"Original": "left", "Bound": "right"})

    def test_two_distinct_sockets_must_open_before_the_first_replies(self):
        data = "\n".join([*self.starts, *self.rows])
        for original, bound, text in (("left", "left", data), ("left", "fresh", data),
                                       ("left", "right", data.replace(self.starts[0], "")),
                                       ("left", "right", data.replace("9.899", "10.001")),
                                       ("left", "right", data + "\n" + self.starts[1])):
            with self.assertRaises(RuntimeError):
                paired_timing(text, 2, "Wifi", 7, "fresh", {"Original": original, "Bound": bound})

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
            "duplicate switch": rows[:2] + [rows[2]] + rows[2:],
            "duplicate fresh reply": rows + [rows[7]],
            "late dial": rows[:4] + [rows[4].replace("10.020", "10.120")] + rows[5:],
            "reply gap": rows[:8] + rows[9:],
            "only 95 replies": rows[:-2] + rows[-1:],
            "missing terminal": rows[:-1],
            "duplicate terminal": rows + rows[-1:],
            "invalid cause": rows[:-1] + [rows[-1].replace("cause=ok", "cause=unknown")],
        }.items():
            with self.subTest(reason=reason), self.assertRaises(RuntimeError):
                self.parse(invalid)

    def test_reject_impossible_clock_counts_and_socket_results(self):
        data = "\n".join(self.rows)
        for old, new in (("closed after 1", "closed after 2"), ("op=read", "op=done"),
                         ("cause=reset", "cause=ok"), ("peak_ms=5 late=0", "peak_ms=3501 late=0"),
                         ("exchange 2 peak_ms=8", "exchange 2 peak_ms=3"),
                         ("exchange 2 peak_ms=8 late=0", "exchange 2 peak_ms=3800 late=2"),
                         ("10.200 I", "9.900 I"), ("10.090 I", "10.190 I")):
            with self.subTest(old=old):
                self.assertIn(old, data)
                with self.assertRaises(RuntimeError):
                    self.parse(data.replace(old, new).splitlines())

    def test_require_three_ordered_paired_switches_and_only_public_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "measurements"
            lines = ["private row", "KNP:probe-sha256:" + "a" * 64, "KNP:phase:handover"]
            pairs = []
            for i, radio in enumerate(("Cellular", "Wifi", "Cellular"), 1):
                events = ["bound", "hold"] + (["sleep"] if i == 3 else []) + ["select", "fresh", "outcome"]
                lines.extend(f"KNP:phase:switch-{i}-{event}" for event in events)
                lines.append(f"Handover {i}: selected {radio}, generation {i}, locked={i == 3}, "
                             "KNP verified in 1.25s, fresh TCP in 2.50s; HOLD closed after 1 "
                             "(IOException) op=read cause=reset vpn=changed, "
                             "original socket replies before/after trigger=1/1")
                pairs.append(dict(self.parse(self.rows), index=i))
            output = "\n".join(lines).encode()
            source = json.dumps(pairs)
            path.write_text(source)
            summary = handover_summary(output, path)
            self.assertNotIn("private", json.dumps(summary))
            self.assertEqual([h["guest_timing"] for h in summary["handovers"]], pairs)
            self.assertEqual(summary["probe_sha256"], "a" * 64)
            for a, b in ((b"3-sleep", b"3-hold"), (b"1-bound", b"1-hold"), (b"locked=True", b"locked=False"),
                         (b"selected Wifi", b"selected Cellular"), (b"HOLD closed", b"HOLD finished"),
                         (b"probe-sha256:", b"probe-sha256:bad"), (b"2.50s", b"0.23s")):
                with self.subTest(marker=a), self.assertRaises(RuntimeError):
                    handover_summary(output.replace(a, b), path)
            for rejected in (pairs[:-1], pairs[::-1], [dict(pairs[0], index=True), *pairs[1:]],
                             [dict(pairs[0], private="private"), *pairs[1:]],
                             [dict(pairs[0], selected_ms=75), *pairs[1:]]):
                path.write_text(json.dumps(rejected))
                with self.assertRaises(RuntimeError):
                    handover_summary(output, path)
            for changes in (dict(reason="private"), dict(extra="private"), dict(peak_echo_ms=-1), dict(replies=True),
                            dict(last_reply_ms=5), dict(terminal_ms=0), dict(over_3500_ms=1), dict(replies=95)):
                modified = dict(pairs[0], bound=dict(pairs[0]["bound"], **changes))
                path.write_text(json.dumps([modified, *pairs[1:]]))
                with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                    handover_summary(output, path)
            path.write_text(source.replace('"index": 1', '"index": 1, "index": 1'))
            with self.assertRaises(ValueError):
                handover_summary(output, path)


if __name__ == "__main__":
    unittest.main()
