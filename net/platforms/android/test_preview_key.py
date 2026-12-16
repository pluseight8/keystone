#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Test local Preview signing with a disposable key. Pass the freshly built pair of APKs."""

import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import install
import preview_key as keys
import ui_payload


class PrivateKeyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.key = self.root / "preview.p12"

    def test_personal_install_validates_the_device_and_pin_before_building(self):
        for serial, port, pin in (("192.0.2.1:5555", 5037, "a" * 64),
                                  ("-d", 5037, "a" * 64), ("usb", 0, "a" * 64),
                                  ("usb", 65536, "a" * 64), ("usb", 5037, "bad")):
            with patch.object(subprocess, "run") as build, self.assertRaises((install.Refused, keys.Refused)):
                keys.install_preview(self.key, pin, serial, port)
            build.assert_not_called()

    def test_install_command_leaves_the_passphrase_prompt_to_the_signer(self):
        self.key.write_bytes(b"existing")
        self.key.chmod(0o600)
        args = ["preview_key.py", "install", str(self.key), "A" * 64, "emulator-5580", "--adb-port", "5183"]
        with (patch.object(sys, "argv", args), patch.object(os, "umask"),
              patch.object(keys, "read_password") as password,
              patch.object(keys, "install_preview", return_value="verified") as deploy, patch("builtins.print")):
            keys.main()
        password.assert_not_called()
        deploy.assert_called_once_with(self.key, "a" * 64, "emulator-5580", 5183)

    def test_prepare_refuses_ambiguous_destinations_and_trust_inputs_before_key_access(self):
        base = ["preview_key.py", "prepare", str(self.key), "a" * 64, "sample.apk",
                "--sha256", "b" * 64, "--signer-sha256", "c" * 64]
        for flags in (["--inst", "usb"], ["--install", "usb1", "--install", "usb2"],
                      ["--check", "usb"], ["--check-device", "usb", "--install", "usb"],
                      ["--check-installed", "usb", "--install", "usb"],
                      ["--check-device", "usb", "--check-installed", "usb"],
                      ["--check-device", "usb", "--output", "check.apk"],
                      ["--check-installed", "usb", "--output", "compare.apk"],
                      ["--check-device", "usb", "--check-device", "usb"],
                      ["--check-installed", "usb", "--check-installed", "usb"],
                      ["--output", "one.apk", "--output", "two.apk"],
                      ["--install", "usb", "--adb-port", "5037", "--adb-port", "5555"],
                      ["--install", "usb", "--sha256", "d" * 64],
                      ["--install", "usb", "--signer-sha256", "e" * 64]):
            with self.subTest(flags=flags), patch.object(sys, "argv", base + flags), patch.object(sys, "stderr"), \
                    patch.object(keys, "private_path") as opened, self.assertRaises(SystemExit) as error:
                keys.main()
            self.assertEqual(error.exception.code, 2)
            opened.assert_not_called()

    def package(self, name, extra=None):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as apk:
            for entry in sorted(ui_payload.UI | ui_payload.LIBRARIES):
                apk.writestr(entry, entry.encode())
            if extra:
                apk.writestr(extra, b"private")
        return path

    def test_prepare_cli_selects_the_exact_action_and_removes_temporary_apk(self):
        source = self.package("source.apk")
        self.key.write_bytes(b"existing")
        self.key.chmod(0o600)
        digest = install.digest(source)

        def sign(key, password, expected, tools, original, signed):
            signed.write_bytes(original.read_bytes())
            with zipfile.ZipFile(signed, "a") as apk:
                apk.writestr("META-INF/TEST.SF", b"signature")

        for action in ("check-device", "check-installed", "install"):
            argv = ["preview_key.py", "prepare", str(self.key), "A" * 64, str(source),
                    "--sha256", digest, "--signer-sha256", "B" * 64,
                    "--" + action, "emulator-5580", "--adb-port", "5183"]
            with (self.subTest(action=action), patch.object(sys, "argv", argv), patch.object(os, "umask"),
                  patch.dict(os.environ, ANDROID_HOME=str(self.root)), patch("builtins.print"),
                  patch.object(keys, "read_password", return_value=b"test") as prompt,
                  patch.object(keys, "sign_preview", side_effect=sign),
                  patch.object(install, "inspect", return_value=50) as inspect,
                  patch.object(install, "install", return_value="checked") as device):
                keys.main()
                prompt.assert_called_once_with(False)
                self.assertEqual([call.args[2] for call in inspect.call_args_list], ["b" * 64, "a" * 64])
                device.assert_called_once()
                self.assertEqual(device.call_args.kwargs, {"action": action})
                signed, version, sha, *args = device.call_args.args
                self.assertEqual((version, args), (50, ["a" * 64, self.root, "emulator-5580", 5183, install.PREVIEW]))
                self.assertNotEqual(sha, digest)
                self.assertFalse(signed.parent.exists())
                self.assertEqual(install.digest(source), digest)

    def test_prepared_device_check_rejects_invalid_inputs_before_signing(self):
        source = self.package("source.apk")
        for action, serial in (("check", "usb"), ("check-device", "host:5555"),
                               ("check-installed", ""), ("check-installed", None)):
            with (patch.object(keys, "read_password") as prompt, patch.object(install, "install") as device,
                  self.assertRaises((keys.Refused, install.Refused))):
                keys.prepare_preview(self.key, "a" * 64, source, install.digest(source), "b" * 64,
                                     output=self.root / "check.apk" if serial is None else None,
                                     serial=serial, action=action)
            prompt.assert_not_called()
            device.assert_not_called()

    def test_prepare_checks_both_fingerprints_destination_and_bytes_before_password_or_adb(self):
        source = self.package("source.apk")
        target = self.root / "local.apk"
        link = self.root / "linked.apk"
        link.symlink_to(target)
        digest = install.digest(source)
        with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
              patch.object(keys, "read_password") as password,
              patch.object(install, "install") as device,
              patch.object(install, "inspect", side_effect=install.Refused("wrong certificate")) as inspect):
            for options in ({}, {"output": target, "serial": "a"}, {"output": source}, {"output": link},
                            {"output": self.root / "wrong.p12"}, {"serial": "192.0.2.1:5555"},
                            {"serial": "usb", "port": 0}):
                with self.assertRaises((keys.Refused, install.Refused)):
                    keys.prepare_preview(self.key, "b" * 64, source, digest, "a" * 64, **options)
            for owner, upstream, claimed in (("bad", "a" * 64, digest), ("b" * 64, "bad", digest),
                                              ("b" * 64, "b" * 64, digest), ("b" * 64, "a" * 64, "0" * 64)):
                with self.assertRaises(keys.Refused):
                    keys.prepare_preview(self.key, owner, source, claimed, upstream, output=target)
            inspect.assert_not_called()
            with self.assertRaises(install.Refused):
                keys.prepare_preview(self.key, "b" * 64, source, digest, "a" * 64, output=target)
            inspect.assert_called_once()
            password.assert_not_called()
            device.assert_not_called()
        self.assertFalse(target.exists())
        self.assertEqual(install.digest(source), digest)

    def test_prepare_rejects_packaged_contacts_before_opening_the_keystore(self):
        source = self.package("configured.apk", "assets/keystone-peer.txt")
        with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
              patch.object(keys, "read_password") as prompt, patch.object(install, "inspect", return_value=37),
              self.assertRaisesRegex(keys.Refused, "unconfigured")):
            keys.prepare_preview(self.key, "b" * 64, source, install.digest(source), "a" * 64, serial="usb")
        prompt.assert_not_called()

    def test_prepare_never_replaces_a_concurrent_file_or_publishes_a_different_version(self):
        source = self.package("input.apk")
        output = self.root / "output.apk"

        def sign(key, password, expected, tools, original, signed):
            signed.write_bytes(original.read_bytes())
            if concurrent:
                output.write_bytes(b"existing file")

        for concurrent in (False, True):
            with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
                  patch.object(keys, "read_password", return_value=b"test"),
                  patch.object(keys, "sign_preview", side_effect=sign),
                  patch.object(install, "inspect", side_effect=[37, 37 if concurrent else 38]),
                  patch.object(install, "install") as device, patch("builtins.print"),
                  self.assertRaises(FileExistsError if concurrent else keys.Refused)):
                keys.prepare_preview(self.key, "b" * 64, source, install.digest(source), "a" * 64, output=output)
            device.assert_not_called()
            self.assertEqual(output.exists(), concurrent)
            if concurrent:
                self.assertEqual(output.read_bytes(), b"existing file")
            self.assertEqual(list(self.root.glob("keystone-preview-*")), [])

    def test_prepare_installs_only_the_verified_private_copy_and_rejects_changed_payload(self):
        source = self.package("source.apk")
        digest = install.digest(source)
        verified = source.read_bytes()
        def sign(key, password, expected, tools, original, signed):
            self.assertEqual(original.parent.stat().st_mode & 0o777, 0o700)
            self.assertNotEqual(original, source)
            source.write_bytes(b"replaced caller input")
            self.assertEqual(original.read_bytes(), verified)
            signed.write_bytes(verified)
            with zipfile.ZipFile(signed, "a") as apk:
                apk.writestr("META-INF/TEST.SF" if valid else "assets/extra", b"data")
        for valid in (True, False):
            source.write_bytes(verified)
            with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
                  patch.object(keys, "read_password", return_value=b"test") as prompt,
                  patch.object(keys, "sign_preview", side_effect=sign),
                  patch.object(install, "inspect", return_value=37) as inspect,
                  patch.object(install, "install", return_value="verified") as device, patch("builtins.print")):
                if valid:
                    message = keys.prepare_preview(self.key, "b" * 64, source, digest, "a" * 64, serial="usb")
                    self.assertEqual(message, "verified")
                    device.assert_called_once()
                    apk, version, sha, *args = device.call_args.args
                    self.assertFalse(apk.parent.exists())
                    self.assertNotEqual(sha, digest)
                    self.assertEqual((version, args), (37, ["b" * 64, self.root, "usb", 5037, install.PREVIEW]))
                else:
                    with self.assertRaisesRegex(keys.Refused, "payload changed"):
                        keys.prepare_preview(self.key, "b" * 64, source, digest, "a" * 64, serial="usb")
                    device.assert_not_called()
                prompt.assert_called_once_with(False)
                self.assertEqual([call.args[2] for call in inspect.call_args_list], ["a" * 64, "b" * 64])

    def test_failed_build_and_wrong_signer_prevent_device_access(self):
        def builder(command):
            command[-1].write_bytes(b"partial")
            return subprocess.CompletedProcess(command, status)

        for status in (1, 0):
            with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
                  patch.object(subprocess, "run", side_effect=builder),
                  patch.object(install, "inspect", side_effect=install.Refused("signer")) as inspect,
                  patch.object(install, "install") as device, self.assertRaises((install.Refused, keys.Refused))):
                keys.install_preview(self.key, "a" * 64, "usb", 5037)
            self.assertEqual(inspect.call_count, int(status == 0))
            device.assert_not_called()

    def test_only_this_build_of_preview_is_installed_once(self):
        def builder(command):
            self.assertEqual(command[:-1], ["bash", HERE / "build.sh", "--preview", "--personal-key",
                                           self.key, "A" * 64])
            apk = command[-1]
            self.assertFalse(apk.exists())
            self.assertEqual(apk.parent.stat().st_mode & 0o777, 0o700)
            apk.write_bytes(b"just built")
            return subprocess.CompletedProcess(command, 0)

        with (patch.dict(os.environ, ANDROID_HOME=str(self.root)),
              patch.object(subprocess, "run", side_effect=builder) as build,
              patch.object(install, "inspect", return_value=33) as inspect,
              patch.object(install, "install", return_value="verified") as device,
              patch("builtins.print")):
            self.assertEqual(keys.install_preview(self.key, "A" * 64, "emulator-5580", 5183), "verified")
        build.assert_called_once()
        apk = build.call_args.args[0][-1]
        inspect.assert_called_once_with(apk, self.root / "build-tools/35.0.0", "a" * 64, install.PREVIEW)
        device.assert_called_once_with(apk, 33, hashlib.sha256(b"just built").hexdigest(),
                                       "a" * 64, self.root, "emulator-5580", 5183, install.PREVIEW)
        self.assertFalse(apk.parent.exists())

    def test_never_publish_in_the_checkout_or_a_shared_directory(self):
        with self.assertRaises(keys.Refused):
            keys.private_path(keys.ROOT / "signing" / "preview.p12", creating=True)
        self.root.chmod(0o755)
        with self.assertRaises(keys.Refused):
            keys.private_path(self.key, creating=True)
        self.assertFalse(self.key.exists())

    def test_do_not_follow_links_read_world_accessible_keys_or_replace_a_signer(self):
        self.key.write_bytes(b"preserve")
        self.key.chmod(0o644)
        for creating in (True, False):
            with self.assertRaises(keys.Refused):
                keys.private_path(self.key, creating=creating)
        self.key.chmod(0o600)
        link = self.root / "another.p12"
        link.symlink_to(self.key)
        for creating in (True, False):
            with self.assertRaises(keys.Refused):
                keys.private_path(link, creating=creating)
        link.unlink()
        os.link(self.key, link)
        with self.assertRaises(keys.Refused):
            keys.private_path(self.key, creating=False)
        self.assertEqual(self.key.read_bytes(), b"preserve")

    def test_confirmation_must_match_without_echo_or_argument_passwords(self):
        for answers in (["abc"], ["a" * 14 + "\n"], ["a" * 16, "b" * 16]):
            with patch.object(keys.getpass, "getpass", side_effect=answers), self.assertRaises(keys.Refused):
                keys.read_password(True)
        with patch.object(keys.getpass, "getpass", side_effect=keys.getpass.GetPassWarning), \
                self.assertRaises(keys.getpass.GetPassWarning):
            keys.read_password(False)

    def test_builder_rejects_ambiguous_signing_and_output_before_compiling(self):
        self.key.write_bytes(b"preserve")
        link = self.root / "old.apk"
        link.symlink_to(self.key)
        separate = ["--personal-key", self.key, "a" * 64]
        owner = {"KEYSTONE_ANDROID_KEYSTORE": str(self.key)}
        for options, settings, output in (
            ([], {}, link), ([], owner, self.key), ([], {"KEYSTONE_ANDROID_KEY_ALIAS": "incomplete"}, "new.apk"),
            (separate, {}, "new.apk"), (["--preview", *separate], owner, "new.apk"),
            (["--preview", *separate], {}, self.key),
        ):
            env = dict(PATH="/usr/bin:/bin", ANDROID_HOME="/unused", ANDROID_NDK_HOME="/unused",
                       KOTLIN_LIB="/unused", **settings)
            result = subprocess.run(["bash", HERE / "build.sh", *options, output], cwd=self.root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=4)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((self.root / "new.apk").exists())
            self.assertEqual(self.key.read_bytes(), b"preserve")
            self.assertTrue(link.is_symlink())


def verify_pair(main, preview):
    tools = Path(os.environ["ANDROID_HOME"]) / "build-tools/35.0.0"
    ui_payload.compare(main, preview, variants=True)
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        root = Path(temp)
        key = keys.private_path(root / "test.p12", creating=True)
        password = secrets.token_hex(24).encode("ascii")
        expected = keys.create_key(key, password)
        original = install.digest(key)
        keys.private_path(key, creating=False)
        if key.stat().st_mode & 0o777 != 0o600 or keys.fingerprint(key, password) != expected:
            raise RuntimeError("Unexpected private key metadata")
        signed = root / "signed.apk"
        for source, pin in ((main, expected), (preview, "0" * 64)):
            try:
                keys.sign_preview(key, password, pin, tools, source, signed)
            except keys.Refused:
                if not signed.exists():
                    continue
            raise RuntimeError("Wrong package or signer accepted")
        # This source was just built in the same job. Exercise the complete
        # owner-key path with real SDK tools and no user key or device.
        report = install.run(tools / "apksigner", "verify", "--print-certs", preview)
        upstream, = re.findall(r"^Signer #1 certificate SHA-256 digest: ([a-f0-9]{64})$", report, re.M)
        with patch.object(keys, "read_password", return_value=password) as prompt:
            receipt = keys.prepare_preview(key, expected, preview, install.digest(preview), upstream, output=signed)
            prompt.assert_called_once_with(False)
        if receipt != "Personal Preview APK SHA-256 " + install.digest(signed) or signed.stat().st_mode & 0o077:
            raise RuntimeError("Unexpected owner-signed output")
        install.inspect(signed, tools, expected, install.PREVIEW)
        ui_payload.compare(preview, signed, variants=False)
        # Comparing a fresh temporary copy with an installed APK is useful
        # only when repeated signing produces the exact same bytes.
        def compare_again(apk, version, sha, pin, sdk, serial, port, package, *, action):
            if (action != "check-installed" or pin != expected or package != install.PREVIEW or
                    sha != install.digest(signed) or sha != install.digest(apk)):
                raise RuntimeError("Temporary signature did not reproduce the saved Preview")
            return "repeated signature verified"
        with (patch.object(keys, "read_password", return_value=password),
              patch.object(install, "install", side_effect=compare_again)):
            if keys.prepare_preview(key, expected, preview, install.digest(preview), upstream, serial="test-usb",
                                    action="check-installed") != "repeated signature verified":
                raise RuntimeError("Temporary Preview comparison did not run")
        if original != install.digest(key):
            raise RuntimeError("Signing key changed")
    print("Disposable Preview signer, package boundaries and payload checks passed")


if __name__ == "__main__":
    if len(sys.argv) == 3 and not sys.argv[1].startswith("-"):
        verify_pair(Path(sys.argv[1]), Path(sys.argv[2]))
        del sys.argv[1:]
    unittest.main()
