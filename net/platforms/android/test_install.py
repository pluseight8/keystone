#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise decisions at the Android SDK boundary without contacting an ADB server."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("installer", Path(__file__).with_name("install.py"))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

SIGNER = "b" * 64
SERIAL = "emulator-5580"
CERT = ("Verified using v3 scheme (APK Signature Scheme v3): true\n"
        "Signer #1 certificate SHA-256 digest: " + SIGNER)
INFO = ("package: name='org.keystone.net' versionCode='23' versionName='test'\n"
        "minSdkVersion:'29'\ntargetSdkVersion:'35'")


class OfflineChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.apk = self.root / "test.apk"
        with zipfile.ZipFile(self.apk, "w") as archive:
            for abi in installer.ABIS:
                archive.writestr(f"lib/{abi}/libkeystone_android.so", b"test")

    def inspect(self, cert=CERT, info=INFO):
        with patch.object(installer, "run", side_effect=[cert, info, ""]) as sdk:
            self.assertEqual(installer.inspect(self.apk, self.root, SIGNER), 23)
            self.assertEqual(sdk.call_args.args[1:], ("-c", "-P", "16", "4", self.apk))

    def test_exact_package(self):
        self.inspect()
        self.inspect(info=INFO.replace("minSdkVersion", "sdkVersion"))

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
        self.output = {
            ("get-state",): "device",
            ("shell", "getprop", "ro.build.version.sdk"): "35",
            ("shell", "getprop", "ro.product.cpu.abilist"): "arm64-v8a,armeabi-v7a",
            ("shell", "am", "get-current-user"): "10",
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
        if cmd[0] == "pull":
            cmd[-1].write_bytes(self.old if cmd[-1].name == "before.apk" else self.after)
            return ""
        if cmd[0] == "install":
            self.calls.append(cmd)
            return "Performing Streamed Install\nSuccess"
        return self.output[cmd]

    def perform(self, failure=None):
        with patch.object(installer, "run", side_effect=self.adb), \
                patch.object(installer, "inspect", return_value=self.current, side_effect=failure):
            return installer.install(self.apk, 23, hashlib.sha256(b"candidate").hexdigest(),
                                     SIGNER, self.root, SERIAL, 5183)

    def fresh(self):
        self.output["shell", "pm", "list", "packages", "--user", "10"] = "package:android"

    def test_new_package_disallows_replacement(self):
        self.fresh()
        self.perform()
        self.assertEqual(self.calls, [("install", "--no-incremental", "-R", "--user", "10", self.apk)])

    def test_explicit_upgrade(self):
        self.perform()
        self.assertEqual(self.calls, [("install", "--no-incremental", "-r", "--user", "10", self.apk)])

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
