#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Offline tests for local installation and registration preflight."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.state = Path(private.name, "participant")
        self.record = self.state.with_suffix(".enrollment")
        self.device = self.state.parent / "device"
        self.seed = self.device / "identity.seed"

    def register(self):
        self.state.mkdir(mode=0o700)
        self.device.mkdir(mode=0o700)
        self.record.write_text(json.dumps({"node": "ab" * 32, "peer": None, "device": str(self.device)}))
        self.record.chmod(0o600)

    def test_new_user_check_does_not_create_files(self):
        self.assertIn("No participant enrollment", setup.enrollment(self.state))
        self.assertEqual(list(self.state.parent.iterdir()), [])

    def test_metadata_check_never_opens_or_displays_the_identity(self):
        self.register()
        self.seed.write_bytes(bytes(32))
        self.seed.chmod(0o600)
        with patch.object(Path, "open", side_effect=AssertionError("unexpected file open")):
            message = setup.enrollment(self.state)
        self.assertIn("metadata found", message)
        self.assertNotIn(str(self.device), message)
        self.assertNotIn("ab" * 32, message)

    def test_missing_insecure_or_linked_key_is_not_replaced(self):
        self.register()
        original = self.record.read_bytes()
        with self.assertRaisesRegex(ValueError, "Registered key"):
            setup.enrollment(self.state)
        self.assertFalse(self.seed.exists())
        self.seed.write_bytes(bytes(32))
        self.seed.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Registered key"):
            setup.enrollment(self.state)
        other = self.device / "other"
        self.seed.rename(other)
        other.chmod(0o600)
        self.seed.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "Registered key"):
            setup.enrollment(self.state)
        self.assertTrue(self.seed.is_symlink())
        self.assertEqual(self.record.read_bytes(), original)

    def test_orphaned_or_malformed_enrollment_fails_closed(self):
        self.register()
        self.state.rmdir()
        with self.assertRaisesRegex(ValueError, "Incomplete enrollment"):
            setup.enrollment(self.state)
        self.assertFalse(self.state.exists())
        self.state.mkdir(mode=0o700)
        self.record.write_text("{")
        with self.assertRaisesRegex(ValueError, "Incomplete enrollment"):
            setup.enrollment(self.state)
        self.assertEqual(self.record.read_text(), "{")


class InstallerTests(unittest.TestCase):
    def test_reject_root_and_relative_data_home(self):
        with patch.object(os, "geteuid", return_value=0), self.assertRaisesRegex(ValueError, "without sudo"):
            setup.runtime()
        with self.assertRaisesRegex(ValueError, "absolute"):
            setup.install(Path("relative"), True)

    def test_shallow_and_dirty_checkouts_are_rejected(self):
        for responses, message in ((["true"], "full clone"), (["false", "a" * 40, " M net/Cargo.lock"], "clean")):
            with patch.object(setup.build_package, "output", side_effect=responses):
                with self.assertRaisesRegex(ValueError, message):
                    setup.source_revision()

    def test_checkout_change_during_build_cannot_switch_current(self):
        def build(work, revision, offline):
            self.assertTrue(offline)
            self.assertEqual(revision, "a" * 40)
            path = work / "package.tar"
            path.write_bytes(b"private package")
            return path

        with (tempfile.TemporaryDirectory() as work,
              patch.object(setup, "require_commands"),
              patch.object(setup, "source_revision", side_effect=["a" * 40, "b" * 40]),
              patch.object(setup, "build", side_effect=build),
              patch.object(setup.portable, "manage") as manage):
            with self.assertRaisesRegex(ValueError, "Checkout changed"):
                setup.install(Path(work), True)
            manage.assert_not_called()
            self.assertEqual(list(Path(work).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
