#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Manage a personal Android Preview signer for a local build or a verified test APK."""

import argparse
import getpass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import warnings
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import install
import ui_payload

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


def prepare_preview(key, expected, source, sha256, source_signer, *, output=None, serial=None,
                    port=5037, action="install"):
    """Sign a fixed verified Preview payload in a private directory, without compiling it."""
    require((serial is None) != (output is None), "Choose a new APK file or a single authorized device.")
    require(action in ("install", "check-device", "check-installed") and
            (serial is not None or action == "install"), "Unexpected Preview device action.")
    if serial is not None:
        install.check_device(serial, port)
    else:
        require(output.suffix == ".apk" and not os.path.lexists(output), "Choose a fresh .apk output file.")
    require(all(re.fullmatch("[a-f0-9]{64}", value) for value in (expected, sha256, source_signer)),
            "Check both signer fingerprints and the APK digest.")
    require(expected != source_signer, "Already signed by this key. Verify the APK with install.py --preview.")
    require(source.is_file(), "Expected a local Preview APK.")
    sdk = os.environ.get("ANDROID_HOME")
    require(sdk and Path(sdk).is_dir(), "Set ANDROID_HOME to the Android SDK.")
    tools = Path(sdk) / "build-tools/35.0.0"
    # A private copy binds every SDK read, including the signing step, to
    # precisely the same bytes. Place it on the output filesystem for link().
    with tempfile.TemporaryDirectory(prefix="keystone-preview-", dir=output.parent if output else None) as temp:
        original = Path(temp) / "original.apk"
        signed = Path(temp) / "personal.apk"
        shutil.copyfile(source, original)
        require(install.digest(original) == sha256, "APK SHA-256 mismatch.")
        version = install.inspect(original, tools, source_signer, install.PREVIEW)
        try:
            with zipfile.ZipFile(original) as apk:
                ui_payload.check_entries(apk)
        except ValueError as error:
            raise Refused("Use a complete, unconfigured Preview with the current UI resources.") from error
        print(f"Verified {install.PREVIEW} version code {version} before personal signing.", flush=True)
        sign_preview(key, read_password(False), expected, tools, original, signed)
        require(install.inspect(signed, tools, expected, install.PREVIEW) == version,
                "Android version changed while signing.")
        try:
            ui_payload.compare(original, signed, variants=False)
        except ValueError as error:
            raise Refused("Android payload changed while signing.") from error
        digest = install.digest(signed)
        if serial is not None:
            return install.install(signed, version, digest, expected, Path(sdk), serial, port, install.PREVIEW,
                                   action=action)
        signed.chmod(0o600)
        with signed.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(signed, output)
        return "Personal Preview APK SHA-256 " + digest


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="create a password-protected local test key").add_argument("keystore", type=Path)
    deploy = commands.add_parser("install", allow_abbrev=False,
                                 help="build and install Preview on a single authorized Android device")
    deploy.add_argument("keystore", type=Path)
    deploy.add_argument("expected", metavar="SIGNER_SHA256", type=install.fingerprint)
    deploy.add_argument("serial", metavar="SERIAL")
    deploy.add_argument("--adb-port", action=install.Once, type=int)
    prepare = commands.add_parser("prepare", allow_abbrev=False,
                                  help="use a verified unconfigured Preview APK without building from source")
    prepare.add_argument("keystore", type=Path)
    prepare.add_argument("expected", metavar="PERSONAL_SIGNER_SHA256", type=install.fingerprint)
    prepare.add_argument("source", metavar="PREVIEW_APK", type=Path)
    prepare.add_argument("--sha256", action=install.Once, required=True, type=install.fingerprint,
                         help="trusted source APK SHA-256")
    prepare.add_argument("--signer-sha256", action=install.Once, required=True, type=install.fingerprint,
                         help="trusted source certificate SHA-256")
    destination = prepare.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", action=install.Once, type=Path, help="new .apk file for offline verification")
    destination.add_argument("--install", action=install.Once, metavar="SERIAL",
                             help="install on one authorized USB device or emulator")
    destination.add_argument("--check-device", action=install.Once, metavar="SERIAL",
                             help="check the personally signed update without installing or saving the APK")
    destination.add_argument("--check-installed", action=install.Once, metavar="SERIAL",
                             help="compare installed bytes to a temporary personally signed APK without installing")
    prepare.add_argument("--adb-port", action=install.Once, type=int)
    signing = commands.add_parser("sign", help="internal step of build.sh --preview --personal-key")
    signing.add_argument("keystore", type=Path)
    signing.add_argument("expected")
    signing.add_argument("tools", type=Path)
    signing.add_argument("source", type=Path)
    signing.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action in ("install", "prepare") and args.adb_port is None:
        args.adb_port = 5037
    if not sys.platform.startswith("linux") or not hasattr(os, "memfd_create"):
        sys.exit("This personal Preview signing helper requires Linux with memfd support.")
    os.umask(0o077)
    try:
        creating = args.action == "init"
        key = private_path(args.keystore, creating=creating)
        if args.action == "install":
            print(install_preview(key, args.expected, args.serial, args.adb_port))
            return
        if args.action == "prepare":
            if args.check_device is not None:
                action, serial = "check-device", args.check_device
            elif args.check_installed is not None:
                action, serial = "check-installed", args.check_installed
            else:
                action, serial = "install", args.install
            print(prepare_preview(key, args.expected, args.source, args.sha256, args.signer_sha256,
                                  output=args.output, serial=serial, port=args.adb_port, action=action))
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
        if args.action == "install" or (args.action == "prepare" and args.install is not None):
            sys.exit("Could not complete the personal Preview installation. Check the device state before retrying.")
        sys.exit("Preview signing operation failed. Check Linux, the JDK, SDK, password and file permissions.")


if __name__ == "__main__":
    main()
