"""GTK participant backend tests. The synthetic CLI never opens a socket."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import participant
import vpn_underlay


PEER = "a" * 64
CONTACT = f"KNPPEER1|{PEER}|192.0.2.3|443"
OTHER = f"KNPPEER1|{'b' * 64}|2001:db8::2|65535"
ALTERNATE = CONTACT.replace("192.0.2.3", "192.0.2.4")
VPN = "tun0@2"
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

    def test_ordered_contact_list_is_bounded_and_unambiguous(self):
        codes = [CONTACT, ALTERNATE, OTHER] + [CONTACT.replace("443", str(n)) for n in range(1, 6)]
        text = "\n".join(codes)
        self.assertEqual(participant.parse_contacts(text + "\n"), list(map(participant.parse_contact, codes)))
        for invalid in (None, "", CONTACT + "\n\n", CONTACT + "\r\n" + OTHER,
                        "\n" + CONTACT, text + "\n" + CONTACT.replace("443", "6"),
                        CONTACT + "\n" + CONTACT, OTHER + "\n" + OTHER.replace("::2", "::02")):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                participant.parse_contacts(invalid)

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
import json, signal, sys, time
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
    plan = root / "plan"
    if extra and plan.exists():
        mode = json.loads(plan.read_text()).get(extra[1])
        if mode == "fail":
            sys.exit(1)
        if mode == "exit-after-connection":
            print(json.dumps({"state": "connected", "neighbors": 1}), flush=True)
            time.sleep(0.1)
            sys.exit(1)
        while mode == "wait":
            print(json.dumps({"state": "connecting", "neighbors": 0}), flush=True)
            time.sleep(0.03)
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

    def vpn(self):
        detect = self.enterContext(mock.patch.object(vpn_underlay, "detect", return_value=VPN))
        alive = self.enterContext(mock.patch.object(vpn_underlay, "alive", return_value=True))
        route = self.enterContext(mock.patch.object(vpn_underlay, "require_route"))
        return detect, alive, route

    def plan(self, outcomes):
        commands = {participant._arguments(*participant.parse_contact(code))[1]: outcome
                    for code, outcome in outcomes.items()}
        (self.binary.parent / "plan").write_text(json.dumps(commands))

    def joins(self):
        return [cmd[3] for cmd in self.commands() if cmd[0] == "join" and len(cmd) > 3]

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

    def test_join_refuses_lost_tunnel_before_spawn(self):
        stop = threading.Event()
        deliver = mock.Mock()
        with mock.patch.object(vpn_underlay, "alive", return_value=False), \
                mock.patch.object(participant.subprocess, "Popen") as spawn, \
                mock.patch.object(participant, "_observe"):
            with self.assertRaises(vpn_underlay.Unavailable):
                participant._join(self.binary, self.state, [], stop, deliver, VPN)
            spawn.assert_not_called()
            deliver.assert_not_called()

    def test_vpn_requires_a_peer_and_a_live_interface_before_enrollment(self):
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

    def test_list_needs_explicit_approval_of_all_pins_addresses_ports_and_order(self):
        text = CONTACT + "\n" + OTHER
        allowed = tuple(participant.parse_contacts(text))
        for wrong in (None, True, allowed[::-1], allowed[:1], (CONTACT, OTHER),
                      tuple(participant.parse_contacts(ALTERNATE + "\n" + OTHER)),
                      tuple(participant.parse_contacts(text.replace("443", "444")))):
            with self.assertRaises(participant.IdentityError):
                self.connect(text, vpn=VPN, approved_contacts=wrong)
        with self.assertRaises(ValueError):
            self.connect(text, approved_contacts=allowed)
        with self.assertRaises(ValueError):
            self.connect(text, vpn=VPN, approved_contacts=allowed, link_peer=LINK)
        self.assertFalse(self.calls.exists())

    def test_vpn_omits_wrong_route_and_uses_another_address_for_same_peer(self):
        detect, _, route = self.vpn()
        text = CONTACT + "\n" + ALTERNATE
        approved = tuple(participant.parse_contacts(text))
        route.side_effect = vpn_underlay.Unavailable
        with self.assertRaises(vpn_underlay.Unavailable):
            self.connect(text, vpn=VPN, approved_contacts=approved)
        self.assertFalse(self.calls.exists())
        detect.reset_mock()
        route.side_effect = [vpn_underlay.Unavailable, None, None]
        self.connect(text, vpn=VPN, approved_contacts=approved)
        detect.assert_called_once_with(VPN, required=True)
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.4:443"])
        self.assertEqual(participant.registered_peer(self.state), PEER)

    def test_first_confirmation_timeout_is_independent_of_connecting_heartbeats(self):
        detect, _, _ = self.vpn()
        self.plan({CONTACT: "wait"})
        text = CONTACT + "\n" + OTHER
        stop = threading.Event()
        pins = []

        def deliver(status, count):
            pins.append((status, participant.registered_peer(self.state)))
            if status == "reconnecting":
                stop.set()

        timer = threading.Timer(4, stop.set)
        timer.start()
        try:
            with mock.patch.object(participant, "_CONTACT_TIMEOUT", 0.35):
                participant.run(self.binary, self.state, text, stop, deliver, vpn=VPN,
                                approved_contacts=tuple(participant.parse_contacts(text)))
        finally:
            timer.cancel()
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.3:443", "b" * 64 + "@-,[2001:db8::2]:65535"])
        self.assertEqual([cmd[0] for cmd in self.commands()].count("keygen"), 1)
        self.assertIn(("connecting", None), pins)
        self.assertIn(("connected", "b" * 64), pins)
        self.assertNotIn(PEER, [pin for _, pin in pins])
        detect.assert_called_once_with(VPN, required=True)

    def test_failed_contacts_never_change_existing_or_first_registration(self):
        self.vpn()
        self.plan({CONTACT: "fail", OTHER: "fail"})
        with self.assertRaises(participant.WorkerError):
            self.connect(CONTACT, vpn=VPN)
        self.assertIsNone(participant.registered_peer(self.state))
        self.plan({})
        self.connect(CONTACT, vpn=VPN)
        self.plan({CONTACT: "fail", OTHER: "fail"})
        saved = participant._registered(self.state)
        with self.assertRaises(participant.WorkerError):
            self.connect(OTHER, vpn=VPN, replace_peer=PEER)
        text = OTHER + "\n" + CONTACT
        with self.assertRaises(participant.WorkerError):
            self.connect(text, vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        self.assertEqual(participant._registered(self.state), saved)
        self.assertEqual([cmd[0] for cmd in self.commands()].count("keygen"), 1)

    def test_changing_a_pin_outside_the_set_needs_previous_approval(self):
        self.vpn()
        self.connect(CONTACT, vpn=VPN)
        text = OTHER + "\n" + OTHER.replace("65535", "443")
        approved = tuple(participant.parse_contacts(text))
        with self.assertRaises(participant.IdentityError):
            self.connect(text, vpn=VPN, approved_contacts=approved)
        self.connect(text, vpn=VPN, approved_contacts=approved, replace_peer=PEER)
        self.assertEqual(participant.registered_peer(self.state), "b" * 64)
        text = CONTACT + "\n" + OTHER
        self.connect(text, vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        self.assertEqual(participant.registered_peer(self.state), PEER)

    def test_no_next_contact_after_first_session_ends(self):
        self.vpn()
        self.plan({CONTACT: "exit-after-connection"})
        text = CONTACT + "\n" + OTHER
        with self.assertRaises(participant.WorkerError):
            self.connect(text, vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.3:443"])
        self.assertEqual(participant.registered_peer(self.state), PEER)

    def test_route_lost_at_confirmation_does_not_save_or_switch(self):
        _, _, route = self.vpn()
        route.side_effect = [None, vpn_underlay.Unavailable]
        text = CONTACT + "\n" + OTHER
        with self.assertRaises(vpn_underlay.Unavailable):
            self.connect(text, vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.3:443"])
        self.assertIsNone(participant.registered_peer(self.state))

    def test_device_is_rechecked_before_next_attempt(self):
        _, _, route = self.vpn()
        self.plan({CONTACT: "fail"})
        text = CONTACT + "\n" + OTHER

        def change_device(key, host):
            if host == "2001:db8::2":
                (self.state / "synthetic-id").write_text("3" * 64)

        route.side_effect = change_device
        with self.assertRaises(participant.IdentityError):
            self.connect(text, vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.3:443"])
        self.assertIsNone(participant.registered_peer(self.state))
        self.assertEqual([cmd[0] for cmd in self.commands()].count("keygen"), 1)

    def test_cancel_or_vpn_loss_stops_unconfirmed_search(self):
        _, alive, _ = self.vpn()
        self.plan({CONTACT: "wait"})
        text = CONTACT + "\n" + OTHER
        options = dict(vpn=VPN, approved_contacts=tuple(participant.parse_contacts(text)))
        stop = threading.Event()
        participant.run(self.binary, self.state, text, stop, lambda *_: stop.set(), **options)
        self.assertEqual(len(self.joins()), 1)

        def disconnect(*_):
            alive.return_value = False

        with self.assertRaises(vpn_underlay.Unavailable):
            participant.run(self.binary, self.state, text, threading.Event(), disconnect, **options)
        self.assertEqual(self.joins(), [f"{PEER}@-,192.0.2.3:443"] * 2)
        self.assertIsNone(participant.registered_peer(self.state))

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
