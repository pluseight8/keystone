#!/usr/bin/env python3
"""Check the dedicated-VM policy routing comparisons without changing host routes."""

import copy
import json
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

    def test_only_the_runtime_copy_receives_the_resolved_target_label(self):
        source = Path("/run/keystone-system/resolv.conf")
        with TemporaryDirectory() as tmp:
            target = Path(tmp, "original")
            target.touch()
            link = Path(tmp, "resolver")
            link.symlink_to(target)
            with (
                patch.object(Path, "is_file", return_value=True),
                patch.object(guard, "command") as command,
                patch.object(guard.os, "getxattr", return_value=b"label") as label,
            ):
                guard.label_resolver_copy(source, link)
                command.assert_called_once_with("chcon", f"--reference={target.resolve()}", source)
                label.side_effect = [b"runtime", b"resolver"]
                with self.assertRaises(RuntimeError):
                    guard.label_resolver_copy(source, link)
                command.side_effect = PermissionError
                with self.assertRaises(PermissionError):
                    guard.label_resolver_copy(source, link)

    def test_non_selinux_guest_needs_no_label_tool(self):
        with (
            patch.object(Path, "is_file", return_value=False),
            patch.object(guard, "command") as command,
        ):
            guard.label_resolver_copy(guard.NSS, Path("/etc/nsswitch.conf"))
            command.assert_not_called()

    def test_resolver_bind_identity_and_contents_are_both_required(self):
        with TemporaryDirectory() as tmp:
            resolver, nss, public, alias, other = (
                Path(tmp, name) for name in ("resolver", "nss", "resolv.conf", "target", "other")
            )
            resolver.write_text("nameserver 192.0.2.3\n")
            nss.write_text("hosts: files dns\n")
            alias.hardlink_to(resolver)
            public.symlink_to(alias)
            other.write_bytes(resolver.read_bytes())
            with patch.multiple(guard, RESOLVER=resolver, NSS=nss, SYSTEM_RESOLVER=public,
                                SYSTEM_NSS=nss):
                state = {"binds": [[resolver, alias], [nss, nss]]}
                self.assertFalse(guard.matches_resolver(state))
                state["resolver_files"] = guard.resolver_fingerprints()
                self.assertTrue(guard.matches_resolver(state))
                for path in (resolver, nss):
                    expected = path.read_bytes()
                    path.write_bytes(expected + b"# changed\n")
                    self.assertFalse(guard.matches_resolver(state))
                    path.write_bytes(expected)
                    self.assertTrue(guard.matches_resolver(state))
                public.unlink()
                public.symlink_to(other)
                self.assertFalse(guard.matches_resolver(state))

    def test_device_guard_uses_the_same_approved_traffic(self):
        profile = guard.Profile("under0", "b" * 64, (), (),
                                ("a" * 64 + "@192.0.2.2:3001,[2001:db8::2]:3002",), self.uid)
        batch = profile.filter("c" * 32)
        self.assertIn('hook egress device "under0"', batch)
        self.assertEqual(batch.count("policy drop;"), 3)
        for endpoint in ("ip daddr 192.0.2.2 udp dport 3001", "ip6 daddr 2001:db8::2 tcp dport 3002"):
            rule = f'oifname "under0" meta skuid {self.uid} {endpoint} counter accept'
            self.assertEqual(batch.count(rule), 2)
        self.assertIn('udp sport 68 udp dport 67 counter drop', batch)
        with self.assertRaises(ValueError):
            profile.filter("")

    def test_both_firewall_tables_must_be_owned(self):
        with patch.object(guard, "command") as command:
            owner = "a" * 32
            for entry in ({}, {"comment": "unrelated"}):
                command.return_value.stdout = json.dumps({"nftables": [{"table": entry}]}).encode()
                with self.assertRaises(RuntimeError):
                    guard.owned_filter("netdev", owner)
            command.return_value.stdout = json.dumps({"nftables": [{"table": {"comment": owner}}]}).encode()
            command.reset_mock()
            guard.filter_fingerprint(owner)
            self.assertEqual([call.args[-2] for call in command.call_args_list], ["inet", "netdev"])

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
