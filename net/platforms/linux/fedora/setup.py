#!/usr/bin/python3 -IB
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check application isolation or build and install Keystone for the current desktop user."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "arch")]
import app_profile
import build_package
import ip_client
import participant
import portable


def require_commands(*names):
    missing = [name for name in names if not shutil.which(name)]
    if missing:
        raise ValueError("Missing commands: " + ", ".join(missing))


def runtime():
    if os.geteuid() == 0:
        raise ValueError("Run as the desktop user without sudo")
    if sys.version_info < (3, 12):
        raise ValueError("Use the system Python 3.12 or later")
    require_commands("unshare", "mount", "ip", "nft", "setpriv", "prlimit", "desktop-file-validate")
    try:
        import client_gui
    except (ImportError, ValueError, AttributeError) as error:
        raise ValueError("Install PyGObject, GTK 4 and libadwaita 1.5 or later") from error
    if client_gui.NM is None:
        print("libnm unavailable. Unknown network cost selects Economy.")
    if not shutil.which("tc"):
        print("tc unavailable. Manual upload pacing is disabled.")


def enrollment(state):
    """Check only the enrollment record and key metadata, never read or create a seed."""
    try:
        device = participant.registered_device(state)
    except participant.IdentityError:
        raise ValueError("Incomplete enrollment. Restore the original participant and enrollment together.") from None
    if device is None:
        return "No participant enrollment. Restore an existing identity before first connection."
    if not app_profile.has_device_key(device):
        raise ValueError("Registered key missing or unsafe. Restore the original identity before connecting.")
    return "Private enrollment and key metadata found. The worker verifies the device ID on connection."


# Runs after setpriv in the same child as an ordinary application. Never opens a network socket.
PROBE = """
import json, os, subprocess, sys
from pathlib import Path
for kind, original in zip(("net", "mnt"), sys.argv[1:], strict=True):
    if os.readlink("/proc/self/ns/" + kind) == original:
        sys.exit("Application did not receive a private namespace")
for family in ("-4", "-6"):
    routes = json.loads(subprocess.check_output(["ip", "-j", family, "route", "show", "default"]))
    if len(routes) != 1 or routes[0].get("dev") != "ks0":
        sys.exit("Unexpected application default route")
if Path("/etc/resolv.conf").read_text().split() != ["nameserver", "192.0.2.53"]:
    sys.exit("Unexpected private resolver")
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
if int(status["CapEff"], 16) or int(status["CapBnd"], 16) or int(status["NoNewPrivs"]) != 1:
    sys.exit("Application still has elevated privileges")
"""


def check_scope():
    if not Path("/dev/net/tun").is_char_device() or not os.access("/dev/net/tun", os.R_OK | os.W_OK):
        raise ValueError("The desktop user needs access to /dev/net/tun")
    namespaces = [os.readlink("/proc/self/ns/" + kind) for kind in ("net", "mnt")]
    app = [sys.executable, "-IB", "-c", PROBE, *namespaces]
    with ip_client.application_scope(["192.0.2.2", "2001:db8::2"], ["192.0.2.53"], 0, app) as (child, pair, _):
        pair.sendall(b"1")
        pair.close()
        if child.wait(timeout=15):
            raise RuntimeError("The isolated application check failed")


def source_revision():
    if build_package.output("git", "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Use a full clone for the package version")
    revision = build_package.output("git", "rev-parse", "--verify", "HEAD")
    if build_package.output("git", "status", "--porcelain", "--untracked-files=normal", "--", "net"):
        raise ValueError("Use a clean checkout. Preserve your changes before building.")
    return revision


def build(work, revision, offline):
    # Compile a private snapshot. Never pick up an executable from an existing target directory.
    archive = work / "source.tar"
    subprocess.run(["git", "archive", "-o", archive, revision, "net/Cargo.toml",
                    "net/Cargo.lock", "net/rust-toolchain.toml", "net/crates",
                    "net/platforms/android/native"], cwd=REPO, check=True)
    with tarfile.open(archive, "r:") as tree:
        tree.extractall(work / "source", filter="data")
    net = work / "source/net"
    version = tomllib.loads((net / "rust-toolchain.toml").read_text())["toolchain"]["channel"]
    os.environ.update(RUSTUP_TOOLCHAIN=version, RUSTUP_AUTO_INSTALL="0")
    if build_package.output("rustc", "--version").split()[1] != version:
        raise ValueError(f"Install Rust {version} before building")
    if not offline:
        subprocess.run(["cargo", "fetch", "--locked", "--target", build_package.TARGET], cwd=net, check=True)
    target = work / "target"
    subprocess.run(["cargo", "build", "--locked", "--offline", "--release", "--target-dir", target,
                    "--target", build_package.TARGET, "-p", "keystone-node", "--bin", "keystone-node"],
                   cwd=net, check=True)
    binary = target / build_package.TARGET / "release/keystone-node"
    digest = build_package.digest(binary)
    print("Worker SHA-256", digest, flush=True)
    return build_package.build(argparse.Namespace(
        binary=binary, worker_commit=revision, worker_sha256=digest, package_commit=revision,
        format="portable", output=work / "package", release=1,
    ))


def install(data, offline):
    if not data.is_absolute():
        raise ValueError("XDG_DATA_HOME must be absolute")
    if os.uname().machine != "x86_64":
        raise ValueError("This installer supports x86-64 Linux")
    require_commands("git", "tar", "rustc", "cargo", "cc")
    revision = source_revision()
    print("Building Keystone", revision, flush=True)
    with tempfile.TemporaryDirectory(prefix="keystone-build-") as directory:
        archive = build(Path(directory), revision, offline)
        digest = build_package.digest(archive)
        print("Portable package SHA-256", digest, flush=True)
        if source_revision() != revision:
            raise ValueError("Checkout changed during the build. Installation cancelled.")
        portable.manage(data, "install", archive, digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check the desktop, registration metadata and isolated application setup")
    installer = commands.add_parser("install", help="compile a clean revision and install for this user")
    installer.add_argument("--offline", action="store_true", help="use only previously cached Rust packages")
    args = parser.parse_args()
    try:
        runtime()
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        print(enrollment(state / "keystone/participant"), flush=True)
        if args.command == "doctor":
            check_scope()
            print("Private application TUN, IPv4, IPv6, DNS and privilege checks passed.")
        else:
            data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
            install(data, args.offline)
            print("Installed. Run doctor before connecting. No connection has been started.")
    except (OSError, ValueError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Keystone {args.command} failed: {error}\n")


if __name__ == "__main__":
    main()
