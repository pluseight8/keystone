"""Selection of an existing VPN must never silently select an ordinary link."""
import unittest
from unittest.mock import patch

import vpn_underlay as vpn


def link(kind="tun", name="vpn0", index=9, mode="tun", up=True):
    return {"ifname": name, "ifindex": index, "flags": ["UP", "LOWER_UP"] if up else [],
            "operstate": "UNKNOWN", "linkinfo": {"info_kind": kind, "info_data": {"type": mode}}}


class UnderlayTest(unittest.TestCase):
    def test_selects_active_tunnel_without_name_guessing(self):
        ordinary = [link("veth", "tun0"), link("bridge", "wg0"), link(up=False)]
        self.assertIsNone(vpn.select(ordinary))
        for kind in ("tun", "wireguard", "amneziawg"):
            self.assertEqual(vpn.select(ordinary + [link(kind)]), "vpn0@9")
        self.assertIsNone(vpn.select([link(mode="tap")]))

    def test_ambiguous_or_unavailable_tunnel_stops_selection(self):
        for rows in ([link(), link("wireguard", "wg0", 10)],
                     [link(name="a@b")], [link(name="lo")], [link(index=1)],
                     [dict(link(), operstate="DOWN")], [dict(link(), flags=["NO-CARRIER", "UP"])],
                     [link(name="x"*16)], [dict(link(), ifindex=True)], {}, [None]):
            with self.subTest(rows=rows), self.assertRaises(vpn.Unavailable):
                vpn.select(rows)

    def test_explicit_name_and_stale_index(self):
        rows = [link(), link("wireguard", "wg0", 10)]
        self.assertEqual(vpn.select(rows, "vpn0"), "vpn0@9")
        self.assertEqual(vpn.select(rows, "wg0@10"), "wg0@10")
        for invalid in ("wg0@9", "wg0@010", "wg0@10\n", "eth0", "lo", "-bad", ""):
            with self.subTest(invalid=invalid), self.assertRaises(vpn.Unavailable):
                vpn.select(rows, invalid)
        with self.assertRaises(vpn.Unavailable):
            vpn.select([], required=True)

    @patch("vpn_underlay.subprocess.check_output")
    def test_numeric_contacts_must_route_through_selected_device(self, lookup):
        contact = "ab" * 32 + "@192.0.2.11:443,[2001:db8::1]:443"
        lookup.return_value = b'[{"dev":"vpn0"}]'
        vpn.require_contacts("vpn0@9", [contact, contact])
        self.assertEqual([call.args[0][-1] for call in lookup.call_args_list], ["192.0.2.11", "2001:db8::1"])
        for bad in (b'[{"dev":"eth0"}]', b'[]', b'null', b'[{},{}]', b'[null]', b'invalid'):
            lookup.return_value = bad
            with self.assertRaises(vpn.Unavailable):
                vpn.require_contacts("vpn0@9", [contact])
        lookup.reset_mock()
        with self.assertRaises(vpn.Unavailable):
            vpn.require_contacts("vpn0@9", ["ab" * 32 + "@-,host.example:443"])
        lookup.assert_not_called()

    def test_changes_are_detected_without_a_dial(self):
        with patch("vpn_underlay.socket.if_nametoindex", return_value=11):
            self.assertFalse(vpn.alive("vpn0@9"))
        with patch("vpn_underlay.socket.if_nametoindex", side_effect=OSError):
            self.assertFalse(vpn.alive("vpn0@9"))


if __name__ == "__main__":
    unittest.main()
