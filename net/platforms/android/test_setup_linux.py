#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check the SDK installer without fetching or running any vendor archive."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit

SCRIPT = Path(__file__).resolve().with_name("setup-linux.sh")


class SetupLinuxTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="android setup ")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def command(self, *args, success=False):
        result = subprocess.run(["bash", SCRIPT, *args], cwd=self.root, capture_output=True,
                                text=True, timeout=15, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode == 0, success, result)
        self.assertFalse(list(self.root.glob(".keystone-tools-*")))
        return result

    def test_manifest_pins_each_archive_once_and_includes_the_install_set_for_builds(self):
        minimal = self.command("--list", success=True).stdout.splitlines()
        full = self.command("--build", "--list", success=True).stdout.splitlines()
        self.assertEqual(full[:3], minimal)
        self.assertEqual(len(full), 6)
        names = []
        for row in full:
            digest, url = row.split()
            self.assertRegex(digest, "^[0-9a-f]{64}$")
            parts = urlsplit(url)
            self.assertEqual(parts.scheme, "https")
            self.assertIn(parts.netloc, {"github.com", "dl.google.com", "downloads.gradle.org"})
            self.assertFalse(parts.query or parts.fragment)
            names.append(Path(parts.path).name)
        self.assertEqual(len(set(names)), 6)
        for name, prefix in zip(names, ("OpenJDK", "build-tools_", "platform-tools_", "platform-", "gradle-", "android-ndk-")):
            self.assertTrue(name.startswith(prefix))

    def test_missing_or_changed_input_never_publishes_a_partial_install(self):
        if os.geteuid() == 0:
            result = self.command("--offline", self.root, "tools")
            self.assertIn("desktop user", result.stderr)
            return
        first = Path(self.command("--list", success=True).stdout.splitlines()[0].split()[1]).name
        out = self.root / "local 'tools'"
        self.assertIn("Missing archive", self.command("--offline", self.root, out).stderr)
        (self.root / first).write_bytes(b"damaged")
        failure = self.command("--build", "--offline", self.root, out)
        self.assertIn("SHA-256 mismatch", failure.stderr)
        self.assertEqual((self.root / first).read_bytes(), b"damaged")
        self.assertFalse(out.exists())

    def test_refuse_existing_paths_links_and_path_separators(self):
        held = self.root / "held"
        held.write_text("unchanged")
        link = self.root / "link"
        link.symlink_to("absent")
        for target in ("held", "link", "link/", ".", "two:paths", "control\nbyte"):
            with self.subTest(target=target):
                result = self.command("--offline", self.root, target)
                self.assertNotIn("Preparing", result.stdout)
        self.assertEqual(held.read_text(), "unchanged")
        self.assertTrue(link.is_symlink())
        self.assertFalse((self.root / "absent").exists())

    def test_download_requires_an_explicit_mode_and_a_destination(self):
        for args in ((), ("tools",), ("--offline",), ("--download",), ("--list", "other"),
                     ("--offline", "nonexistent", "tools")):
            with self.subTest(args=args):
                self.assertEqual(self.command(*args).returncode, 2)


if __name__ == "__main__":
    unittest.main()
