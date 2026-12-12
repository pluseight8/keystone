#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise two local builds, a rejected upgrade, menu recovery and clean removal."""

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile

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
        portable.manage(data, "remove")
        assert not menu.is_symlink() and not current.parent.exists()
        assert profile.read_bytes() == b"existing private fixture"
    print("PASS portable lifecycle")


if __name__ == "__main__":
    test(Path(sys.argv[1]), Path(sys.argv[2]), gtk="--gtk" in sys.argv[3:])
