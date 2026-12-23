#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise local upgrades, interrupted preparation, menu recovery and removal."""

import errno
import hashlib
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tarfile
import tempfile
from unittest.mock import patch

import portable


def install(data, path):
    with path.open("rb") as stream:
        portable.manage(data, "install", path, hashlib.file_digest(stream, "sha256").hexdigest())


def reject(*args):
    try:
        portable.manage(*args)
    except ValueError:
        return
    raise AssertionError("an invalid change was accepted")


def interrupt(data, archive, point):
    extract = tarfile.TarFile.extract

    def partial(package, member, *args, **kwargs):
        extract(package, member, *args, **kwargs)
        if member.isfile():
            os._exit(77)

    def before_switch(source, target):
        assert target == data / "keystone-scope/current"
        assert source.is_symlink() and source.readlink() != target.readlink()
        os._exit(77)

    pid = os.fork()
    if pid == 0:
        try:
            if point == "extract":
                tarfile.TarFile.extract = partial
            else:
                Path.replace = before_switch
            install(data, archive)
        finally:
            os._exit(1)  # The selected interruption point was never reached.
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 77, point


def fail_sync(data, archive, point, old):
    current = data / "keystone-scope/current"
    fsync = os.fsync
    failure = OSError(errno.EIO, f"simulated sync failure at {point}")

    def fail(fd):
        mode = os.fstat(fd).st_mode
        if point == "file":
            selected = stat.S_ISREG(mode)
        elif point == "directory":
            selected = stat.S_ISDIR(mode) and Path(os.readlink(f"/proc/self/fd/{fd}")).name == "bin"
        else:
            selected = (os.path.samefile(fd, current.parent) and
                        (current.readlink() != old) == (point == "after-switch"))
        if selected:
            raise failure
        fsync(fd)

    with patch.object(os, "fsync", fail):
        try:
            install(data, archive)
        except OSError as error:
            assert error is failure
        else:
            raise AssertionError(f"missing sync at {point}")


def test_recovery(first, second):
    for point in ("extract", "switch", "file", "directory", "before-switch", "after-switch"):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "local data"
            current = data / "keystone-scope/current"
            menu = data / "applications" / portable.DESKTOP
            install(data, first)
            old = current.readlink()
            if point in ("extract", "switch"):
                interrupt(data, second, point)
                work, = data.glob(".keystone-scope-*")
                assert work.stat().st_mode & 0o077 == 0
                keep = work / "user-file"
                keep.write_bytes(b"keep")
            else:
                fail_sync(data, second, point, old)
                assert not list(data.glob(".keystone-scope-*"))
                keep = data / ".keystone-scope-unrelated"
                keep.write_bytes(b"keep")
            # A failed directory sync after replace may already expose the
            # complete new build. All earlier interruptions retain the old one.
            assert (current.readlink() != old) == (point == "after-switch")
            portable.manage(data, "check")
            assert menu.is_file()
            install(data, second)
            portable.manage(data, "check")
            assert current.readlink() != old
            portable.validate(current.parent / old)
            portable.manage(data, "remove")
            assert not current.parent.exists() and not menu.is_symlink()
            assert keep.read_bytes() == b"keep"
        print("PASS portable recovery", point)


def test(first, second, *, gtk):
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp) / "local data"
        profile = Path(tmp) / ".config/keystone/profile"
        profile.parent.mkdir(parents=True)
        profile.write_bytes(b"existing private fixture")
        current = data / "keystone-scope/current"
        menu = data / "applications" / portable.DESKTOP
        menu.parent.mkdir(parents=True)
        menu.write_bytes(b"existing launcher")
        reject(data, "install", first, "0" * 64)
        assert menu.read_bytes() == b"existing launcher"
        menu.unlink()
        install(data, first)
        old = current.resolve(strict=True)
        reject(data, "install", second, "0" * 64)
        assert current.resolve() == old
        install(data, second)
        assert current.resolve() != old
        portable.validate(old)
        menu.unlink()
        portable.manage(data, "check")
        assert menu.is_file() and str(current) in menu.read_text()
        commands = [shlex.split(line[5:]) for line in menu.read_text().splitlines()
                    if line.startswith("Exec=")]
        launcher = str(current / "usr/bin/keystone-scope")
        assert commands == [[launcher, "--connect"], [launcher]]
        assert not list(current.rglob("*.service"))
        if gtk:
            subprocess.run([
                sys.executable, Path(__file__).resolve().parents[1] / "client_gui_lab.py",
                "--installed", current / "usr/lib/keystone-scope",
                "--binary", current / "usr/bin/keystone-node", "--paced"
            ], check=True, timeout=120)
        portable.manage(data, "check")
        install(data, first)
        assert current.resolve() == old
        extra = old / "keep"
        extra.write_bytes(b"unexpected local data")
        reject(data, "remove")
        assert extra.is_file() and menu.is_file()
        extra.unlink()
        unknown = current.parent / "tmp-user-file"
        unknown.write_bytes(b"unrecognized")
        reject(data, "remove")
        assert unknown.read_bytes() == b"unrecognized" and menu.is_file()
        unknown.unlink()
        portable.manage(data, "remove")
        assert not menu.is_symlink() and not current.parent.exists()
        assert profile.read_bytes() == b"existing private fixture"
    print("PASS portable lifecycle")


def test_alias(first, second):
    with tempfile.TemporaryDirectory() as tmp:
        physical = Path(tmp) / "var/home"
        alias = Path(tmp) / "home"
        physical.mkdir(parents=True)
        alias.symlink_to("var/home")
        data = physical / "tester/.local/share"
        other = alias / "tester/.local/share"
        menu = data / "applications" / portable.DESKTOP
        current = data / "keystone-scope/current"
        install(other, first)
        old = current.resolve(strict=True)
        portable.manage(data, "check")
        install(data, second)
        assert current.resolve() != old
        assert menu.samefile(current / portable.DESKTOP)
        original = menu.readlink()
        for path in (current.resolve(), old, Path(tmp) / "unrelated/keystone-scope/current",
                     Path("../keystone-scope/current")):
            menu.unlink()
            menu.symlink_to(path / portable.DESKTOP)
            reject(other, "check")
            reject(other, "remove")
            assert menu.readlink() == path / portable.DESKTOP
        menu.unlink()
        menu.symlink_to(original)
        portable.manage(data, "remove")
        assert not menu.is_symlink()
    print("PASS portable home aliases and unrelated launcher refusal")


if __name__ == "__main__":
    first, second = map(Path, sys.argv[1:3])
    test(first, second, gtk="--gtk" in sys.argv[3:])
    test_alias(first, second)
    test_recovery(first, second)
