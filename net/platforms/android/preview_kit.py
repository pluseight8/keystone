#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Package only the Android Preview installation tools from a trusted Keystone commit."""

import argparse
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


ANDROID = "net/platforms/android/"
FILES = (
    "net/LICENSE.md", "net/licenses/Apache-2.0.txt", "net/licenses/MIT.txt",
    ANDROID + "install.py", ANDROID + "preview_key.py", ANDROID + "ui_payload.py",
    ANDROID + "preview-kit.ru.txt",
)


def git(root, *args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root, timeout=30)


def contents(root, commit=None):
    if commit is None:
        commit = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", commit) or git(root, "cat-file", "-t", commit) != b"commit\n":
        raise ValueError("Expected a full Git commit ID")
    # Read fixed regular blobs directly. Never copy an uncommitted script,
    # recurse into a local directory or follow a checkout symlink.
    tree = git(root, "ls-tree", "-rz", commit, "--", *FILES)
    blobs = {}
    for row in tree.split(b"\0"):
        if not row:
            continue
        fields, path = row.decode("ascii").split("\t", 1)
        mode, kind, blob = fields.split()
        if mode != "100644" or kind != "blob" or path not in FILES or path in blobs:
            raise ValueError("Unexpected installation kit input")
        blobs[path] = git(root, "cat-file", "blob", blob)
    if set(blobs) != set(FILES) or not all(blobs.values()):
        raise ValueError("Missing installation kit input")
    blobs["README.ru.txt"] = blobs.pop(ANDROID + "preview-kit.ru.txt")
    blobs["SOURCE_COMMIT"] = (commit + "\n").encode("ascii")
    blobs["SHA256SUMS"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                                    for name, data in sorted(blobs.items())).encode("ascii")
    label = "Keystone-Preview-Linux-" + commit[:12]
    result = BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(blobs.items()):
            item = zipfile.ZipInfo(f"{label}/{name}", (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, data)
    return label + ".zip", result.getvalue()


def publish(directory, name, data):
    # Do not replace an earlier archive or expose a partial write.
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        candidate = Path(scratch) / name
        with candidate.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        candidate.chmod(0o600)
        os.link(candidate, directory / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", help="full 40-digit Git commit ID (default HEAD)")
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument("--output-dir", type=Path, help="existing directory for a new ZIP")
    commands.add_argument("--verify", type=Path, help="verify the complete ZIP without extracting it")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    try:
        name, data = contents(root, args.commit)
        if args.verify is not None:
            if (not args.verify.is_file() or args.verify.stat().st_size != len(data)
                    or args.verify.read_bytes() != data):
                parser.error("ZIP differs from the selected commit")
        else:
            publish(args.output_dir, name, data)
        print(f"{hashlib.sha256(data).hexdigest()}  {name}")
    except FileExistsError:
        parser.error("choose an output directory without this archive")
    except (OSError, subprocess.SubprocessError, ValueError):
        parser.error("check the trusted Git commit, installation tool files and output location")


if __name__ == "__main__":
    main()
