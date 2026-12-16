# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Upgrade a configured Preview on a disposable, isolated internet-test emulator."""

from pathlib import Path
import re
import subprocess
import sys

from emulator_language import vpn_session
from emulator_nearby import require
from install import PREVIEW


def verified(command, *, update=False, active=False):
    """Require the specific installer outcome. Never copy raw device output to the test log."""
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=360)
    rows = result.stdout.splitlines()
    version = rows and re.fullmatch(r"Verified org\.keystone\.net\.preview version code ([1-9][0-9]*)\.", rows[0])
    require(version, "Expected a verified Preview package")
    if active:
        reason = "Keystone VPN service is running. Keep the installed app and update after the session ends."
        require(result.returncode == 1 and len(rows) == 1 and result.stderr.splitlines() == [reason],
                "Expected the installer to refuse replacement during the VPN session")
    else:
        require(result.returncode == 0 and not result.stderr and
                rows[1:] == (["Update installed and verified."] if update else []),
                "Unexpected Preview installer result")
    return int(version[1])


def uid(guest):
    report = guest.shell("pm", "list", "packages", "-U", PREVIEW).strip()
    row = re.fullmatch(r"package:org\.keystone\.net\.preview uid:([0-9]+)", report)
    require(row, "Expected a single Preview UID")
    return row[1]


class PreviewUpgrade:
    def __init__(self, args, guest, old_hash):
        candidate, new_hash, signer = args.upgrade_preview
        require(guest.app == PREVIEW and re.fullmatch(r"emulator-[0-9]+", args.serial) and
                guest.adb == ["adb", "-P", str(args.adb_port), "-s", args.serial] and
                guest.shell("getprop", "ro.kernel.qemu").strip() == "1", "Expected the disposable Preview emulator")
        installer = [sys.executable, "-IB", str(Path(__file__).with_name("install.py")),
                     "--preview", "--signer-sha256", signer, "--sha256"]
        candidate_command = [*installer, new_hash, str(Path(candidate).resolve())]
        self.old = verified([*installer, old_hash, str(args.apk.resolve())])
        self.new = verified(candidate_command)
        require(self.old < self.new, "Expected a newer Preview from the same signer")
        target = [args.serial, "--adb-port", str(args.adb_port)]
        self.check = [*candidate_command, "--check-device", *target]
        self.command = [*candidate_command, "--install", *target]
        self.old_hash, self.new_hash = old_hash, new_hash.lower()

    def exercise(self, guest, node, controls, dns):
        print("KNP:phase:upgrade-active", flush=True)
        original = uid(guest)
        page = int(guest.shell("getconf", "PAGESIZE"))
        session = vpn_session(guest, page)
        guest.probe("suite", "PASS suite", timeout=60)
        controls.check(guest, "active")
        dns.check(guest, "active")
        require(verified(self.check, active=True) == self.new, "Unexpected device check candidate")
        guest.verify_apk(PREVIEW, self.old_hash)
        require(vpn_session(guest, page) == session, "Device check interrupted the original VPN")
        print("KNP:upgrade:device-check-refused", flush=True)
        require(verified(self.command, active=True) == self.new, "Unexpected replacement candidate")
        guest.verify_apk(PREVIEW, self.old_hash)
        guest.ready()
        require(vpn_session(guest, page) == session, "Refused update interrupted the original VPN")
        print("KNP:upgrade:active-refused", flush=True)

        print("KNP:phase:upgrade-stopped", flush=True)
        guest.start_app()
        guest.click("Disconnect", package=guest.app)
        guest.tunnel(False)
        controls.check(guest, "after")
        dns.check(guest, "after")
        require(verified(self.command, update=True) == self.new, "Unexpected installed Preview version")
        guest.verify_apk(PREVIEW, self.new_hash)
        require(uid(guest) == original, "Preview UID changed on update")
        guest.start_app()
        require(guest.device_id() == node, "Preview identity changed on update")
        guest.click("Done", package=guest.app)
        controls.check(guest, "before")
        dns.check(guest, "before")
        print("KNP:upgrade:identity-preserved", flush=True)

        # No setup code, field edits or additional trust prompts. The normal
        # fixture then verifies every profile field and repeats the outage.
        print("KNP:phase:upgrade-connect", flush=True)
        guest.start_app()
        guest.click("Connect", package=guest.app)
        guest.tunnel(True)
        guest.ready()
        print(f"KNP:upgrade:connected:{self.old}:{self.new}", flush=True)
