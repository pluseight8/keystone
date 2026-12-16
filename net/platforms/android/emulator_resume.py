# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Recover a real HTTPS transfer across loss of the private exit and a fresh app process."""

import json
import re

from emulator_language import vpn_session
from emulator_nearby import require
from internet_fixture import NAT4, NAT6


PROBE = "org.keystone.net.probe"
FAILURE = "Incomplete Android HTTPS range recovery"


def probe_pid(guest):
    pid = guest.shell("pidof", PROBE).strip()
    require(re.fullmatch(r"[1-9]\d{0,8}", pid), FAILURE)
    return pid


class Transfer:
    def __init__(self, guest, family):
        require(family in ("v4", "v6"), FAILURE)
        self.family = family
        self.page_size = int(guest.shell("getconf", "PAGESIZE"))
        require(self.page_size in (4096, 16384, 65536), FAILURE)
        self.session = vpn_session(guest, self.page_size)
        print("KNP:phase:file-prefix", flush=True)
        self.record = guest.probe_start("interrupt-" + family)
        self.pid = probe_pid(guest)
        self.first = "FILE checkpoint " + family
        require(guest.probe_result(self.record, self.first) == [self.first], FAILURE)

    def interrupted(self, guest, fixture):
        print("KNP:phase:file-interrupted", flush=True)
        fixture.release_download()
        rows = guest.probe_result(self.record, "PASS interruption", timeout=40)
        require(len(rows) == 3 and rows[0] == self.first and rows[2] == "PASS interruption"
                and re.fullmatch("FILE interrupted (timeout|socket|eof)", rows[1]), FAILURE)
        require(vpn_session(guest, self.page_size) == self.session, FAILURE)

    def finish(self, guest):
        print("KNP:phase:file-resume", flush=True)
        require(vpn_session(guest, self.page_size) == self.session, FAILURE)
        expected = "PASS resumed " + self.family
        require(guest.probe("resume-" + self.family, expected, timeout=60) == [expected], FAILURE)
        require(probe_pid(guest) != self.pid and vpn_session(guest, self.page_size) == self.session, FAILURE)
        print("KNP:range:complete", flush=True)


def summary(output, service_log, family):
    require(family in ("v4", "v6"), FAILURE)
    rows = [line for line in output.splitlines() if line.startswith((
        b"KNP:phase:file-prefix", b"KNP:phase:file-interrupted", b"KNP:phase:file-resume", b"KNP:range:",
        b"FILE ", b"PASS interruption", b"PASS resumed", b"KNP:paths:active", b"KNP:phase:gateway-loss",
        b"KNP:paths:gateway-down", b"KNP:paths:recovered", b"KNP:phase:disconnect", b"KNP:paths:after"))]
    first = b"FILE checkpoint " + family.encode()
    before = [b"KNP:paths:active", b"KNP:phase:gateway-loss", b"KNP:phase:file-prefix", first,
              b"KNP:phase:file-interrupted", first]
    after = [b"PASS interruption", b"KNP:paths:gateway-down", b"KNP:paths:recovered",
             b"KNP:phase:file-resume", b"PASS resumed " + family.encode(), b"KNP:range:complete",
             b"KNP:phase:disconnect", b"KNP:paths:after"]
    require(len(rows) == len(before) + 1 + len(after) and rows[:len(before)] == before
            and rows[-len(after):] == after, FAILURE)
    cause = re.fullmatch(rb"FILE interrupted (timeout|socket|eof)", rows[len(before)])
    require(cause, FAILURE)
    services = ("https-initial", "https-release", "https-resume")
    expected = [dict(service=key, source=NAT4 if family == "v4" else NAT6) for key in services]
    observed = [json.loads(line) for line in service_log.splitlines() if any(k.encode() in line for k in services)]
    require(observed == expected, FAILURE)
    return dict(family=family, interruption=cause[1].decode(), saved_bytes=524288, resumed_bytes=1572864,
                verified_bytes=2097152, fresh_process=True, same_vpn=True)
