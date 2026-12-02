#!/usr/bin/env python3
"""Check the dedicated-VM policy routing comparisons without changing host routes."""

import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import system_client as guard


class GuardRouting(unittest.TestCase):
    def setUp(self):
        self.uid = 700
        self.rules = [
            {
                "priority": guard.UNDERLAY_RULE,
                "src": "all",
                "table": "254",
                "uid_start": self.uid,
                "uid_end": self.uid,
            },
            {"priority": guard.PROTECTED_RULE, "src": "all", "table": str(guard.TABLE)},
            {"priority": 15000, "src": "all", "action": "unreachable"},
        ]
        self.route = {
            "dst": "default",
            "dev": guard.TUN,
            "table": str(guard.TABLE),
            "prefsrc": "192.0.2.1",
            "scope": "253",
            "flags": ["linkdown"],
        }
        self.routes = [self.route]

    def rows(self, flag, action, *_args):
        return copy.deepcopy(
            {
                "rule": self.rules,
                "route": self.routes,
                "addr": [{"addr_info": [{"local": self.route["prefsrc"]}]}],
            }[action]
        )

    def matches(self, *, partial=False, address="192.0.2.1"):
        with patch.object(guard, "ip_rows", self.rows):
            return guard.owned_routing("-4", self.uid, address, partial=partial)

    def test_exact_rules_and_exclusive_table(self):
        self.assertTrue(self.matches())
        self.rules[0]["uid_end"] += 1
        self.assertFalse(self.matches())
        self.rules[0]["uid_end"] -= 1
        self.rules[1]["dst"] = "192.0.2.1/32"
        self.assertFalse(self.matches())
        del self.rules[1]["dst"]
        self.rules.append(copy.deepcopy(self.rules[1]))
        self.assertFalse(self.matches(partial=True))

    def test_extra_or_changed_route_is_never_owned(self):
        self.assertFalse(self.matches(address="192.0.2.2"))
        self.routes.append({"dst": "blackhole", "table": str(guard.TABLE)})
        self.assertFalse(self.matches(partial=True))
        self.routes.pop()
        self.route["encap"] = "unknown"
        self.assertFalse(self.matches())

    def test_partial_install_and_legacy_state(self):
        self.assertTrue(self.matches(partial=True, address=None))
        self.rules.clear()
        self.routes.clear()
        self.assertTrue(self.matches(partial=True))
        self.assertFalse(self.matches())

    def test_existing_owned_lockdown_is_reinstalled_as_one_transaction(self):
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "guard-owned"
            marker.touch()
            with (
                patch.object(guard, "LOCKED", marker),
                patch.object(guard, "table_exists", return_value=True),
                patch.object(guard, "command") as nft,
            ):
                guard.arm()
        nft.assert_called_once()
        self.assertEqual(nft.call_args.args, ("nft", "-f", "-"))
        batch = nft.call_args.kwargs["input"]
        self.assertTrue(
            batch.startswith(
                f"delete table inet {guard.LOCKDOWN}\ntable inet {guard.LOCKDOWN} {{"
            )
        )
        self.assertEqual(batch.count("policy drop;"), 2)


if __name__ == "__main__":
    unittest.main()
