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
