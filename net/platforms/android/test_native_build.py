# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise compiler path mapping and inspect the two locally signed Android packages."""

from io import BytesIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_build


class PathTests(unittest.TestCase):
    def test_local_registry_and_vendor_names(self):
        net = Path("/private build/net")
        packages = [
            dict(source=None, manifest_path=str(net / "platforms/android/native/Cargo.toml")),
            dict(source="registry", name="aaa", version="1.1.0",
                 manifest_path="/local/cache/aaa-1.1.0/Cargo.toml"),
            dict(source="registry", name="bbb", version="0.3.1",
                 manifest_path="/private build/net/vendor/bbb/Cargo.toml"),
        ]
        self.assertEqual(native_build.path_flags(packages, net), [
            "--remap-path-prefix=/local/cache=/rust-deps",
            "--remap-path-prefix=/private build/net=/keystone/net",
            "--remap-path-prefix=/private build/net/vendor/bbb=/rust-deps/bbb-0.3.1",
        ])

    @patch("native_build.subprocess.check_output", return_value=b'{"packages":[]}')
    def test_cargo_flags_keep_target_configuration_and_environment(self, run):
        target = native_build.TARGETS[0]
        args = native_build.compile_command(target, ["test", "--no-run"], {})
        self.assertIn("--locked", args)
        self.assertEqual(args[:3], ["cargo", "test", "--no-run"])
        self.assertIn("--filter-platform", run.call_args.args[0])
        self.assertEqual(args[-2], "--config")
        self.assertTrue(args[-1].startswith("build.rustflags="))
        self.assertTrue(json.loads(args[-1].split("=", 1)[1])[0].endswith("=/keystone/net"))
        for env, expected in [
            (dict(RUSTFLAGS="-C opt-level=2"), ["-C", "opt-level=2"]),
            (dict(RUSTFLAGS="ignored", CARGO_ENCODED_RUSTFLAGS="-L\x1fa b"), ["-L", "a b"]),
            (dict(CARGO_ENCODED_RUSTFLAGS=""), []),
        ]:
            args = native_build.compile_command(target, ["build"], env)
            self.assertNotIn("--config", args)
            flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")
            self.assertEqual(flags[:-1], expected)
            self.assertTrue(flags[-1].endswith("=/keystone/net"))

    def test_control_characters_cannot_create_extra_compiler_arguments(self):
        with self.assertRaises(ValueError):
            native_build.path_flags([], Path("/private\x1fargument"))


class ArchiveTests(unittest.TestCase):
    @staticmethod
    def apk(*, payload=b"/rust-deps/a-1.0/src/lib.rs", extra=b"", year=1980,
            abis=("arm64-v8a", "x86_64")):
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for abi in abis:
                entry = zipfile.ZipInfo("lib/" + abi + "/libkeystone_android.so",
                                        (year, 1, 1, 0, 0, 0))
                entry.extra = extra
                archive.writestr(entry, payload)
        return stream

    def test_both_libraries_must_be_present(self):
        native_build.check_archive(self.apk())
        with self.assertRaisesRegex(ValueError, "both Android libraries"):
            native_build.check_archive(self.apk(abis=("x86_64",)))

    def test_local_paths_are_rejected_without_printing_them(self):
        for prefix in (b"/private/.cargo/registry/", os.fsencode(native_build.ANDROID) + b"/"):
            with self.assertRaisesRegex(ValueError, "Local source path") as failure:
                native_build.check_archive(self.apk(payload=prefix + b"secret/src/lib.rs"))
            self.assertNotIn("secret", str(failure.exception))

    def test_timestamps_and_host_owner_metadata_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "archive time"):
            native_build.check_archive(self.apk(year=2026))
        for field in (b"UT", b"UX", b"Ux", b"ux"):
            with self.assertRaisesRegex(ValueError, "timestamp or owner"):
                native_build.check_archive(self.apk(extra=b"AB\x01\0X" + field + b"\0\0"))


if __name__ == "__main__":
    for apk in sys.argv[1:]:
        native_build.check_archive(apk)
    unittest.main(argv=sys.argv[:1])
