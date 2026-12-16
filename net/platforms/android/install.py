#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify a Keystone APK offline. Only --install SERIAL changes a selected Android device."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile


PACKAGE = "org.keystone.net"
PREVIEW = "org.keystone.net.preview"
ABIS = {"arm64-v8a": 183, "x86_64": 62}  # ELF e_machine


class Refused(Exception):
    """Only fixed, non-sensitive diagnostics are suitable for display."""


class ActiveVpn(Refused):
    """Replacing the APK would interrupt this package's VPN service."""


class Once(argparse.Action):
    """Reject conflicting device and trust options before starting the SDK."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            raise argparse.ArgumentError(self, "specify this option only once")
        setattr(namespace, self.dest, values)


def require(ok, message):
    if not ok:
        raise Refused(message)


def fingerprint(value):
    if not re.fullmatch("[a-fA-F0-9]{64}", value):
        raise argparse.ArgumentTypeError("expected 64 hexadecimal SHA-256 digits")
    return value.lower()


def adb_failure(command, error):
    # Never include command arguments, Android's package paths, device
    # identifiers or raw exception text in diagnostics.
    stages = {
        ("get-state",): "device connection",
        ("shell", "getprop"): "device capabilities",
        ("shell", "am", "get-current-user"): "active user check",
        ("shell", "dumpsys", "activity", "services"): "VPN service check",
        ("shell", "pm", "list", "users"): "profile check",
        ("shell", "pm", "list", "packages"): "installed package check",
        ("shell", "pm", "path"): "installed APK lookup",
        ("pull",): "installed APK readback",
        ("install",): "APK installation",
    }
    stage = next((label for prefix, label in stages.items() if command[:len(prefix)] == prefix),
                 "device verification")
    reason = "Check SDK tools, device access and available storage."
    if isinstance(error, subprocess.TimeoutExpired):
        reason = "The device did not respond in time. Check its current state before retrying."
    elif isinstance(error, subprocess.CalledProcessError):
        output = "\n".join(part for part in (error.stdout, error.stderr) if isinstance(part, str))
        # Only translate fixed, known reasons. A package manager response
        # may be supplied by a device outside the operator's control.
        causes = {
            "INSTALL_FAILED_INSUFFICIENT_STORAGE": "Free space on the device and retry.",
            "INSTALL_FAILED_USER_RESTRICTED": "Android user policy blocked the installation.",
            "INSTALL_FAILED_ALREADY_EXISTS": "Keep the existing installation and verify it again.",
            "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "Keep the installed app and check its signing key.",
            "INSTALL_FAILED_VERSION_DOWNGRADE": "Android refused the older version.",
            "INSTALL_FAILED_NO_MATCHING_ABIS": "Android could not load the packaged CPU architectures.",
            "INSTALL_FAILED_VERIFICATION_FAILURE": "Android could not verify the package.",
            "Unknown option": "Android rejected an installation or verification option.",
            "Can't find service": "Android services are still starting. Wait for the device to finish booting.",
            "device offline": "The ADB device went offline.",
            "device unauthorized": "The device has not authorized this computer.",
            "device still authorizing": "The device has not finished authorizing this computer.",
        }
        reason = next((detail for token, detail in causes.items() if token in output), reason)
    return f"ADB failed during {stage}. {reason}"


def run(program, *args):
    try:
        env = {k: v for k, v in os.environ.items() if k not in
               {"ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_SERIAL"}}
        return subprocess.run([program, *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=240, check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError, UnicodeError) as error:
        if program.name == "adb":
            # Skip the fixed -P PORT -s SERIAL selector supplied by install().
            raise Refused(adb_failure(args[4:], error)) from None
        raise Refused(f"{program.name} failed. Check SDK tools, device access and available storage.") from None


def digest(apk):
    with apk.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_library(archive, abi):
    # zipalign checks ZIP offsets only. Android also maps the ELF segments
    # inside each uncompressed library on 16 KiB page devices.
    entry = archive.getinfo(f"lib/{abi}/libkeystone_android.so")
    require(entry.compress_type == zipfile.ZIP_STORED, "Expected uncompressed Keystone libraries.")
    with archive.open(entry) as stream:
        header = stream.read(64)
        require(len(header) == 64 and header.startswith(b"\x7fELF\x02\x01\x01")
                and struct.unpack_from("<HHI", header, 16) == (3, ABIS[abi], 1),
                "Expected a 64-bit shared library for the specified ABI.")
        offset, = struct.unpack_from("<Q", header, 32)
        header_size, stride, count = struct.unpack_from("<HHH", header, 52)
        require(header_size == 64 and stride == 56 and 0 < count < 0xffff
                and header_size <= offset <= entry.file_size - count * stride,
                "Invalid ELF program header table.")
        stream.seek(offset)
        table = stream.read(count * stride)
    require(len(table) == count * stride, "Incomplete ELF program headers.")
    executable = relro = safe_stack = False
    for kind, flags, start, address, _, size, memory, align in struct.iter_unpack("<II6Q", table):
        if kind == 1:  # PT_LOAD
            require(size <= memory and start + size <= entry.file_size
                    and align >= 16384 and align & (align - 1) == 0 and start % align == address % align,
                    "Invalid or misaligned ELF load segment.")
            require(flags & 3 != 3, "Writable and executable ELF segment.")
            executable |= bool(flags & 1 and size)
        elif kind == 0x6474e552:  # PT_GNU_RELRO
            relro |= memory > 0
        elif kind == 0x6474e551:  # PT_GNU_STACK
            require(not flags & 1, "Executable ELF stack.")
            safe_stack = True
    require(executable and relro and safe_stack, "Missing executable code, RELRO or stack protection.")


def inspect(apk, tools, signer, package=PACKAGE):
    require(package in (PACKAGE, PREVIEW), "Unexpected Android package selection.")
    report = run(tools / "apksigner", "verify", "--verbose", "--print-certs", apk)
    certs = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([A-Fa-f0-9]{64})$", report, re.M)
    require(len(certs) == 1 and certs[0].lower() == signer,
            "Unexpected signing certificate. Keep the installed app and its data.")
    require("Verified using v3 scheme (APK Signature Scheme v3): true" in report.splitlines(),
            "APK signature scheme v3 is required.")
    info = run(tools / "aapt2", "dump", "badging", apk)
    code = re.match(r"package: name='" + re.escape(package) + r"' versionCode='([1-9][0-9]{0,9})' ", info)
    require(code and int(code[1]) <= 2100000000, f"Expected a versioned {package} package.")
    require(re.search(r"^(?:minSdkVersion|sdkVersion):'29'$", info, re.M)
            and "targetSdkVersion:'35'" in info.splitlines(), "Unexpected Android SDK levels.")
    with zipfile.ZipFile(apk) as archive:
        require(len(set(archive.namelist())) == len(archive.namelist()), "Duplicate APK entry.")
        libraries = [name for name in archive.namelist() if name.startswith("lib/") and name.endswith(".so")]
        require(sorted(libraries) == sorted(f"lib/{abi}/libkeystone_android.so" for abi in ABIS),
                "Expected exactly the arm64-v8a and x86_64 Keystone libraries.")
        for abi in ABIS:
            inspect_library(archive, abi)
    run(tools / "zipalign", "-c", "-P", "16", "4", apk)
    return int(code[1])


def check_device(serial, port):
    require(isinstance(serial, str) and re.fullmatch("[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", serial),
            "Select one local USB device or emulator by serial.")
    require(type(port) is int and 1 <= port <= 65535, "Expected an ADB server port from 1 to 65535.")


def check_vpn_stopped(shell, package):
    """Read only the selected component. A package filter also matches Preview."""
    require(package in (PACKAGE, PREVIEW), "Unexpected Android package selection.")
    component = f"{package}/{PACKAGE}.KeystoneVpnService"
    report = shell("dumpsys", "activity", "services", component)
    record = (r"ServiceRecord\{[^\r\n}]*\s" + re.escape(package) + r"/"
              + (r"(?:org\.keystone\.net)?" if package == PACKAGE else re.escape(PACKAGE))
              + r"\.KeystoneVpnService(?:\s|\})")
    if re.search(record, report):
        raise ActiveVpn("Keystone VPN service is running. Keep the installed app and update after the session ends.")
    # Android may include unrelated ActivityManager state even for an empty
    # match. Never treat missing, incomplete or denied output as an idle VPN.
    lines = report.strip().splitlines()
    require(len(lines) >= 2 and lines[0] == "ACTIVITY MANAGER SERVICES (dumpsys activity services)"
            and lines[-1].strip() == "(nothing)" and "KeystoneVpnService" not in report
            and not re.search(r"permission denial|permission denied|timed out|dump timeout", report, re.I),
            "Could not verify that the Keystone VPN service is stopped. Keep the existing installation.")


def install(apk, version, sha256, signer, sdk, serial, port, package=PACKAGE, *, action="install"):
    require(package in (PACKAGE, PREVIEW), "Unexpected Android package selection.")
    require(action in ("check-installed", "check-device", "install"), "Unexpected device action.")
    check_device(serial, port)

    def adb(*args):
        return run(sdk / "platform-tools/adb", "-P", str(port), "-s", serial, *args)

    def shell(*args):
        return adb("shell", *args)

    require(adb("get-state") == "device", "Expected one authorized Android device.")
    api = shell("getprop", "ro.build.version.sdk")
    require(re.fullmatch("[0-9]{2,3}", api) and int(api) >= 29, "Android 10 or newer is required.")
    require(ABIS.keys() & set(shell("getprop", "ro.product.cpu.abilist").split(",")),
            "This device needs arm64-v8a or x86_64 support.")
    user = shell("am", "get-current-user")
    require(re.fullmatch("[0-9]{1,10}", user), "Could not determine the active Android user.")

    def base_path():
        line = shell("pm", "path", "--user", user, package)
        require(re.fullmatch(r"package:/data/app/[-=~a-zA-Z0-9_.]+/(?:[-=~a-zA-Z0-9_.]+/)?base\.apk", line)
                and ".." not in line and "/./" not in line, "Expected one installed Keystone base APK.")
        return line.removeprefix("package:")

    def read_back(name):
        path = base_path()
        target = apk.parent / name
        adb("pull", path, target)
        require(target.is_file() and not target.is_symlink(), "Could not read the installed package.")
        require(base_path() == path, "Installed package changed during verification.")
        require(shell("am", "get-current-user") == user, "Android user changed during verification.")
        return target

    # The local reference has already passed the package, signature and
    # digest checks. Read only this package, even if absent or different.
    if action == "check-installed":
        require(digest(read_back("before.apk")) == sha256,
                "Installed APK differs from the verified file. No installation attempted.")
        return "Installed APK matches the verified file. No installation attempted."

    def has_app(account):
        packages = shell("pm", "list", "packages", "--user", account).splitlines()
        require("package:android" in packages and
                all(re.fullmatch(r"package:[A-Za-z0-9_.]+", row) for row in packages),
                "Could not verify the Android package list.")
        return "package:" + package in packages

    def check_other_users():
        # --user selects where the app is installed, but updating its base APK
        # also changes the code run by other users and work profiles.
        lines = shell("pm", "list", "users").splitlines()
        message = "Could not verify all Android users. Keep the existing installation."
        require(lines and lines[0].strip() == "Users:", message)
        seen = set()
        for line in lines[1:]:
            match = re.fullmatch(r"UserInfo\{([0-9]{1,10}):.*:[0-9a-fA-F]+\}(?: running)?", line.strip())
            require(match and match[1] not in seen, message)
            seen.add(match[1])
        require(user in seen, message)
        require(not any(has_app(account) for account in seen if account != user),
                "This update would also change Keystone for another Android user or profile.")

    present = has_app(user)
    if present:
        old = read_back("before.apk")
        previous = inspect(old, sdk / "build-tools/35.0.0", signer, package)
        if digest(old) == sha256:
            return "Already installed. APK bytes match."
        require(version > previous, "Refusing a downgrade or different bytes at the same version.")
        check_other_users()
        check_vpn_stopped(shell, package)
    else:
        # The pm filter is a substring match. Preview and the ordinary app
        # can coexist, with independent signers and Android Keystore entries.
        matches = shell("pm", "list", "packages", "-u", "--user", user, package).splitlines()
        require(all(re.fullmatch(r"package:[A-Za-z0-9_.]+", row) for row in matches)
                and "package:" + package not in matches,
                "Found a retained package or another profile. Keep its existing data.")
    require(shell("am", "get-current-user") == user, "Android user changed during verification.")
    if action == "check-device":
        plan = f"Update from version code {previous}" if present else "New installation"
        return f"{plan} passed device checks. No installation attempted."
    result = adb("install", "--no-incremental", "-r" if present else "-R", "--user", user, apk)
    require("Success" in result.splitlines(), "Android did not confirm installation.")
    require(digest(read_back("after.apk")) == sha256, "Installed bytes could not be verified.")
    return "Update installed and verified." if present else "Installation verified."


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--sha256", action=Once, required=True, type=fingerprint, help="trusted APK SHA-256")
    parser.add_argument("--signer-sha256", action=Once, required=True, type=fingerprint,
                        help="trusted certificate SHA-256")
    parser.add_argument("--sdk", action=Once, type=Path)
    parser.add_argument("--preview", action="store_true",
                        help="accept only the separate org.keystone.net.preview package")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--install", action=Once, metavar="SERIAL",
                        help="install on this authorized USB device or emulator only")
    action.add_argument("--check-installed", action=Once, metavar="SERIAL",
                        help="compare the active user's installed APK without installing or updating it")
    action.add_argument("--check-device", action=Once, metavar="SERIAL",
                        help="check whether a new installation or update would pass preflight without installing it")
    parser.add_argument("--adb-port", action=Once, type=int)
    args = parser.parse_args()
    if args.adb_port is None:
        args.adb_port = 5037
    if args.sdk is None and os.environ.get("ANDROID_HOME"):
        args.sdk = Path(os.environ["ANDROID_HOME"])
    if not args.sdk or not args.sdk.is_dir():
        parser.error("set ANDROID_HOME or pass --sdk")
    if args.check_installed is not None:
        operation, serial = "check-installed", args.check_installed
    elif args.check_device is not None:
        operation, serial = "check-device", args.check_device
    else:
        operation, serial = "install", args.install
    if serial is not None:
        try:
            check_device(serial, args.adb_port)
        except Refused as error:
            parser.error(str(error))
    elif not 1 <= args.adb_port <= 65535:
        parser.error("expected an ADB server port from 1 to 65535")
    try:
        with tempfile.TemporaryDirectory(prefix="keystone-install-") as tmp:
            apk = Path(tmp) / "keystone.apk"
            require(args.apk.is_file(), "Expected a local APK file.")
            shutil.copyfile(args.apk, apk)
            require(digest(apk) == args.sha256, "APK SHA-256 mismatch.")
            package = PREVIEW if args.preview else PACKAGE
            version = inspect(apk, args.sdk / "build-tools/35.0.0", args.signer_sha256, package)
            print(f"Verified {package} version code {version}.")
            if serial is not None:
                print(install(apk, version, args.sha256, args.signer_sha256, args.sdk,
                              serial, args.adb_port, package, action=operation))
    except Refused as error:
        sys.exit(str(error))
    except (OSError, zipfile.BadZipFile):
        sys.exit("Cannot read the package or create private temporary files.")


if __name__ == "__main__":
    main()
