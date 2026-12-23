#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Install a verified local scoped build in the current user's desktop session."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

DESKTOP = "org.keystone.Network.Scope.desktop"
HEX = re.compile("[0-9a-f]{64}")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def fingerprint(directory):
    """Include modes and names so removal cannot discard added user files."""
    digest = hashlib.sha256()
    def contents(root):
        for item in sorted(root.iterdir()):
            yield item
            if stat.S_ISDIR(item.lstat().st_mode):
                yield from contents(item)

    for path in contents(directory):
        mode = path.lstat().st_mode
        check(stat.S_ISREG(mode) or stat.S_ISDIR(mode), "unexpected file type")
        digest.update(os.fsencode(path.relative_to(directory)) + b"\0")
        digest.update(mode.to_bytes(4, "big"))
        if stat.S_ISREG(mode):
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def validate(directory):
    check(HEX.fullmatch(directory.name) and not directory.is_symlink() and directory.is_dir()
          and fingerprint(directory) == directory.name, "unknown or modified release, kept intact")


def sync_directory(directory):
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_release(directory):
    """Flush the fingerprinted files and their containing directories bottom up."""
    for path in directory.iterdir():
        if stat.S_ISDIR(path.lstat().st_mode):
            sync_release(path)
        else:
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
    sync_directory(directory)


def smoke(directory):
    for tool in ("unshare", "mount", "ip", "nft", "setpriv", "prlimit"):
        check(shutil.which(tool), f"missing runtime command {tool}")
    for command in ("keystone-scope", "keystone-scope-profile"):
        subprocess.run([directory / "usr/bin" / command, "--help"],
                       check=True, stdout=subprocess.DEVNULL, timeout=15)
    subprocess.run([directory / "usr/bin/keystone-node", "test-vectors"],
                   check=True, stdout=subprocess.DEVNULL, timeout=15)


def prepare(stage, current, archive, expected):
    check(HEX.fullmatch(expected), "expected a lowercase SHA-256")
    with tempfile.TemporaryFile(dir=stage.parent) as frozen:
        with archive.open("rb") as source:
            shutil.copyfileobj(source, frozen)
        frozen.seek(0)
        check(hashlib.file_digest(frozen, "sha256").hexdigest() == expected,
              "archive digest mismatch")
        frozen.seek(0)
        with tarfile.open(fileobj=frozen, mode="r:") as package:
            for member in package:
                parts = Path(member.name).parts
                check((member.isfile() or member.isdir()) and
                      parts[:1] == ("usr",) and ".." not in parts, "unexpected archive entry")
                package.extract(member, stage, filter="data")
    build = json.loads((stage / "usr/share/keystone-scope/BUILD.json").read_text())
    check(build.get("format") == "portable", "expected a portable build")
    command = str(current / "usr/bin/keystone-scope")
    check(re.fullmatch(r"[/\w. +@-]+", command), "unsupported desktop command path")
    executable = f'"{command}"' if " " in command else command
    template = (stage / "usr/share/applications" / DESKTOP).read_text()
    desktop = stage / DESKTOP
    desktop.write_text(template.replace("TryExec=/usr/bin/keystone-scope\n", "")
                       .replace("Exec=/usr/bin/keystone-scope --connect\n", f"Exec={executable} --connect\n")
                       .replace("Exec=/usr/bin/keystone-scope\n", f"Exec={executable}\n"))
    subprocess.run(["desktop-file-validate", desktop], check=True)
    smoke(stage)


def managed_launcher(desktop, data):
    if not desktop.is_symlink():
        return False
    target = desktop.readlink()
    # On Atomic desktops the same home can appear as /home or /var/home.
    # Only the data directory may have an alias. Keep the selector literal,
    # even when another symlink happens to resolve to today's release.
    return (target.is_absolute() and ".." not in target.parts
            and target.parts[-3:] == ("keystone-scope", "current", DESKTOP)
            and target.parents[2].resolve() == data.resolve())


def manage(data, operation, archive=None, expected=None):
    root = data / "keystone-scope"
    desktop = data / "applications" / DESKTOP
    current = root / "current"
    if operation == "install":
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        desktop.parent.mkdir(parents=True, exist_ok=True)
    info = root.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
          and not info.st_mode & 0o077, "expected private, owned installation directory")
    lock = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.lexists(desktop):
            check(managed_launcher(desktop, data), "another desktop entry already exists")
        if os.path.lexists(current):
            check(current.is_symlink() and HEX.fullmatch(str(current.readlink())),
                  "unrecognized current release")
        if operation == "remove":
            releases = [p for p in root.iterdir() if p != current]
            for release in releases:
                validate(release)
            if os.path.lexists(desktop):
                desktop.unlink()
                sync_directory(desktop.parent)
            current.unlink(missing_ok=True)
            os.fsync(lock)
            for release in releases:
                shutil.rmtree(release)
            root.rmdir()
            sync_directory(data)
            return
        if operation == "install":
            # A killed installer can leave its private work behind. Keep it
            # outside the release set and never sweep other temporary trees.
            with tempfile.TemporaryDirectory(dir=data, prefix=".keystone-scope-") as work:
                stage = Path(work) / "stage"
                stage.mkdir(mode=0o700)
                prepare(stage, current, archive, expected)
                dest = root / fingerprint(stage)
                if os.path.lexists(dest):
                    validate(dest)
                    sync_release(dest)
                else:
                    sync_release(stage)
                    stage.rename(dest)
                link = Path(work) / "next"
                link.symlink_to(dest.name)
                # Persist the release before switching. Both renames cross
                # directories, so flush both sides of the selector change.
                sync_directory(work)
                os.fsync(lock)
                sync_directory(data)
                link.replace(current)
                os.fsync(lock)
                sync_directory(work)
            sync_directory(data)
        validate(root / current.readlink())
        smoke(current)
        if not os.path.lexists(desktop):
            desktop.symlink_to(current / DESKTOP)
        sync_directory(desktop.parent)
        print(current / "usr/bin/keystone-scope")
    finally:
        os.close(lock)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    install = commands.add_parser("install", help="install or switch to a trusted local build")
    install.add_argument("archive", type=Path)
    install.add_argument("--sha256", required=True)
    commands.add_parser("check", help="check the current release and restore a missing launcher")
    commands.add_parser("remove", help="remove unchanged releases and the managed menu entry")
    args = parser.parse_args()
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not data.is_absolute():
        parser.error("XDG_DATA_HOME must be absolute")
    try:
        manage(data, args.operation, getattr(args, "archive", None), getattr(args, "sha256", None))
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Keystone installation failed: {error}\n")
