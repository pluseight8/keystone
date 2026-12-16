#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify deterministic, allowlisted Android installation archives without signing keys or an SDK."""

import hashlib
from io import BytesIO
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import preview_kit as kit


class PreviewKitTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git("init", "--quiet", "--object-format=sha1")
        for name in kit.FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("trusted " + name)
        (self.root / kit.ANDROID / "other.txt").write_text("excluded")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                        "-c", "commit.gpgSign=false", *args], cwd=self.root).decode().strip()

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "fixture")
        self.revision = self.git("rev-parse", "HEAD")

    def test_only_the_pinned_regular_blobs_are_included(self):
        first = self.revision
        name, data = kit.contents(self.root)
        (self.root / kit.ANDROID / "install.py").write_text("uncommitted")
        (self.root / kit.ANDROID / "test.p12").write_text("untracked")
        self.assertEqual(kit.contents(self.root), (name, data))
        self.commit()
        self.assertNotEqual(kit.contents(self.root)[1], data)
        self.assertEqual(kit.contents(self.root, first), (name, data))
        self.assertEqual(name, "Keystone-Preview-Linux-" + first[:12] + ".zip")
        self.assertNotIn(b"uncommitted", data)
        self.assertNotIn(b"excluded", data)
        self.assertNotIn(b"untracked", data)
        prefix = name[:-4] + "/"
        with zipfile.ZipFile(BytesIO(data)) as archive:
            expected = {"SOURCE_COMMIT", "README.ru.txt", "SHA256SUMS", "net/LICENSE.md",
                        "net/licenses/Apache-2.0.txt", "net/licenses/MIT.txt",
                        *(kit.ANDROID + script for script in ("preview_key.py", "install.py", "ui_payload.py"))}
            self.assertEqual(archive.namelist(), sorted(prefix + f for f in expected))
            self.assertEqual(archive.read(prefix + "SOURCE_COMMIT"), (first + "\n").encode())
            self.assertTrue(all(stat.S_ISREG(entry.external_attr >> 16)
                                and entry.compress_type == zipfile.ZIP_STORED for entry in archive.infolist()))
            digests = "".join(hashlib.sha256(archive.read(prefix + n)).hexdigest() + "  " + n + "\n"
                              for n in sorted(expected - {"SHA256SUMS"}))
            self.assertEqual(archive.read(prefix + "SHA256SUMS"), digests.encode())

    def test_incomplete_or_linked_source_is_refused(self):
        path = self.root / kit.FILES[-1]
        path.unlink()
        self.commit()
        with self.assertRaises(ValueError):
            kit.contents(self.root)
        path.symlink_to("other.txt")
        self.commit()
        with self.assertRaises(ValueError):
            kit.contents(self.root)

    def test_requires_a_full_commit(self):
        for ref in ("HEAD", self.revision[:12], "--help", self.git("rev-parse", "HEAD^{tree}")):
            with self.assertRaises(ValueError):
                kit.contents(self.root, ref)

    def test_output_is_new_and_complete(self):
        name, data = kit.contents(self.root)
        target = self.root / name
        target.symlink_to("missing.zip")
        with self.assertRaises(FileExistsError):
            kit.publish(self.root, name, data)
        self.assertFalse((self.root / "missing.zip").exists())
        target.unlink()
        kit.publish(self.root, name, data)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            kit.publish(self.root, name, b"different")
        self.assertEqual(target.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
