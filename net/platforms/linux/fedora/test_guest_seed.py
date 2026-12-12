#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify Fedora NoCloud media without executing any of the guest commands."""

import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile

import pycdlib

LINUX = Path(__file__).resolve().parents[1]


def read(iso, name):
    dest = io.BytesIO()
    iso.get_file_from_iso_fp(dest, rr_path="/" + name)
    return dest.getvalue()


def verify(binary, folder):
    target = folder / "test.iso"
    command = [sys.executable, "-B", LINUX / "vm_seed.py", "--binary", binary,
               "--fedora-cloud", "--output", target]
    for unsupported in ("--check-managed-underlay", "--check-network-manager"):
        trial = subprocess.run([*command, unsupported], capture_output=True)
        assert trial.returncode == 2 and not target.exists()
    for flags in ([], ["--check-boot-lockdown"], ["--check-fixed-network-manager"]):
        boot = "--check-boot-lockdown" in flags
        subprocess.run(command + flags, check=True)
        iso = pycdlib.PyCdlib()
        iso.open(str(target))
        try:
            assert read(iso, "knp-fedora-cloud") == b""
            assert read(iso, "keystone-node") == binary.read_bytes()
            assert read(iso, "system_client.py") == (LINUX / "system_client.py").read_bytes()
            assert read(iso, "network-config") == b"version: 2\nethernets: {}\n"
            shell = read(iso, "test.sh")
            subprocess.run(["bash", "-n"], input=shell, check=True)
            assert b'test "$(getenforce)" = Enforcing' in shell
            names = next(iso.walk(rr_path="/"))[2]
            assert not any(name.endswith((".deb", ".rpm")) for name in names)
            assert ("knp-boot-proof.service" in names) == boot
            assert ("knp-fixed-nm-acceptance" in names) == ("--check-fixed-network-manager" in flags)
            assert "knp-nm-acceptance" not in names
            if boot:
                service = read(iso, "knp-boot-proof.service")
                assert b"--boot-lockdown --fedora-cloud" in service
                assert b"KNP_VM_BOOT_FINISHED=0" in service
        finally:
            iso.close()
        digest = hashlib.sha256(target.read_bytes()).digest()
        assert subprocess.run(command, capture_output=True).returncode == 2
        assert hashlib.sha256(target.read_bytes()).digest() == digest
        target.unlink()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(work))
    print("PASS Fedora lifecycle, fixed NetworkManager and reboot media, guest not started")
