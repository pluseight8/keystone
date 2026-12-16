#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Test local Preview signing with a disposable key. Pass the freshly built pair of APKs."""

import hashlib
import os
from pathlib import Path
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
        keys.sign_preview(key, password, expected, tools, preview, signed)
        install.inspect(signed, tools, expected, install.PREVIEW)
        with zipfile.ZipFile(preview) as before, zipfile.ZipFile(signed) as after:
            for name in ("AndroidManifest.xml", "classes.dex", "resources.arsc", "res/xml/data_extraction_rules.xml",
                         *(f"lib/{abi}/libkeystone_android.so" for abi in install.ABIS)):
                if before.read(name) != after.read(name):
                    raise RuntimeError("Preview payload changed during signing")
        if original != install.digest(key):
            raise RuntimeError("Signing key changed")
    print("Disposable Preview signer, package boundaries and payload checks passed")


if __name__ == "__main__":
    if len(sys.argv) == 3 and not sys.argv[1].startswith("-"):
        verify_pair(Path(sys.argv[1]), Path(sys.argv[2]))
        del sys.argv[1:]
    unittest.main()
