#!/usr/bin/python3 -IB
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Run the generated installer with two real releases in a disposable home."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bundle
import portable


def package(archive, output):
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    bundle.build(archive, digest, output)


def test(first, second, home):
    data = home / "data"
    current = data / "keystone-scope/current"
    menu = data / "applications" / portable.DESKTOP
    bad = home / "bad.run"
    one = home / "Keystone Installer.run"
    two = home / "Update.run"
    try:
        bundle.build(first, "0" * 64, bad)
    except ValueError:
        assert not bad.exists()
    else:
        raise AssertionError("incorrect digest accepted")
    package(first, one)
    package(second, two)
    package(first, bad)
    assert bad.read_bytes() == one.read_bytes()
    try:
        package(second, one)
    except FileExistsError:
        pass
    else:
        raise AssertionError("overwrote a previous installer")
    # Change the packed digest while preserving a readable ZIP directory.
    with zipfile.ZipFile(bad) as z:
        files = {name: z.read(name) for name in z.namelist()}
    files["payload.sha256"] = b"0" * 64
    with bad.open("wb") as stream:
        stream.write(one.read_bytes().split(b"\n", 1)[0] + b"\n")
        with zipfile.ZipFile(stream, "w") as z:
            for name, content in files.items():
                z.writestr(name, content)

    # package_lab runs as root inside a container. Execute only as nobody there.
    credentials = {}
    if os.geteuid() == 0:
        credentials = dict(user=65534, group=65534, extra_groups=[])
        for path in (home, one, two, bad):
            os.chown(path, 65534, 65534)
    (home / "portable.py").write_text("raise RuntimeError('unexpected import')\n")
    env = dict(PATH="/usr/bin:/usr/sbin", HOME=str(home), XDG_DATA_HOME=str(data), PYTHONPATH=str(home))

    def run(installer, valid=True):
        result = subprocess.run([installer], env=env, cwd=home, timeout=60, **credentials,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if valid:
            result.check_returncode()
            assert menu.is_symlink() and menu.resolve().is_file()
            return current.readlink()
        assert result.returncode and b"archive digest mismatch" in result.stderr

    original = run(one)
    assert run(one) == original
    updated = run(two)
    assert updated != original
    run(bad, valid=False)
    assert current.readlink() == updated
    assert run(one) == original
    assert not (home / ".local/state/keystone").exists()
    print("PASS offline installer, repeat install, upgrade, bad digest and rollback")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        test(Path(sys.argv[1]), Path(sys.argv[2]), Path(work))
