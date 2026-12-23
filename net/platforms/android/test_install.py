#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise decisions at the Android SDK boundary without contacting an ADB server."""
import hashlib
import importlib.util
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("installer", Path(__file__).with_name("install.py"))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

SIGNER = "b" * 64
SERIAL = "emulator-5580"
SERVICES = "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n"
QUIET = SERVICES + "  Other Android service state\n  (nothing)"
SERVICE_CHECK = ("shell", "dumpsys", "activity", "services")
VPN = "/org.keystone.net.KeystoneVpnService"
CERT = ("Verified using v3 scheme (APK Signature Scheme v3): true\n"
        "Signer #1 certificate SHA-256 digest: " + SIGNER)
INFO = ("package: name='org.keystone.net' versionCode='23' versionName='test'\n"
        "minSdkVersion:'29'\ntargetSdkVersion:'35'")


class AdbDiagnostics(unittest.TestCase):
    def test_errors_are_bounded_and_do_not_replay_an_install(self):
        command = ("-P", "5037", "-s", "private-serial", "install", "/private-dir/file.apk")
        for failure, detail in (
            (subprocess.CalledProcessError(1, command, stderr="private data INSTALL_FAILED_USER_RESTRICTED"),
             "Android user policy blocked the installation."),
            (subprocess.CalledProcessError(1, command, output="INSTALL_FAILED_INSUFFICIENT_STORAGE: private"),
             "Free space on the device and retry."),
            (subprocess.CalledProcessError(1, command, stderr="private details"),
             "Check SDK tools, device access and available storage."),
            (subprocess.TimeoutExpired(command, 240, stderr=b"private"),
             "The device did not respond in time. Check its current state before retrying."),
        ):
            with patch.object(installer.subprocess, "run", side_effect=failure) as run:
                with self.assertRaises(installer.Refused) as caught:
                    installer.run(Path("/private-sdk/adb"), *command)
                run.assert_called_once()
                self.assertEqual(str(caught.exception), "ADB failed during APK installation. " + detail)

    def test_installer_can_distinguish_service_and_readback_errors(self):
        error = subprocess.CalledProcessError(1, [], stderr="cmd: Can't find service: package")
        message = installer.adb_failure(("shell", "pm", "list", "packages", "--user", "123"), error)
        self.assertIn("installed package check. Android services are still starting.", message)
        self.assertNotIn("123", message)
        message = installer.adb_failure(("pull", "/private"), OSError("private"))
        self.assertIn("installed APK readback", message)
        self.assertNotIn("private", message)


def library(abi, *, alignment=16384, flags=5, stack=6, relro=1, position=0):
    header = struct.pack("<16sHHIQQQI6H", b"\x7fELF\x02\x01\x01", 3,
                         {"arm64-v8a": 183, "x86_64": 62}[abi], 1, 0, 64, 0, 0, 64, 56, 3, 0, 0, 0)
    return (header + struct.pack("<II6Q", 1, flags, 0, position, 0, 64, 64, alignment)
            + struct.pack("<II6Q", 0x6474e552, 4, 0, 0, 0, 1, relro, 1)
            + struct.pack("<II6Q", 0x6474e551, stack, 0, 0, 0, 0, 0, 16))


class OfflineChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.apk = self.root / "test.apk"
        self.package()

    def package(self, arm=None, compression=zipfile.ZIP_STORED):
        with zipfile.ZipFile(self.apk, "w", compression=compression) as archive:
            for abi in installer.ABIS:
                data = arm if abi == "arm64-v8a" and arm is not None else library(abi)
                archive.writestr(f"lib/{abi}/libkeystone_android.so", data)

    def inspect(self, cert=CERT, info=INFO, package=installer.PACKAGE):
        with patch.object(installer, "run", side_effect=[cert, info, ""]) as sdk:
            self.assertEqual(installer.inspect(self.apk, self.root, SIGNER, package), 23)
            self.assertEqual(sdk.call_args.args[1:], ("-c", "-P", "16", "4", self.apk))

    def test_exact_package(self):
        self.inspect()
        self.inspect(info=INFO.replace("minSdkVersion", "sdkVersion"))

    def test_preview_requires_explicit_package(self):
        preview = INFO.replace(installer.PACKAGE, installer.PREVIEW)
        self.inspect(info=preview, package=installer.PREVIEW)
        for info, package in [(preview, installer.PACKAGE), (INFO, installer.PREVIEW),
                              (preview, "org.keystone.net.other")]:
            with self.subTest(package=package), self.assertRaises(installer.Refused):
                self.inspect(info=info, package=package)

    def test_elf_architecture_and_header_bounds(self):
        good = library("arm64-v8a")
        for invalid in [b"", good[:63], good[:-1], good[:4] + b"\x01" + good[5:],
                        library("x86_64"), good[:32] + b"\xff" * 8 + good[40:]]:
            self.package(arm=invalid)
            with self.assertRaises(installer.Refused):
                self.inspect()

    def test_elf_page_alignment_and_protections(self):
        for changes in [{"alignment": 4096}, {"alignment": 24576}, {"position": 1}, {"flags": 7},
                        {"flags": 4}, {"stack": 7}, {"relro": 0}]:
            self.package(arm=library("arm64-v8a", **changes))
            with self.subTest(**changes), self.assertRaises(installer.Refused):
                self.inspect()
        self.package(arm=library("arm64-v8a", alignment=65536))
        self.inspect()

    def test_compressed_native_library(self):
        self.package(compression=zipfile.ZIP_DEFLATED)
        with self.assertRaises(installer.Refused):
            self.inspect()

    def test_signer_and_v3_required(self):
        for cert in [CERT.replace(SIGNER, "c" * 64), CERT + "\n" + CERT, CERT.replace("true", "false")]:
            with self.subTest(cert=cert), self.assertRaises(installer.Refused):
                self.inspect(cert=cert)

    def test_package_sdk_and_abi_checks(self):
        for what, value in [("org.keystone.net", "org.keystone.net.other"), ("'23'", "'0'"),
                            ("'29'", "'31'"), ("'35'", "'30'")]:
            with self.subTest(field=what), self.assertRaises(installer.Refused):
                self.inspect(info=INFO.replace(what, value))
        with zipfile.ZipFile(self.apk, "a") as archive:
            archive.writestr("lib/x86_64/additional.so", b"other")
        with self.assertRaises(installer.Refused):
            self.inspect()

    def test_wrong_hash_never_calls_sdk(self):
        argv = ["install.py", str(self.apk), "--sdk", str(self.root), "--install", SERIAL,
                "--sha256", "0" * 64, "--signer-sha256", SIGNER]
        with patch("sys.argv", argv), patch.object(installer, "run") as sdk:
            with self.assertRaisesRegex(SystemExit, "SHA-256 mismatch"):
                installer.main()
            sdk.assert_not_called()

    def test_verification_alone_never_calls_adb(self):
        argv = ["install.py", str(self.apk), "--sdk", str(self.root),
                "--sha256", installer.digest(self.apk), "--signer-sha256", SIGNER]
        with patch("sys.argv", argv), patch.object(installer, "run", side_effect=[CERT, INFO, ""]) as sdk:
            installer.main()
        self.assertEqual([c.args[0].name for c in sdk.call_args_list], ["apksigner", "aapt2", "zipalign"])

    def test_device_actions_are_explicit_and_mutually_exclusive(self):
        base = ["install.py", str(self.apk), "--sdk", str(self.root),
                "--sha256", installer.digest(self.apk), "--signer-sha256", SIGNER]
        for flags in (["--install", SERIAL, "--check-installed", SERIAL], ["--inst", SERIAL],
                      ["--check-installed", ""], ["--check-installed", "host:5555"],
                      ["--install", SERIAL, "--check-device", SERIAL],
                      ["--check-device", SERIAL, "--check-installed", SERIAL],
                      ["--check-device", ""], ["--check-device", "host:5555"], ["--check-dev", SERIAL]):
            with self.subTest(flags=flags), patch("sys.argv", base + flags), patch("sys.stderr"), \
                    patch.object(installer, "run") as sdk, self.assertRaises(SystemExit) as error:
                installer.main()
            self.assertEqual(error.exception.code, 2)
            sdk.assert_not_called()

    def test_ambiguous_device_sdk_or_trust_options_never_call_tools(self):
        base = ["install.py", str(self.apk), "--sdk", str(self.root),
                "--sha256", installer.digest(self.apk), "--signer-sha256", SIGNER]
        cases = [[flag, SERIAL, flag, "usb2"] for flag in ("--install", "--check-installed", "--check-device")]
        for extra in cases + [["--adb-port", "5037", "--adb-port", "5038"], ["--sdk", "/"],
                              ["--sha256", SIGNER], ["--signer-sha256", "f" * 64]]:
            with self.subTest(option=extra[0]), patch("sys.argv", base + extra), patch("sys.stderr"), \
                    patch.object(installer, "run") as sdk, self.assertRaises(SystemExit) as error:
                installer.main()
            self.assertEqual(error.exception.code, 2)
            sdk.assert_not_called()

    def test_check_installed_requires_the_reference_signer_before_adb(self):
        argv = ["install.py", str(self.apk), "--sdk", str(self.root), "--check-installed", SERIAL,
                "--sha256", installer.digest(self.apk), "--signer-sha256", "c" * 64]
        with patch("sys.argv", argv), patch.object(installer, "run", return_value=CERT) as sdk:
            with self.assertRaisesRegex(SystemExit, "Unexpected signing certificate"):
                installer.main()
            self.assertEqual([c.args[0].name for c in sdk.call_args_list], ["apksigner"])


class DeviceChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.apk = self.root / "keystone.apk"
        self.apk.write_bytes(b"candidate")
        self.old = b"previous"
        self.current = 22
        self.calls = []
        self.queries = []
        self.output = {
            ("get-state",): "device",
            ("shell", "getprop", "ro.build.version.sdk"): "35",
            ("shell", "getprop", "ro.product.cpu.abilist"): "arm64-v8a,armeabi-v7a",
            ("shell", "am", "get-current-user"): "10",
            (*SERVICE_CHECK, installer.PACKAGE + VPN): QUIET,
            ("shell", "pm", "list", "users"): "Users:\n\tUserInfo{10:User:4c13} running",
            ("shell", "pm", "list", "packages", "--user", "10"): "package:android\npackage:org.keystone.net",
            ("shell", "pm", "list", "packages", "-u", "--user", "10", installer.PACKAGE): "",
            ("shell", "pm", "path", "--user", "10", installer.PACKAGE):
                "package:/data/app/~~abc-==/org.keystone.net-test_A==/base.apk",
        }
        self.after = self.apk.read_bytes()

    def adb(self, program, *args):
        self.assertEqual(program, self.root / "platform-tools/adb")
        self.assertEqual(args[:4], ("-P", "5183", "-s", SERIAL))
        cmd = args[4:]
        self.queries.append(cmd)
        if cmd[0] == "pull":
            cmd[-1].write_bytes(self.old if cmd[-1].name == "before.apk" else self.after)
            return ""
        if cmd[0] == "install":
            self.calls.append(cmd)
            return "Performing Streamed Install\nSuccess"
        return self.output[cmd]

    def perform(self, failure=None, package=installer.PACKAGE, *, action="install"):
        with patch.object(installer, "run", side_effect=self.adb), \
                patch.object(installer, "inspect", return_value=self.current, side_effect=failure):
            return installer.install(self.apk, 23, hashlib.sha256(b"candidate").hexdigest(),
                                     SIGNER, self.root, SERIAL, 5183, package, action=action)

    def fresh(self):
        self.output["shell", "pm", "list", "packages", "--user", "10"] = "package:android"

    def test_new_package_disallows_replacement(self):
        self.fresh()
        self.perform()
        self.assertEqual(self.calls, [("install", "--no-incremental", "-R", "--user", "10", self.apk)])

    def test_check_device_compares_update_without_replacing(self):
        argv = ["install.py", str(self.apk), "--sdk", str(self.root), "--check-device", SERIAL,
                "--adb-port", "5183", "--sha256", installer.digest(self.apk), "--signer-sha256", SIGNER]
        with patch("sys.argv", argv), patch.object(installer, "run", side_effect=self.adb), \
                patch.object(installer, "inspect", side_effect=[23, 22]), patch("builtins.print") as log:
            installer.main()
            log.assert_called_with("Update from version code 22 passed device checks. No installation attempted.")
        self.assertIn(("shell", "pm", "list", "users"), self.queries)
        self.assertIn((*SERVICE_CHECK, installer.PACKAGE + VPN), self.queries)
        self.assertFalse(self.calls)
        def reads(queries):
            # The CLI uses a fresh private directory for each readback.
            return [(*cmd[:-1], cmd[-1].name) if cmd[0] == "pull" else cmd for cmd in queries]

        checked = reads(self.queries)
        self.queries.clear()
        self.perform()
        self.assertEqual(reads(self.queries[:self.queries.index(self.calls[0])]), checked)

    def test_check_device_new_or_retained_package(self):
        self.fresh()
        self.assertEqual(self.perform(action="check-device"),
                         "New installation passed device checks. No installation attempted.")
        self.output["shell", "pm", "list", "packages", "-u", "--user", "10", installer.PACKAGE] = (
            "package:" + installer.PACKAGE)
        with self.assertRaisesRegex(installer.Refused, "retained"):
            self.perform(action="check-device")
        self.assertFalse(self.calls)

    def test_check_device_rejects_foreign_nonincreasing_or_active_update(self):
        with self.assertRaisesRegex(installer.Refused, "certificate"):
            self.perform(installer.Refused("certificate"), action="check-device")
        for self.current in (23, 24):
            with self.assertRaisesRegex(installer.Refused, "downgrade"):
                self.perform(action="check-device")
        self.current = 22
        self.output[*SERVICE_CHECK, installer.PACKAGE + VPN] = (
            SERVICES + " * ServiceRecord{abc123 u10 " + installer.PACKAGE + VPN + "}")
        with self.assertRaises(installer.ActiveVpn):
            self.perform(action="check-device")
        self.old, self.current = self.after, 23
        self.assertEqual(self.perform(action="check-device"), "Already installed. APK bytes match.")
        self.assertFalse(self.calls)

    def test_check_device_requires_unambiguous_profiles_and_package_lists(self):
        self.output["shell", "pm", "list", "users"] += "\n\tUserInfo{12:Work:1030}"
        for apps in ("package:android\npackage:org.keystone.net", "package:android\nPermission denied", ""):
            self.output["shell", "pm", "list", "packages", "--user", "12"] = apps
            for action in ("check-device", "install"):
                with self.assertRaises(installer.Refused):
                    self.perform(action=action)
        self.assertFalse(self.calls)

    def test_unrecognized_device_action_does_not_fall_back_to_install(self):
        for action in (None, "", False, "check", "update"):
            with self.assertRaisesRegex(installer.Refused, "device action"):
                self.perform(action=action)
        self.assertFalse(self.queries)

    def test_check_installed_reads_only_the_selected_package(self):
        path = ("shell", "pm", "path", "--user", "10", installer.PREVIEW)
        self.output[path] = "package:/data/app/org.keystone.net.preview-abc==/base.apk"
        self.old = self.after
        argv = ["install.py", str(self.apk), "--sdk", str(self.root), "--check-installed", SERIAL,
                "--preview", "--adb-port", "5183", "--sha256", installer.digest(self.apk), "--signer-sha256", SIGNER]
        with patch("sys.argv", argv), patch.object(installer, "run", side_effect=self.adb), \
                patch.object(installer, "inspect", return_value=23), patch("builtins.print") as log:
            installer.main()
            log.assert_called_with("Installed APK matches the verified file. No installation attempted.")
        self.assertEqual(self.queries[4:5], [path])
        self.assertEqual(self.queries[5][:2], ("pull", self.output[path].removeprefix("package:")))
        self.assertEqual(self.queries[6:], [path, ("shell", "am", "get-current-user")])
        self.assertFalse(self.calls)

    def test_check_installed_never_installs_a_missing_or_different_package(self):
        with self.assertRaisesRegex(installer.Refused, "Installed APK differs"):
            self.perform(action="check-installed")
        for path in ("", "Permission denied", "package:/data/app/example/base.apk\npackage:/data/app/example/split.apk"):
            self.output["shell", "pm", "path", "--user", "10", installer.PACKAGE] = path
            with self.assertRaisesRegex(installer.Refused, "Expected one installed"):
                self.perform(action="check-installed")
        self.assertFalse(self.calls)

    def test_package_or_android_user_change_during_pull_rejects_all_actions(self):
        self.old = self.after
        original = self.adb
        for key, replacement in [(("shell", "pm", "path", "--user", "10", installer.PACKAGE),
                                  "package:/data/app/other/base.apk"),
                                 (("shell", "am", "get-current-user"), "12")]:
            for action in ("install", "check-installed", "check-device"):
                self.queries.clear()

                def swap(program, *args):
                    value = original(program, *args)
                    if args[4] == "pull":
                        self.output[key] = replacement
                    return value

                with patch.dict(self.output), patch.object(self, "adb", side_effect=swap):
                    with self.assertRaisesRegex(installer.Refused, "changed during verification"):
                        self.perform(action=action)
        self.assertFalse(self.calls)

    def test_preview_does_not_read_or_replace_main_apk(self):
        self.output["shell", "pm", "list", "packages", "-u", "--user", "10", installer.PREVIEW] = ""
        missing = self.output.pop(("shell", "pm", "path", "--user", "10", installer.PACKAGE))
        self.output["shell", "pm", "path", "--user", "10", installer.PREVIEW] = (
            missing.replace(installer.PACKAGE, installer.PREVIEW))
        self.perform(package=installer.PREVIEW)
        self.assertEqual(self.calls, [("install", "--no-incremental", "-R", "--user", "10", self.apk)])

    def test_main_does_not_confuse_preview_with_retained_data(self):
        self.output["shell", "pm", "list", "packages", "--user", "10"] = (
            "package:android\npackage:" + installer.PREVIEW)
        self.output["shell", "pm", "list", "packages", "-u", "--user", "10", installer.PACKAGE] = (
            "package:" + installer.PREVIEW)
        self.perform()
        self.assertEqual(self.calls, [("install", "--no-incremental", "-R", "--user", "10", self.apk)])

    def test_unrecognized_retained_data_response(self):
        self.fresh()
        self.output["shell", "pm", "list", "packages", "-u", "--user", "10", installer.PACKAGE] = (
            "Could not list packages")
        with self.assertRaises(installer.Refused):
            self.perform()
        self.assertFalse(self.calls)

    def test_explicit_upgrade(self):
        self.perform()
        self.assertEqual(self.calls, [("install", "--no-incremental", "-r", "--user", "10", self.apk)])

    def test_active_service_blocks_only_replacement(self):
        query = (*SERVICE_CHECK, installer.PACKAGE + VPN)
        for service in ("/.KeystoneVpnService", VPN):
            self.output[query] = SERVICES + " * ServiceRecord{abc123 u10 " + installer.PACKAGE + service + "}"
            with self.assertRaises(installer.ActiveVpn):
                self.perform()
        self.old = self.after
        self.current = 23
        self.assertIn("Already installed", self.perform())
        self.assertFalse(self.calls)

    def test_vpn_preflight_rejects_unavailable_or_incomplete_output(self):
        for response in ("", "(nothing)", SERVICES, SERVICES + "  ServiceRecord{",
                         SERVICES + "  Permission Denial\n  (nothing)",
                         SERVICES + "  KeystoneVpnService\n  (nothing)", QUIET + "\nDUMP TIMEOUT"):
            self.output[*SERVICE_CHECK, installer.PACKAGE + VPN] = response
            with self.assertRaisesRegex(installer.Refused, "Could not verify"):
                self.perform()
        self.assertFalse(self.calls)

    def test_preview_upgrade_uses_its_exact_service(self):
        preview = installer.PREVIEW
        self.output["shell", "pm", "list", "packages", "--user", "10"] += "\npackage:" + preview
        path = ("shell", "pm", "path", "--user", "10")
        self.output[*path, preview] = self.output[*path, installer.PACKAGE].replace(installer.PACKAGE, preview)
        query = (*SERVICE_CHECK, preview + VPN)
        self.output[query] = SERVICES + " * ServiceRecord{abc u10 " + preview + VPN + "}"
        with self.assertRaises(installer.ActiveVpn):
            self.perform(package=preview)
        self.assertFalse(self.calls)
        self.output[query] = QUIET
        self.perform(package=preview)
        self.assertEqual(len(self.calls), 1)

    def test_other_profile_without_keystone(self):
        self.output["shell", "pm", "list", "users"] += "\n\tUserInfo{12:Другой: портфель:1030}"
        self.output["shell", "pm", "list", "packages", "--user", "12"] = "package:android"
        self.perform()
        self.assertEqual(len(self.calls), 1)

    def test_other_profile_installed_or_inaccessible(self):
        self.output["shell", "pm", "list", "users"] += "\n\tUserInfo{12:Work:1030}"
        for apps in ["package:android\npackage:org.keystone.net", "", "Permission denied"]:
            self.output["shell", "pm", "list", "packages", "--user", "12"] = apps
            with self.assertRaises(installer.Refused):
                self.perform()
        self.assertFalse(self.calls)

    def test_ambiguous_user_lists(self):
        for users in ["", "Users:", "Users:\nUserInfo{9:Owner:13}",
                      "Users:\nUserInfo{10:Owner:13}\nUnknown",
                      "Users:\nUserInfo{10:Owner:13}\nUserInfo{10:Other:13}"]:
            self.output["shell", "pm", "list", "users"] = users
            with self.assertRaises(installer.Refused):
                self.perform()
        self.assertFalse(self.calls)

    def test_already_installed(self):
        self.old = self.after
        self.current = 23
        self.assertIn("Already installed", self.perform())
        self.assertFalse(self.calls)

    def test_foreign_signed_or_changed_same_or_older_version(self):
        with self.assertRaises(installer.Refused):
            self.perform(installer.Refused("unexpected certificate"))
        for self.current in [23, 24]:
            with self.assertRaises(installer.Refused):
                self.perform()
        self.assertFalse(self.calls)

    def test_unsupported_or_uncertain_device_state(self):
        for key, value in [
            (("get-state",), "offline"),
            (("shell", "getprop", "ro.build.version.sdk"), "28"),
            (("shell", "getprop", "ro.product.cpu.abilist"), "x86"),
            (("shell", "am", "get-current-user"), "unknown"),
            (("shell", "pm", "list", "packages", "--user", "10"), ""),
            (("shell", "pm", "path", "--user", "10", installer.PACKAGE), "package:/other/base.apk"),
            (("shell", "pm", "path", "--user", "10", installer.PACKAGE),
             "package:/data/app/foo/base.apk\npackage:/data/app/foo/split.apk"),
        ]:
            with self.subTest(field=key), patch.dict(self.output, {key: value}), self.assertRaises(installer.Refused):
                self.perform()
        self.assertFalse(self.calls)

    def test_retained_data(self):
        self.fresh()
        self.output["shell", "pm", "list", "packages", "-u", "--user", "10", installer.PACKAGE] = (
            "package:org.keystone.net")
        with self.assertRaises(installer.Refused):
            self.perform()
        self.assertFalse(self.calls)

    def test_bad_readback(self):
        self.after = b"different"
        with self.assertRaisesRegex(installer.Refused, "Installed bytes"):
            self.perform()
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
