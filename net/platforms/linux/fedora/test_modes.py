#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""NetworkManager classification and participant-only policy updates without live D-Bus."""

import json
import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import client_gui as gui


class Modes(unittest.TestCase):
    def test_explicit_launch_reuses_connect_once_and_never_disconnects(self):
        for flag, error, busy in ((False, False, False), (True, False, False),
                                  (True, True, False), (True, False, True)):
            client = Mock(connect_on_open=flag, selection_error=error, closing=False,
                          proc=None, nearby_stop=busy)
            gui.Client.connect_once(client)
            gui.Client.connect_once(client)
            if flag and not error and not busy:
                client.toggle.assert_called_once_with(client.action)
            else:
                client.toggle.assert_not_called()
            self.assertEqual(client.show_error.call_count, int(error))


    def test_konsole_uses_a_new_terminal_and_private_session_for_the_shell(self):
        selection = Mock(selected_app="/usr/bin/konsole")
        expected = ("/usr/bin/konsole --separate --builtin-profile -e /usr/bin/dbus-run-session"
                    " -- /usr/bin/bash --noprofile --norc")
        with patch.object(gui.shutil, "which", side_effect=lambda path: path):
            self.assertEqual(gui.Client.selected_command(selection), expected)
        for missing in ("/usr/bin/konsole", "/usr/bin/dbus-run-session", "/usr/bin/bash"):
            with self.subTest(missing=missing), patch.object(
                    gui.shutil, "which", side_effect=lambda path: None if path == missing else path):
                self.assertEqual(gui.Client.selected_command(selection), "")
                selection.command.get_text.return_value = expected
                self.assertIsNone(gui.Client.application_command(selection))
        selection.selected_app = "/opt/another/konsole"
        self.assertEqual(gui.Client.selected_command(selection), selection.selected_app)

    def test_existing_vpn_never_remembers_a_manual_command(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "application-vpn.json"
            for app in ("gnome-web", "/usr/bin/konsole", "/usr/bin/example app"):
                choice = dict(application=app)
                gui.remember_choice(path, choice, gui.read_provider)
                self.assertEqual(gui.read_provider(path), choice)
            for invalid in ("", "sh -c command", "/app\nargument", None):
                with self.assertRaises(ValueError):
                    gui.remember_choice(path, dict(application=invalid), gui.read_provider)
                self.assertEqual(gui.read_provider(path), choice)
            gui.remember_choice(path, {}, gui.read_provider)
            self.assertEqual(gui.read_provider(path), {})

    def test_vpn_contact_cannot_be_saved_for_a_direct_connection(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "vpn.json"
            self.assertEqual(gui.read_vpn(path), dict(required=False, contact=None))
            value = dict(required=True, contact="KNPPEER1|" + "ab" * 32 + "|2001:db8::1|443")
            gui.remember_choice(path, value, gui.read_vpn)
            self.assertEqual(gui.read_vpn(path), value)
            for change in (dict(required=1), dict(required=False), dict(contact="invalid"), dict(extra=True)):
                with self.assertRaises(ValueError):
                    gui.remember_choice(path, {**value, **change}, gui.read_vpn)
                self.assertEqual(gui.read_vpn(path), value)
            path.write_text('{"required":false,"required":true,"contact":null}')
            with self.assertRaises(ValueError):
                gui.remember_choice(path, value, gui.read_vpn)
            with self.assertRaises(ValueError):
                gui.read_vpn(path)

    def test_operator_code_binds_device_and_only_supplies_numeric_network_fields(self):
        device, pin = "ab" * 32, "cd" * 32
        fields = ["KNP1", device, pin, "2001:db8::1", "443", "10.0.0.2", "fd42::2", "192.0.2.53"]
        code = "|".join(fields)
        expected = dict(pin=pin, host=fields[3], port="443", v4=fields[5], v6=fields[6], dns=fields[7])
        self.assertEqual(gui.parse_connection_code("  " + code + "\n", device), expected)
        for index, value in [(0, "KNP2"), (1, "aa" * 32), (1, device.upper()), (2, device),
                             (2, pin.upper()), (3, "example.test"), (3, "[2001:db8::1]"), (3, "fe80::1"),
                             (3, "::ffff:192.0.2.1"), (3, "127.0.0.1"), (3, "2001:db8::1%1"),
                             (3, fields[5]), (3, "fd42:0:0:0::2"), (3, "255.255.255.255"),
                             (5, "255.255.255.255"), (7, "255.255.255.255"),
                             (4, "0"), (4, "001"), (4, "65536"), (4, "۴۴۳"), (5, "::2"),
                             (5, "169.254.0.1"), (5, "0.0.0.0"), (6, "ff02::1"), (6, "fe80::2"),
                             (7, fields[5]), (7, "fd42:0:0:0::2"), (7, "169.254.0.53"), (7, "::1"),
                             (7, "0.0.0.0"), (7, "x" * 320), (7, fields[7] + "|command")]:
            invalid = fields.copy()
            invalid[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                gui.parse_connection_code("|".join(invalid), device)

    def test_private_selection_keeps_profile_when_switching_to_nearby(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "launcher" / "last.json"
            original = dict(profile="/test/profile.json", digest="ab" * 32, application="gnome-web")
            self.assertEqual(gui.read_choice(path), {})
            gui.remember_choice(path, original)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            gui.remember_choice(path, dict(original, nearby=True))
            self.assertEqual(gui.read_choice(path), dict(original, nearby=True))
            for change in (dict(command="invalid"), dict(application="other command"), dict(nearby="true")):
                with self.assertRaises(ValueError):
                    gui.remember_choice(path, {**original, **change})
            previous = path.read_bytes()
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                gui.remember_choice(path, original)
            self.assertEqual(path.read_bytes(), previous)

    @patch.object(gui.subprocess, "run")
    def test_reading_a_public_id_never_requests_creation(self, run):
        with tempfile.TemporaryDirectory() as work:
            device = Path(work)
            for value in (None, {}, {"node_id": "invalid"}, {"node_id": 1}, {"node_id": "ab" * 32}):
                run.return_value.stdout = json.dumps(value).encode()
                with self.assertRaises(ValueError):
                    gui.read_device_id(sys.executable, device)
            self.assertFalse(list(device.iterdir()))
            seed = device / "identity.seed"
            seed.write_bytes(b"x" * 32)
            seed.chmod(0o600)
            self.assertEqual(gui.read_device_id(sys.executable, device), "ab" * 32)
            for call in run.call_args_list:
                self.assertEqual(call.args[0], [sys.executable, "device-id", "--state-dir", device])
                self.assertTrue(call.kwargs["check"])
            self.assertEqual(run.call_count, 6)

    @patch.object(gui.subprocess, "run")
    def test_device_creation_refuses_every_existing_destination(self, run):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "empty").mkdir()
            (root / "invalid").mkdir()
            (root / "invalid/identity.seed").write_bytes(b"invalid")
            (root / "existing").mkdir(mode=0o700)
            (root / "existing/identity.seed").write_bytes(b"x" * 32)
            (root / "existing/identity.seed").chmod(0o600)
            (root / "file").write_bytes(b"keep")
            (root / "link").symlink_to(root / "empty")
            (root / "dangling").symlink_to(root / "missing")
            for name in ("empty", "invalid", "existing", "file", "link", "dangling"):
                with self.subTest(name=name), self.assertRaises(FileExistsError):
                    gui.create_device_key(sys.executable, root / name)
            run.assert_not_called()
            self.assertFalse((root / "missing").exists())
            self.assertEqual((root / "invalid/identity.seed").read_bytes(), b"invalid")
            self.assertEqual((root / "file").read_bytes(), b"keep")

    @patch.object(gui.subprocess, "run")
    def test_device_creation_requires_a_public_id_and_private_key_file(self, run):
        with tempfile.TemporaryDirectory() as work:
            for name, result in (("bad-id", "invalid"), ("missing-key", "ab" * 32)):
                device = Path(work) / name

                def keygen(command, **kwargs):
                    self.assertEqual(command, [sys.executable, "keygen", "--state-dir", device])
                    self.assertEqual(device.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(list(device.iterdir()), [])
                    if name == "bad-id":
                        (device / "identity.seed").write_bytes(b"x" * 32)
                        (device / "identity.seed").chmod(0o600)
                    return Mock(stdout=json.dumps({"node_id": result}).encode())

                run.side_effect = keygen
                with self.subTest(name=name), self.assertRaises(ValueError):
                    gui.create_device_key(sys.executable, device)
                self.assertTrue(device.is_dir())
            self.assertEqual(run.call_count, 2)

    def test_direct_profile_is_private_and_never_replaces_a_profile_or_key(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            data = dict(name="Дом", device=work, pin="ba" * 32, host="2001:db8::1", port="443",
                        v4="10.77.0.2", v6="fd42::2", dns="192.0.2.53")
            seed = root / "identity.seed"
            with self.assertRaises(ValueError):
                gui.save_direct_profile(root, data)
            self.assertFalse(seed.exists())
            seed.write_bytes(b"x" * 32)
            seed.chmod(0o600)
            for key, invalid in (("name", "../other"), ("port", "0"), ("port", "65536"),
                                 ("pin", "abc"), ("host", "example.test"), ("host", "::"),
                                 ("host", "fe80::a%lo"), ("dns", "127.0.0.1"), ("v4", "fd42::3")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    gui.save_direct_profile(root, {**data, key: invalid})
            saved = gui.save_direct_profile(root, data)
            self.assertEqual(saved, root / "Дом.json")
            original = gui.app_profile.load(saved)
            self.assertEqual(original["contact"], [data["pin"] + "@-,[2001:db8::1]:443"])
            with self.assertRaises(FileExistsError):
                gui.save_direct_profile(root, {**data, "host": "192.0.2.3"})
            self.assertEqual(gui.app_profile.load(saved), original)

    def test_only_confirmed_unmetered_primary_link(self):
        nm = gui.NM
        self.assertIsNotNone(nm)
        manager = Mock()
        active = manager.get_primary_connection.return_value
        manager.get_nm_running.return_value = True
        manager.get_connectivity.return_value = nm.ConnectivityState.FULL
        manager.get_metered.return_value = nm.Metered.NO
        active.get_state.return_value = nm.ActiveConnectionState.ACTIVATED
        for kind, expected in (("802-11-wireless", "Wifi"), ("802-3-ethernet", "Ethernet"),
                               ("gsm", None), ("vpn", None)):
            active.get_connection_type.return_value = kind
            self.assertEqual(gui.unmetered_link(manager), expected)
        active.get_connection_type.return_value = "802-11-wireless"
        for cost in (nm.Metered.YES, nm.Metered.GUESS_YES, nm.Metered.GUESS_NO, nm.Metered.UNKNOWN):
            manager.get_metered.return_value = cost
            self.assertIsNone(gui.unmetered_link(manager))
        manager.get_metered.return_value = nm.Metered.NO
        manager.get_connectivity.return_value = nm.ConnectivityState.PORTAL
        self.assertIsNone(gui.unmetered_link(manager))
        manager.get_connectivity.return_value = nm.ConnectivityState.FULL
        active.get_state.return_value = nm.ActiveConnectionState.DEACTIVATING
        self.assertIsNone(gui.unmetered_link(manager))
        self.assertIsNone(gui.unmetered_link(None))

    @patch.object(gui, "read_status")
    @patch.object(gui.http.client, "HTTPConnection")
    def test_only_participant_and_no_redundant_updates(self, connection, status_after):
        conn = connection.return_value
        conn.getresponse.return_value.status = 204
        details = (1234, "fixture")
        roles = {"participant": True, "relay": False, "exit": False}
        state = {"roles": roles, "underlay": {}, "preferred_profile": "Economy", "low_latency_mode": False}
        for mode, link, expected, latency in [(1, "Wifi", "Normal", False),
                                              (2, "Wifi", "Normal", True),
                                              (2, None, "Economy", False)]:
            gui.apply_mode(details, state, (mode, link))
            for call in conn.request.call_args_list:
                method, endpoint, data, _ = call.args
                self.assertEqual(method, "POST")
                if endpoint == "/api/profile":
                    state.update(json.loads(data))
                else:
                    self.assertEqual(endpoint, "/api/underlay")
                    state["underlay"] = json.loads(data)
            self.assertEqual(state["preferred_profile"], expected)
            self.assertEqual(state["low_latency_mode"], latency)
            self.assertEqual(state["underlay"]["metered"], expected == "Economy")
            conn.request.reset_mock()
            gui.apply_mode(details, state, (mode, link))
            conn.request.assert_not_called()
        for role in ("exit", "relay"):
            with self.assertRaises(ValueError):
                gui.apply_mode(details, dict(state, roles={**roles, role: True}), (2, "Ethernet"))
        conn.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
