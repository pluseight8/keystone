#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify deterministic, allowlisted Android installation archives without signing keys or an SDK."""

from copy import copy
import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import preview_kit as kit


class PreviewKitTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git("init", "--quiet", "--object-format=sha1")
        for name in dict.fromkeys(kit.FILES + kit.BUNDLE_FILES):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("trusted " + name)
        (self.root / kit.bundle.SDK_HELPER).chmod(0o755)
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
                        kit.bundle.SDK_HELPER,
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

    def test_only_sdk_helper_has_executable_source_mode(self):
        for name in (kit.bundle.SDK_HELPER, kit.ANDROID + "preview_key.py"):
            path = self.root / name
            with self.subTest(script=name):
                previous = path.stat().st_mode
                path.chmod(0o644 if name == kit.bundle.SDK_HELPER else 0o755)
                self.commit()
                with self.assertRaises(ValueError):
                    kit.contents(self.root)
                path.chmod(previous)

    @patch.dict(os.environ, ANDROID_HOME="/sdk")
    def test_setup_via_zip_preserves_arguments_and_never_signs_or_extracts_the_apk(self):
        source = Path(__file__).resolve().parent
        for name in ("setup-linux.sh", "preview_bundle.py"):
            (self.root / kit.ANDROID / name).write_bytes((source / name).read_bytes())
        self.commit()
        with patch.object(kit.install, "inspect", return_value=53):
            _, data = kit.contents(self.root, **self.source())
        path = self.root / "Preview 'offline'.zip"
        path.write_bytes(data)
        marker = self.root / "executed"
        startup = self.root / "startup"
        startup.write_text("touch executed\n")

        def run(*args):
            return subprocess.run([sys.executable, "-IB", path, *args], cwd=self.root, text=True,
                                  env=dict(os.environ, BASH_ENV=str(startup), TMPDIR=str(self.root)),
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=15)

        before = set(self.root.iterdir())
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as work:
            destination = Path(work)
            with patch.object(kit.bundle.subprocess, "run") as invoke:
                args = ["--download", "tool $HOME 'name'"]
                kit.bundle.setup_sdk(archive, destination, args)
                invoke.assert_called_once()
                self.assertEqual(invoke.call_args.args[0][-2:], args)
                self.assertNotIn("BASH_ENV", invoke.call_args.kwargs["env"])
            self.assertEqual(list(destination.iterdir()), [destination / "setup-linux.sh"])
            self.assertEqual((destination / "setup-linux.sh").read_bytes(), (source / "setup-linux.sh").read_bytes())
        listing = run("sdk", "--list")
        self.assertEqual(listing.returncode, 0, listing)
        self.assertEqual(listing.stdout, subprocess.check_output(
            ["bash", source / "setup-linux.sh", "--list"], text=True))
        self.assertIn("sdk", run("--help").stdout)
        for args in (("sdk",), ("sdk", "--install", "unwanted"), ("sdk", "--download"),
                     ("sdk", "--list", "extra"), ("sdk", "--offline", "path"),
                     ("sdk", "--download", "test", "--output", "unwanted.apk")):
            self.assertEqual(run(*args).returncode, 2, args)
        rejected = run("sdk", "--offline", self.root, "tool $(touch executed)")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("desktop user" if os.geteuid() == 0 else "Missing archive", rejected.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(before, set(self.root.iterdir()))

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

    def source(self, *, extra=False):
        path = self.root / "test input.apk"
        with zipfile.ZipFile(path, "w") as archive:
            for name in sorted(kit.ui_payload.UI | kit.ui_payload.LIBRARIES):
                archive.writestr(name, b"fixture")
            if extra:
                archive.writestr("assets/peers.txt", b"unexpected contacts")
        return dict(apk=path, sha256=hashlib.sha256(path.read_bytes()).hexdigest(), signer="b" * 64)

    @patch.dict(os.environ, ANDROID_HOME="/sdk")
    def test_bundle_contains_checked_private_copy_and_pinned_tools(self):
        args = self.source()
        original = args["apk"].read_bytes()

        def inspect(copy, tools, signer, package):
            self.assertEqual(copy.read_bytes(), original)
            self.assertEqual((tools, signer, package), (Path("/sdk/build-tools/35.0.0"),
                                                       args["signer"], "org.keystone.net.preview"))
            args["apk"].write_bytes(b"replaced")
            return 51

        with patch.object(kit.install, "inspect", side_effect=inspect):
            name, data = kit.contents(self.root, **args)
            self.assertIn(f"-51-Linux-{self.revision[:12]}-{args['sha256'][:12]}", name)
            args["apk"].write_bytes(original)
            self.assertEqual((name, data), kit.contents(self.root, self.revision, **args))
        with zipfile.ZipFile(BytesIO(data)) as archive, tempfile.TemporaryDirectory() as temp:
            expected = {"__main__.py", "SOURCE_COMMIT", "README.ru.txt", "SHA256SUMS",
                        "net/LICENSE.md", "net/licenses/Apache-2.0.txt", "net/licenses/MIT.txt",
                        kit.bundle.APK, kit.bundle.INFO, kit.bundle.SDK_HELPER, *kit.bundle.TOOLS}
            self.assertEqual(archive.namelist(), sorted(expected))
            self.assertEqual(archive.read("__main__.py"), b"trusted net/platforms/android/preview_bundle.py")
            self.assertEqual(archive.read("README.ru.txt"), b"trusted net/platforms/android/preview-bundle.ru.txt")
            self.assertEqual(archive.read(kit.bundle.APK), original)
            extracted = Path(temp)
            options = kit.bundle.unpack(archive, extracted, True)
            self.assertEqual(options, [str(extracted / kit.bundle.APK), "--sha256", args["sha256"],
                                       "--signer-sha256", args["signer"]])
            self.assertEqual((extracted / kit.bundle.APK).read_bytes(), original)
            self.assertEqual({str(p.relative_to(temp)) for p in extracted.rglob("*") if p.is_file()},
                             {kit.bundle.APK, *kit.bundle.TOOLS})

    @patch.dict(os.environ, ANDROID_HOME="/sdk")
    def test_incomplete_or_mismatched_input_is_refused_before_sdk(self):
        full = self.source()
        with patch.object(kit.install, "inspect") as inspect:
            for key in full:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    kit.contents(self.root, **{k: v for k, v in full.items() if k != key})
            for invalid in (dict(sha256="f" * 64), dict(signer="b" * 63), dict(signer="b" * 64 + "\n")):
                with self.assertRaises(ValueError):
                    kit.contents(self.root, **(full | invalid))
            with patch.object(kit.bundle, "MAX_APK", 10), self.assertRaises(ValueError):
                kit.contents(self.root, **full)
            inspect.assert_not_called()

    @patch.dict(os.environ, ANDROID_HOME="/sdk")
    def test_refuse_configured_or_wrongly_signed_apk(self):
        with patch.object(kit.install, "inspect", return_value=51), self.assertRaises(ValueError):
            kit.contents(self.root, **self.source(extra=True))
        with patch.object(kit.install, "inspect", side_effect=kit.install.Refused), self.assertRaises(kit.install.Refused):
            kit.contents(self.root, **self.source())

    @patch.dict(os.environ, ANDROID_HOME="/sdk")
    def test_init_omits_apk_and_prepare_refuses_bad_pins_or_payload(self):
        with patch.object(kit.install, "inspect", return_value=51):
            _, data = kit.contents(self.root, **self.source())
        with zipfile.ZipFile(BytesIO(data)) as archive, tempfile.TemporaryDirectory() as temp:
            self.assertEqual(kit.bundle.unpack(archive, Path(temp), False), [])
            self.assertFalse((Path(temp) / kit.bundle.APK).exists())
            for name, replacement in ((kit.bundle.APK, b"changed"), (kit.bundle.INFO, b"wrong signer")):
                fresh = BytesIO()
                with zipfile.ZipFile(fresh, "w") as new:
                    for info in archive.infolist():
                        content = archive.read(info)
                        new.writestr(copy(info), replacement if info.filename == name else content)
                with zipfile.ZipFile(fresh) as other, tempfile.TemporaryDirectory() as work:
                    with self.assertRaises(ValueError):
                        kit.bundle.unpack(other, Path(work), True)
                    self.assertFalse((Path(work) / kit.bundle.APK).exists())


if __name__ == "__main__":
    unittest.main()
