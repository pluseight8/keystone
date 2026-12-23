# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Build Android native code without embedding absolute developer source paths."""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zipfile

ANDROID = Path(__file__).resolve().parent
MANIFEST = ANDROID / "native/Cargo.toml"
TARGETS = ("aarch64-linux-android", "x86_64-linux-android")


def path_flags(packages, net):
    # Registry and vendored dependency layouts may use different directory
    # names. Map each crate to the same public name and version in either case.
    roots = {str(net): "/keystone/net"}
    for package in packages:
        directory = Path(package["manifest_path"]).parent
        if package["source"] is None and directory.is_relative_to(net):
            continue
        name = package["name"] + "-" + package["version"]
        if directory.name == name:
            roots[str(directory.parent)] = "/rust-deps"
        else:
            roots[str(directory)] = "/rust-deps/" + name
    # rustc uses the last matching prefix, so put the specific roots last.
    if any("\x1f" in root or "\n" in root for root in roots):
        raise ValueError("Choose an Android source path without control characters")
    return ["--remap-path-prefix=" + path + "=" + roots[path] for path in sorted(roots)]


def compile_command(target, command, env):
    if target not in TARGETS:
        raise ValueError("Expected one of the supported Android targets")
    options = ["--locked", "--manifest-path", str(MANIFEST)]
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", *options, "--format-version=1", "--filter-platform", target], env=env))
    maps = path_flags(metadata["packages"], ANDROID.parents[1])
    args = ["cargo", *command, *options, "--release", "--target", target]
    # Never override the caller's target-specific hardening with a new
    # target flag list. Cargo will prefer explicit environment flags over
    # build.rustflags. Append to those when set, including an empty value.
    if "CARGO_ENCODED_RUSTFLAGS" in env or "RUSTFLAGS" in env:
        encoded = env.get("CARGO_ENCODED_RUSTFLAGS")
        if encoded is None:
            original = env["RUSTFLAGS"].split()
        else:
            original = encoded.split("\x1f") if encoded else []
        env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(original + maps)
    else:
        args.extend(["--config", "build.rustflags=" + json.dumps(maps, ensure_ascii=False)])
    return args


def check_archive(path):
    """Require clean build metadata before replacing the caller's APK."""
    libraries = {"lib/" + abi + "/libkeystone_android.so" for abi in ("arm64-v8a", "x86_64")}
    roots = {ANDROID.parents[1], Path.home(), Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))}
    prefixes = [os.fsencode(p) + b"/" for p in roots
                if p.is_absolute() and p not in (Path("/"), Path("/keystone/net"))]
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        if len(set(names)) != len(names) or not libraries <= set(names):
            raise ValueError("Expected both Android libraries and unique APK entries")
        for entry in package.infolist():
            if entry.date_time != (1980, 1, 1, 0, 0, 0):
                raise ValueError("Unexpected Android archive time")
            fields = entry.extra
            while len(fields) >= 4:
                kind, size = struct.unpack_from("<HH", fields)
                if kind in (0x5455, 0x5855, 0x7855, 0x7875):
                    raise ValueError("Unexpected Unix timestamp or owner in APK")
                fields = fields[4 + size:]
            if entry.filename in libraries:
                data = package.read(entry)
                if any(prefix in data for prefix in prefixes) or b"/.cargo/registry/" in data:
                    raise ValueError("Local source path found in Android library. Check Rust flags.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--check-apk":
        try:
            check_archive(sys.argv[2])
        except ValueError as error:
            sys.exit(str(error))
        sys.exit(0)
    environment = os.environ.copy()
    arguments = compile_command(sys.argv[1], sys.argv[2:], environment)
    os.execvpe("cargo", arguments, environment)
