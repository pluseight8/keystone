#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify a Keystone APK offline. Only --install SERIAL changes a selected Android device."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile


PACKAGE = "org.keystone.net"
ABIS = {"arm64-v8a", "x86_64"}


class Refused(Exception):
    """Only fixed, non-sensitive diagnostics are suitable for display."""


def require(ok, message):
    if not ok:
        raise Refused(message)


def fingerprint(value):
    if not re.fullmatch("[a-fA-F0-9]{64}", value):
        raise argparse.ArgumentTypeError("expected 64 hexadecimal SHA-256 digits")
    return value.lower()


def run(program, *args):
    try:
        env = {k: v for k, v in os.environ.items() if k not in
               {"ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_SERIAL"}}
        return subprocess.run([program, *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=240, check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError, UnicodeError):
        raise Refused(f"{program.name} failed. Check SDK tools, device access and available storage.") from None


def digest(apk):
    with apk.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect(apk, tools, signer):
    report = run(tools / "apksigner", "verify", "--verbose", "--print-certs", apk)
    certs = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([A-Fa-f0-9]{64})$", report, re.M)
    require(len(certs) == 1 and certs[0].lower() == signer,
            "Unexpected signing certificate. Keep the installed app and its data.")
    require("Verified using v3 scheme (APK Signature Scheme v3): true" in report.splitlines(),
            "APK signature scheme v3 is required.")
    info = run(tools / "aapt2", "dump", "badging", apk)
    code = re.match(r"package: name='org\.keystone\.net' versionCode='([1-9][0-9]{0,9})' ", info)
    require(code and int(code[1]) <= 2100000000, "Expected a versioned org.keystone.net package.")
    require(re.search(r"^(?:minSdkVersion|sdkVersion):'29'$", info, re.M)
            and "targetSdkVersion:'35'" in info.splitlines(), "Unexpected Android SDK levels.")
    with zipfile.ZipFile(apk) as archive:
        libraries = [name for name in archive.namelist() if name.startswith("lib/") and name.endswith(".so")]
        require(sorted(libraries) == sorted(f"lib/{abi}/libkeystone_android.so" for abi in ABIS),
                "Expected exactly the arm64-v8a and x86_64 Keystone libraries.")
    run(tools / "zipalign", "-c", "-P", "16", "4", apk)
    return int(code[1])


def install(apk, version, sha256, signer, sdk, serial, port):
    def adb(*args):
        return run(sdk / "platform-tools/adb", "-P", str(port), "-s", serial, *args)

    def shell(*args):
        return adb("shell", *args)

    require(adb("get-state") == "device", "Expected one authorized Android device.")
    api = shell("getprop", "ro.build.version.sdk")
    require(re.fullmatch("[0-9]{2,3}", api) and int(api) >= 29, "Android 10 or newer is required.")
    require(ABIS.intersection(shell("getprop", "ro.product.cpu.abilist").split(",")),
            "This device needs arm64-v8a or x86_64 support.")
    user = shell("am", "get-current-user")
    require(re.fullmatch("[0-9]{1,10}", user), "Could not determine the active Android user.")

    def read_back(name):
        line = shell("pm", "path", "--user", user, PACKAGE)
        require(re.fullmatch(r"package:/data/app/[-=~a-zA-Z0-9_.]+/(?:[-=~a-zA-Z0-9_.]+/)?base\.apk", line)
                and ".." not in line and "/./" not in line, "Expected one installed Keystone base APK.")
        target = apk.parent / name
        adb("pull", line.removeprefix("package:"), target)
        require(target.is_file(), "Could not read the installed package.")
        return target

    packages = shell("pm", "list", "packages", "--user", user).splitlines()
    require("package:android" in packages, "Could not verify the Android package list.")
    present = "package:" + PACKAGE in packages
    if present:
        old = read_back("before.apk")
        previous = inspect(old, sdk / "build-tools/35.0.0", signer)
        if digest(old) == sha256:
            return "Already installed. APK bytes match."
        require(version > previous, "Refusing a downgrade or different bytes at the same version.")
    else:
        require(not shell("pm", "list", "packages", "-u", "--user", user, PACKAGE),
                "Found a retained package or another profile. Keep its existing data.")
    require(shell("am", "get-current-user") == user, "Android user changed during verification.")
    result = adb("install", "--no-incremental", "-r" if present else "-R", "--user", user, apk)
    require("Success" in result.splitlines(), "Android did not confirm installation.")
    require(digest(read_back("after.apk")) == sha256, "Installed bytes could not be verified.")
    return "Update installed and verified." if present else "Installation verified."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--sha256", required=True, type=fingerprint, help="trusted APK SHA-256")
    parser.add_argument("--signer-sha256", required=True, type=fingerprint, help="trusted certificate SHA-256")
    parser.add_argument("--sdk", type=Path, default=os.environ.get("ANDROID_HOME"))
    parser.add_argument("--install", metavar="SERIAL", help="install on this authorized USB device or emulator only")
    parser.add_argument("--adb-port", type=int, default=5037)
    args = parser.parse_args()
    if not args.sdk or not args.sdk.is_dir():
        parser.error("set ANDROID_HOME or pass --sdk")
    if args.install is not None and not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", args.install):
        parser.error("select one local USB device or emulator by serial")
    if not 1 <= args.adb_port <= 65535:
        parser.error("expected an ADB server port from 1 to 65535")
    try:
        with tempfile.TemporaryDirectory(prefix="keystone-install-") as tmp:
            apk = Path(tmp) / "keystone.apk"
            require(args.apk.is_file(), "Expected a local APK file.")
            shutil.copyfile(args.apk, apk)
            require(digest(apk) == args.sha256, "APK SHA-256 mismatch.")
            version = inspect(apk, args.sdk / "build-tools/35.0.0", args.signer_sha256)
            print(f"Verified {PACKAGE} version code {version}.")
            if args.install:
                print(install(apk, version, args.sha256, args.signer_sha256, args.sdk,
                              args.install, args.adb_port))
    except Refused as error:
        sys.exit(str(error))
    except (OSError, zipfile.BadZipFile):
        sys.exit("Cannot read the package or create private temporary files.")


if __name__ == "__main__":
    main()
