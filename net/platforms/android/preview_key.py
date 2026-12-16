#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Create a personal Android Preview test signer or use it for a local build."""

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
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import install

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


def install_preview(key, expected, serial, port):
    """Only the output of this invocation of the trusted builder can be installed."""
    install.check_device(serial, port)
    require(re.fullmatch("[a-fA-F0-9]{64}", expected), "Use the saved Preview certificate fingerprint.")
    sdk = os.environ.get("ANDROID_HOME")
    require(sdk and Path(sdk).is_dir(), "Set ANDROID_HOME to the Android SDK.")
    # The signing subprocess reads the passphrase once, after compilation.
    # A private directory prevents a previous APK from becoming an input.
    with tempfile.TemporaryDirectory(prefix="keystone-personal-") as directory:
        apk = Path(directory) / "preview.apk"
        result = subprocess.run(["bash", HERE / "build.sh", "--preview", "--personal-key",
                                 key, expected, apk])
        require(result.returncode == 0 and apk.is_file() and not apk.is_symlink(),
                "Preview build failed. No installation attempted.")
        sha256 = install.digest(apk)
        version = install.inspect(apk, Path(sdk) / "build-tools/35.0.0", expected.lower(), install.PREVIEW)
        print(f"Verified {install.PREVIEW} version code {version}.", flush=True)
        return install.install(apk, version, sha256, expected.lower(), Path(sdk), serial, port, install.PREVIEW)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="create a password-protected local test key").add_argument("keystore", type=Path)
    deploy = commands.add_parser("install", help="build and install Preview on a single authorized Android device")
    deploy.add_argument("keystore", type=Path)
    deploy.add_argument("expected", metavar="SIGNER_SHA256", type=install.fingerprint)
    deploy.add_argument("serial", metavar="SERIAL")
    deploy.add_argument("--adb-port", type=int, default=5037)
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
        if args.action == "install":
            print(install_preview(key, args.expected, args.serial, args.adb_port))
            return
        password = read_password(creating)
        if creating:
            print("Preview signer SHA-256", create_key(key, password))
        else:
            sign_preview(key, password, args.expected, args.tools, args.source, args.output)
    except (Refused, install.Refused) as error:
        sys.exit(str(error))
    except (EOFError, getpass.GetPassWarning):
        sys.exit("Use an interactive terminal with hidden password entry.")
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile):
        if args.action == "install":
            sys.exit("Could not complete the personal Preview installation. Check the device state before retrying.")
        sys.exit("Preview signing operation failed. Check Linux, the JDK, SDK, password and file permissions.")


if __name__ == "__main__":
    main()
