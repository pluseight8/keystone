#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Create a local Android Preview test signer or sign the builder's aligned Preview."""

import argparse
import getpass
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import warnings


ALIAS = "keystone-preview"
ROOT = Path(__file__).resolve().parents[3]


class Refused(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def private_path(path, *, creating):
    require(path.suffix == ".p12" and not path.is_symlink(), "Choose a private .p12 file, without a symlink.")
    directory = path.parent.resolve()
    require(not directory.is_relative_to(ROOT), "Keep signing material outside the checkout.")
    if creating:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    require(info.st_uid == os.geteuid() and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o077,
            "Use your own private directory with mode 0700.")
    key = directory / path.name
    if creating:
        require(not os.path.lexists(key), "An entry already exists. Keep your original key.")
    else:
        info = key.lstat()
        require(info.st_uid == os.geteuid() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not info.st_mode & 0o077, "Use a private key file owned by your account.")
    return key


def read_password(confirm):
    # Never let getpass fall back to echoing input in a redirected terminal.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Preview keystore password: ")
        require(password.isascii() and password.isprintable() and len(password) >= 12,
                "Use a passphrase of at least 12 printable ASCII characters.")
        if confirm:
            require(password == getpass.getpass("Repeat password: "), "Passwords do not match.")
        return password.encode("ascii")


def keytool(key, password, *options):
    # JDK 17 and 21 can read a password file. An anonymous Linux descriptor
    # keeps the password out of process arguments, the environment and disk.
    with os.fdopen(os.memfd_create("preview-key-password"), "wb") as secret:
        secret.write(password + b"\n")
        secret.flush()
        fd = secret.fileno()
        os.fchmod(fd, 0o600)
        command = ["keytool", *options, "-storetype", "PKCS12", "-keystore", key,
                   "-alias", ALIAS, "-storepass:file", f"/proc/self/fd/{fd}"]
        return subprocess.run(command, pass_fds=(fd,), stdin=subprocess.DEVNULL,
                              capture_output=True, check=True, timeout=120).stdout


def fingerprint(key, password):
    data = keytool(key, password, "-exportcert")
    require(data.startswith(b"\x30") and len(data) > 256, "Could not read the Preview certificate.")
    return hashlib.sha256(data).hexdigest()


def create_key(key, password):
    with tempfile.TemporaryDirectory(dir=key.parent) as directory:
        new = Path(directory) / "preview.p12"
        keytool(new, password, "-genkeypair", "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000",
                "-dname", "CN=Keystone Personal Preview")
        new.chmod(0o600)
        expected = fingerprint(new, password)
        with new.open("rb") as handle:
            os.fsync(handle.fileno())
        # Publish only the fully verified key. Never replace a previous signer.
        os.link(new, key)
    return expected


def sign_preview(key, password, expected, tools, source, output):
    require(re.fullmatch("[a-fA-F0-9]{64}", expected) and fingerprint(key, password) == expected.lower(),
            "Wrong Preview certificate. Check the original fingerprint.")
    info = subprocess.run([tools / "aapt2", "dump", "badging", source], stdin=subprocess.DEVNULL,
                          capture_output=True, check=True, timeout=60).stdout
    require(info.startswith(b"package: name='org.keystone.net.preview' "), "Expected the separate Preview package.")
    require(not os.path.lexists(output), "Choose a fresh output file.")
    subprocess.run([tools / "apksigner", "sign", "--ks", key, "--ks-key-alias", ALIAS,
                    "--ks-pass", "stdin", "--out", output, source], input=password + b"\n",
                   capture_output=True, check=True, timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="create a password-protected local test key").add_argument("keystore", type=Path)
    signing = commands.add_parser("sign", help="internal step of build.sh --preview --personal-key")
    signing.add_argument("keystore", type=Path)
    signing.add_argument("expected")
    signing.add_argument("tools", type=Path)
    signing.add_argument("source", type=Path)
    signing.add_argument("output", type=Path)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or not hasattr(os, "memfd_create"):
        sys.exit("This personal Preview signing helper requires Linux with memfd support.")
    os.umask(0o077)
    try:
        creating = args.action == "init"
        key = private_path(args.keystore, creating=creating)
        password = read_password(creating)
        if creating:
            print("Preview signer SHA-256", create_key(key, password))
        else:
            sign_preview(key, password, args.expected, args.tools, args.source, args.output)
    except Refused as error:
        sys.exit(str(error))
    except (EOFError, getpass.GetPassWarning):
        sys.exit("Use an interactive terminal with hidden password entry.")
    except (OSError, subprocess.SubprocessError):
        sys.exit("Preview signing operation failed. Check Linux, the JDK, SDK, password and file permissions.")


if __name__ == "__main__":
    main()
