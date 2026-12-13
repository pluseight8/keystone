"""GTK participant backend tests. The synthetic CLI never opens a socket."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import participant


PEER = "a" * 64
CONTACT = f"KNPPEER1|{PEER}|192.0.2.3|443"
OTHER = f"KNPPEER1|{'b' * 64}|2001:db8::2|65535"
LINK = f"{PEER}@10.4.0.3:45718"
LOCAL = "1" * 64 + "@192.168.3.8:45718"


class ContactTest(unittest.TestCase):
    def test_only_exact_private_link_addresses(self):
        for ip in ("10.0.0.2", "172.16.0.9", "172.31.0.1", "192.168.1.1"):
            self.assertEqual(participant.link_address(f"{PEER}@{ip}:45718"), ip)
        for ip in ("::1", "localhost", "172.15.0.1", "172.32.0.2", "192.0.2.1",
                   "127.0.0.1", "10.0.0.255", "10.0.0.0", "10.0.00.8", "10.0.2.1%3"):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                participant.link_address(f"{PEER}@{ip}:45718")
        for invalid in (None, 42, LINK.upper(), LINK + "\n", LINK[1:], " " + LINK, LINK[:-1],
                        LINK.replace("45718", "443"), CONTACT):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                participant.link_address(invalid)

    def test_numeric_endpoint(self):
        self.assertEqual(participant.parse_contact(CONTACT + "\n"), (PEER, "192.0.2.3", 443))
        self.assertEqual(participant.parse_contact(OTHER), ("b" * 64, "2001:db8::2", 65535))

    def test_refuse_noncanonical_input(self):
        for value in (None, "", CONTACT + "\r\n", CONTACT + "\n\n", CONTACT.upper(),
                      CONTACT[1:], CONTACT + "|", CONTACT + " " * 128,
                      CONTACT.replace(PEER, "f" * 63), CONTACT.replace("443", "４４３")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                participant.parse_contact(value)
        for value in ("0", "00", "01", "-1", "+1", "65536", "1.0", " 80", "1;true"):
            with self.subTest(port=value), self.assertRaises(ValueError):
                participant.parse_contact(CONTACT.replace("443", value))
        for value in ("localhost", "127.1.2.3", "::1", "0.0.0.0", "::", "224.1.1.1",
                      "ff02::1", "169.254.10.1", "fe80::1", "fd00::1%1", "[fd00::1]",
                      "::ffff:192.0.2.3", "192.0.2.3:123"):
            with self.subTest(address=value), self.assertRaises(ValueError):
                participant.parse_contact(CONTACT.replace("192.0.2.3", value))


class ParticipantTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "participant"
        self.binary = root / "worker"
        self.calls = root / "calls"
        self.binary.write_text(f"#!{sys.executable} -B\n" + r"""
import json, signal, sys
from pathlib import Path
root = Path(__file__).parent
cmd, option, state, *extra = sys.argv[1:]
assert option == "--state-dir"
with (root / "calls").open("a") as out:
    print(json.dumps([cmd, state, *extra]), file=out)
public = Path(state) / "synthetic-id"
if cmd == "keygen":
    public.write_text("1" * 64)
if cmd in ("keygen", "device-id"):
    print(json.dumps({"node_id": public.read_text()}))
elif cmd == "join":
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    for state, count in (("connecting",0), ("connecting",0), ("connected",1),
                         ("connected",2), ("reconnecting",0)):
        print(json.dumps({"state": state, "neighbors": count}), flush=True)
    signal.pause()
else:
    sys.exit(1)
""")
        self.binary.chmod(0o700)

    def commands(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def connect(self, contact=None, **options):
        stop = threading.Event()
        observed = []

        def deliver(state, count):
            observed.append((state, count))
            if state == "reconnecting":
                stop.set()

        participant.run(self.binary, self.state, contact, stop, deliver, **options)
        self.assertEqual(observed, [("connecting", 0), ("connected", 1),
                                    ("connected", 2), ("reconnecting", 0)])

    def test_vpn_requires_a_peer_and_a_live_interface_before_enrollment(self):
        import vpn_underlay
        with self.assertRaises(ValueError):
            self.connect(vpn="tun0@2")
        with mock.patch.object(vpn_underlay, "detect", return_value="tun0@2"), \
                mock.patch.object(vpn_underlay, "alive", return_value=False):
            with self.assertRaises(vpn_underlay.Unavailable):
                self.connect(CONTACT, vpn="tun0@2")
        self.assertFalse(self.calls.exists())
        with mock.patch.object(vpn_underlay, "detect", return_value="tun0@2"), \
                mock.patch.object(vpn_underlay, "alive", return_value=True), \
                mock.patch.object(vpn_underlay, "require_route") as route:
            route.side_effect = vpn_underlay.Unavailable
            with self.assertRaises(vpn_underlay.Unavailable):
                self.connect(CONTACT, vpn="tun0@2")
            self.assertFalse(self.calls.exists())
            route.side_effect = None
            self.connect(CONTACT, vpn="tun0@2")
            route.assert_called_with("tun0@2", "192.0.2.3")
        self.assertEqual(self.commands()[-1], ["join", str(self.state), "--contact",
                         f"{PEER}@-,192.0.2.3:443", "--vpn-interface", "tun0@2"])

    def test_link_requires_enrollment_and_never_replaces_a_contact(self):
        with self.assertRaises(participant.IdentityError):
            self.connect(link_peer=LINK)
        self.assertFalse(self.calls.exists())
        self.connect(CONTACT)
        with mock.patch.object(participant, "_local_address", return_value="192.168.3.8"):
            self.assertEqual(participant.local_link(self.state), LOCAL)
            self.connect(link_peer=LINK, expected_link=LOCAL)
            self.assertEqual(self.commands()[-1], ["join", str(self.state), "--link-peer", LINK])
            self.assertEqual(participant.registered_peer(self.state), PEER)
            before = self.commands()
            for other in (LOCAL, LINK.replace("10.4.0.3", "192.168.3.8"),
                          LINK.replace(PEER, "1" * 64), CONTACT):
                with self.assertRaises(ValueError):
                    self.connect(link_peer=other)
            with self.assertRaises(ValueError):
                self.connect(CONTACT, link_peer=LINK)
            with self.assertRaises(ValueError):
                self.connect(link_peer=LINK, expected_link=LOCAL.replace(".8:", ".9:"))
            self.assertEqual(self.commands(), before)
        self.connect()
        self.assertEqual(self.commands()[-1], ["join", str(self.state)])
        self.assertNotIn("10.4.0.3", self.state.with_suffix(".enrollment").read_text())

    def test_first_click_local_then_pin_then_local(self):
        self.assertIsNone(participant.registered_peer(self.state))
        self.assertIsNone(participant.registered_device(self.state))
        self.connect()
        self.assertEqual(participant.registered_device(self.state), self.state)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.state.with_suffix(".enrollment").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.commands()[-1], ["join", str(self.state)])
        self.connect(CONTACT)
        self.assertEqual(self.commands()[-1], ["join", str(self.state), "--contact",
                                                f"{PEER}@-,192.0.2.3:443"])
        self.connect("")
        self.assertEqual(participant.registered_peer(self.state), PEER)
        self.assertEqual([cmd[0] for cmd in self.commands()].count("keygen"), 1)

    def test_pin_change_requires_exact_previous_peer(self):
        self.connect(CONTACT)
        for old in (None, "0" * 64):
            with self.assertRaises(participant.IdentityError):
                self.connect(OTHER, replace_peer=old)
        self.assertEqual(participant.registered_peer(self.state), PEER)
        self.connect(OTHER, replace_peer=PEER)
        self.assertEqual(self.commands()[-1][-1], "b" * 64 + "@-,[2001:db8::2]:65535")
        self.assertEqual(participant.registered_peer(self.state), "b" * 64)

    def test_never_replace_a_missing_or_changed_identity(self):
        self.connect(CONTACT)
        public = self.state / "synthetic-id"
        public.unlink()
        with self.assertRaises(participant.IdentityError):
            self.connect()
        self.assertFalse(public.exists())
        public.write_text("2" * 64)
        with self.assertRaises(participant.IdentityError):
            self.connect()
        self.state.rename(self.state.with_name("backup"))
        with self.assertRaises(participant.IdentityError):
            self.connect()
        self.assertFalse(self.state.exists())
        self.assertEqual([cmd[0] for cmd in self.commands()],
                         ["keygen", "device-id", "join", "device-id", "device-id"])

    def test_previous_device_only_by_explicit_selection(self):
        previous = self.state.with_name("original")
        previous.mkdir(mode=0o700)
        with self.assertRaises(participant.IdentityError):
            self.connect(existing_device=previous)
        self.assertFalse(self.state.exists())
        (previous / "synthetic-id").write_text("3" * 64)
        self.connect(existing_device=previous)
        self.connect()
        self.assertEqual(participant.registered_device(self.state), previous)
        self.assertEqual(self.commands()[-1], ["join", str(previous)])
        self.assertFalse(any(cmd[0] == "keygen" for cmd in self.commands()))
        self.assertEqual(list(previous.iterdir()), [previous / "synthetic-id"])

    def test_malformed_or_missing_record_requires_recovery(self):
        self.connect()
        marker = self.state.with_suffix(".enrollment")
        marker.chmod(0o644)
        with self.assertRaises(participant.IdentityError):
            self.connect()
        marker.chmod(0o600)
        marker.write_text("{}")
        with self.assertRaises(participant.IdentityError):
            participant.registered_peer(self.state)
        marker.unlink()
        with self.assertRaises(participant.IdentityError):
            self.connect()
        self.assertEqual(len(self.commands()), 3)

    def test_stop_before_start_and_invalid_contact_leave_no_state(self):
        stop = threading.Event()
        stop.set()
        participant.run(self.binary, self.state, None, stop, self.fail)
        with self.assertRaises(ValueError):
            self.connect("bad contact")
        self.assertFalse(self.state.exists())
        self.assertFalse(self.calls.exists())

    def test_invalid_or_stale_heartbeat_stops_monitor(self):
        for line in (b"{}", b"broken", b'{"state":"connected","neighbors":0}',
                     b'{"state":"connected","neighbors":true}',
                     b'{"state":"connecting","neighbors":1}',
                     b'{"state":"reconnecting","neighbors":-1}'):
            with self.subTest(line=line), self.assertRaises(participant.WorkerError):
                participant._status(line)
        with mock.patch.object(participant, "_HEARTBEAT_TIMEOUT", 0):
            with self.assertRaises(participant.WorkerError):
                self.connect()


if __name__ == "__main__":
    unittest.main()
