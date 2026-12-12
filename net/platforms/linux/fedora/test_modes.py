#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""NetworkManager classification and participant-only policy updates without live D-Bus."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import client_gui as gui


class Modes(unittest.TestCase):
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
