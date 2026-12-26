#!/usr/bin/python3 -IB
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Wrap a trusted portable archive for offline installation on Bazzite."""

import argparse
import hashlib
import os
from pathlib import Path
import tempfile
import zipfile


def build(archive, expected, output):
    payload = archive.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("archive digest mismatch")
    # Keep the loader and the archive together. Do not import from Downloads.
    with tempfile.NamedTemporaryFile(dir=output.parent) as staged:
        staged.write(b"#!/usr/bin/python3 -IB\n")
        with zipfile.ZipFile(staged, "w") as package:
            for name, content in (
                ("__main__.py", Path(__file__).with_name("install_bundle.py").read_bytes()),
                ("portable.py", Path(__file__).with_name("portable.py").read_bytes()),
                ("payload.sha256", expected.encode("ascii")),
                ("payload.tar", payload),
            ):
                package.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_DEFLATED)
        staged.flush()
        os.fchmod(staged.fileno(), 0o700)
        os.fsync(staged.fileno())
        os.link(staged.name, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.archive, args.sha256, args.output)
    with args.output.open("rb") as stream:
        print(hashlib.file_digest(stream, "sha256").hexdigest(), args.output)
