#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Run a verified Preview ZIP on Linux. Only sdk --download fetches tools. Only --install changes a device."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile


ANDROID = "net/platforms/android/"
TOOLS = tuple(ANDROID + name for name in ("preview_key.py", "install.py", "ui_payload.py"))
SDK_HELPER = ANDROID + "setup-linux.sh"
APK = "Keystone-Preview.apk"
INFO = "PREVIEW_SHA256"
MAX_APK = 64 * 1024 * 1024


def checked(archive, name, limit):
    entry = archive.getinfo(name)
    if (entry.compress_type != zipfile.ZIP_STORED or not 0 < entry.file_size <= limit
            or entry.file_size != entry.compress_size or entry.external_attr >> 16 != 0o100644):
        raise ValueError("Unexpected Preview ZIP entry")
    return archive.read(entry)


def unique_entries(archive):
    names = archive.namelist()
    if len(set(names)) != len(names):
        raise ValueError("Duplicate ZIP entry")


def unpack(archive, directory, prepare):
    # The user must authenticate the entire ZIP before launching Python.
    # Only fixed filenames go to disk, in a private directory for this run.
    unique_entries(archive)
    (directory / ANDROID).mkdir(parents=True)
    for tool in TOOLS:
        (directory / tool).write_bytes(checked(archive, tool, 1024 * 1024))
    if not prepare:
        return []
    pins = checked(archive, INFO, 130)
    if not re.fullmatch(rb"[a-f0-9]{64}\n[a-f0-9]{64}\n", pins):
        raise ValueError("Unexpected Preview fingerprints")
    digest, signer = pins.decode("ascii").splitlines()
    data = checked(archive, APK, MAX_APK)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Unexpected Preview APK")
    path = directory / APK
    path.write_bytes(data)
    return [str(path), "--sha256", digest, "--signer-sha256", signer]


def setup_sdk(archive, directory, options):
    # Keep SDK preparation separate from APK extraction, signing and ADB.
    unique_entries(archive)
    path = directory / "setup-linux.sh"
    path.write_bytes(checked(archive, SDK_HELPER, 64 * 1024))
    env = os.environ.copy()
    env.pop("BASH_ENV", None)
    env.pop("ENV", None)
    return subprocess.run(["bash", "--noprofile", "--norc", path, *options],
                          env=env, stdin=subprocess.DEVNULL).returncode


def main():
    # Leave destination selection, duplicate option rejection and all signer
    # and device checks in the same helper used by the tools-only archive.
    args = sys.argv[1:]
    if (len(args) >= 2 and args[0] == "sdk"
            and len(args) == {"--list": 2, "--download": 3, "--offline": 4}.get(args[1])):
        command, options = args[:1], args[1:]
    elif len(args) == 2 and args[0] == "init":
        command, options = args, []
    elif len(args) >= 5 and args[0] == "prepare" and re.fullmatch("[a-fA-F0-9]{64}", args[2]):
        command, options = args[:3], args[3:]
    else:
        parser = argparse.ArgumentParser(
            description=__doc__, allow_abbrev=False,
            usage="%(prog)s sdk (--list | --download NEW_DIRECTORY | --offline ARCHIVES NEW_DIRECTORY)\n"
                  "       %(prog)s init KEY.p12\n       %(prog)s prepare KEY.p12 PERSONAL_SIGNER_SHA256 "
                  "(--check-device SERIAL | --install SERIAL | --check-installed SERIAL | --output NEW.apk)")
        if args in (["--help"], ["-h"]):
            parser.print_help()
            return 0
        parser.error("Use sdk to prepare tools, init once or prepare with your signer and one destination.")
    os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="keystone-offline-") as work:
            directory = Path(work).resolve()
            with zipfile.ZipFile(sys.argv[0]) as archive:
                if command[0] == "sdk":
                    return setup_sdk(archive, directory, options)
                pinned = unpack(archive, directory, command[0] == "prepare")
            return subprocess.run([sys.executable, "-IB", directory / TOOLS[0],
                                   *command, *pinned, *options]).returncode
    except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        sys.exit("Could not run the Preview ZIP. Verify its SHA-256, required tools and free space.")


if __name__ == "__main__":
    sys.exit(main())
