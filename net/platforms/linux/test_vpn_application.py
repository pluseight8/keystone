#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Resolver and application policy with isolated link snapshots."""
import unittest
from unittest.mock import patch

import vpn_application as app
import vpn_underlay as vpn


KEY = "vpn1@21"


class ApplicationTest(unittest.TestCase):
    @patch("vpn_application.subprocess.check_output")
    def test_only_link_specific_resolvers(self, read):
        read.return_value = "Link 21 (vpn1): 10.77.42.1 2001:db8:20::2\n"
        self.assertEqual(app.resolver_addresses(KEY), ["10.77.42.1", "2001:db8:20::2"])
        self.assertEqual(read.call_args.args[0], ["resolvectl", "dns", "vpn1"])
        read.side_effect = FileNotFoundError()
        self.assertEqual(app.resolver_addresses(KEY), [])

    @patch("vpn_underlay.alive", return_value=True)
    @patch("vpn_application.routed")
    @patch("vpn_application.resolver_addresses")
    def test_dns_and_family_follow_selected_link(self, read, routed, alive):
        dns = "10.77.42.1"
        allowed = {app.PROBES[4], dns}
        routed.side_effect = lambda key, addr: key == KEY and addr in allowed
        read.return_value = ["127.0.0.53", "::1", "169.254.1.1", "192.0.2.253",
                             "fe80::1%foo", "0.0.0.0", "224.0.0.1", "10.0.0.9", "example.test",
                             dns + "#resolver.test", dns + ":853"]
        with self.assertRaises(vpn.Unavailable):
            app.settings(KEY)
        read.return_value.extend([dns, dns])
        self.assertEqual(app.settings(KEY), ([4], [dns]))
        with self.assertRaises(vpn.Unavailable):
            app.settings(KEY, [dns, "10.0.0.9"])
        allowed.update({app.PROBES[6], "2001:db8:10::2"})
        self.assertEqual(app.settings(KEY, ["2001:db8:10::2"]), ([4, 6], ["2001:db8:10::2"]))
        alive.return_value = False
        with self.assertRaises(vpn.Unavailable):
            app.settings(KEY, [dns])

    def test_no_forwarded_listeners_or_gateway_mapping(self):
        for families in ([4], [6], [4, 6]):
            argv = app.attach(KEY, families, 200)
            for flag in ("-t", "-u", "-T", "-U"):
                self.assertEqual(argv[argv.index(flag) + 1], "none")
            self.assertIn("--no-map-gw", argv)
            self.assertIn("--no-splice", argv)
            self.assertIn("/proc/200/ns/net", argv)
            for family in families:
                self.assertEqual(argv[argv.index(f"--outbound-if{family}") + 1], "vpn1")
            if len(families) == 1:
                self.assertIn(f"--ipv{families[0]}-only", argv)


if __name__ == "__main__":
    unittest.main()
