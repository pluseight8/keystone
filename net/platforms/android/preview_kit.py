#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Package Android Preview installation tools, optionally with one pinned, unconfigured APK."""

import argparse
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install
import preview_bundle as bundle
import ui_payload


ANDROID = "net/platforms/android/"
FILES = (
    "net/LICENSE.md", "net/licenses/Apache-2.0.txt", "net/licenses/MIT.txt",
    ANDROID + "install.py", ANDROID + "preview_key.py", ANDROID + "ui_payload.py",
    bundle.SDK_HELPER, ANDROID + "preview-kit.ru.txt",
)
BUNDLE_FILES = (*FILES[:-1], ANDROID + "preview_bundle.py", ANDROID + "preview-bundle.ru.txt")


def git(root, *args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root, timeout=30)


def verified_apk(path, sha256, signer):
    if (not all(isinstance(pin, str) and re.fullmatch("[a-f0-9]{64}", pin) for pin in (sha256, signer))
            or not path.is_file() or not os.environ.get("ANDROID_HOME")):
        raise ValueError("Expected an APK, two fingerprints and ANDROID_HOME")
    # Authenticate the exact bytes we package. A changing input path cannot
    # substitute another file between the SDK inspection and the archive.
    with path.open("rb") as source:
        data = source.read(bundle.MAX_APK + 1)
    if not 0 < len(data) <= bundle.MAX_APK or hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("Preview APK digest mismatch")
    tools = Path(os.environ["ANDROID_HOME"]) / "build-tools/35.0.0"
    with tempfile.TemporaryDirectory() as work:
        copy = Path(work) / bundle.APK
        copy.write_bytes(data)
        version = install.inspect(copy, tools, signer, install.PREVIEW)
    with zipfile.ZipFile(BytesIO(data)) as package:
        ui_payload.check_entries(package)
    return version, data


def contents(root, commit=None, *, apk=None, sha256=None, signer=None):
    if (apk is None) != (sha256 is None) or (apk is None) != (signer is None):
        raise ValueError("Provide all three APK arguments together")
    files = FILES if apk is None else BUNDLE_FILES
    if commit is None:
        commit = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", commit) or git(root, "cat-file", "-t", commit) != b"commit\n":
        raise ValueError("Expected a full Git commit ID")
    # Read fixed regular blobs directly. Never copy an uncommitted script,
    # recurse into a local directory or follow a checkout symlink.
    tree = git(root, "ls-tree", "-rz", commit, "--", *files)
    blobs = {}
    for row in tree.split(b"\0"):
        if not row:
            continue
        fields, path = row.decode("ascii").split("\t", 1)
        mode, kind, blob = fields.split()
        expected_mode = "100755" if path == bundle.SDK_HELPER else "100644"
        if mode != expected_mode or kind != "blob" or path not in files or path in blobs:
            raise ValueError("Unexpected installation kit input")
        blobs[path] = git(root, "cat-file", "blob", blob)
    if set(blobs) != set(files) or not all(blobs.values()):
        raise ValueError("Missing installation kit input")
    if apk is None:
        label = "Keystone-Preview-Linux-" + commit[:12]
        prefix = label + "/"
        blobs["README.ru.txt"] = blobs.pop(ANDROID + "preview-kit.ru.txt")
    else:
        version, data = verified_apk(apk, sha256, signer)
        label = f"Keystone-Preview-{version}-Linux-{commit[:12]}-{sha256[:12]}"
        prefix = ""  # Python runs the root __main__.py directly from the ZIP.
        blobs["README.ru.txt"] = blobs.pop(ANDROID + "preview-bundle.ru.txt")
        blobs["__main__.py"] = blobs.pop(ANDROID + "preview_bundle.py")
        blobs[bundle.APK] = data
        blobs[bundle.INFO] = f"{sha256}\n{signer}\n".encode("ascii")
    blobs["SOURCE_COMMIT"] = (commit + "\n").encode("ascii")
    blobs["SHA256SUMS"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                                    for name, data in sorted(blobs.items())).encode("ascii")
    result = BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(blobs.items()):
            item = zipfile.ZipInfo(prefix + name, (1980, 1, 1, 0, 0, 0))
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
    parser.add_argument("--apk", type=Path, action=install.Once, help="include this unconfigured Preview APK")
    parser.add_argument("--sha256", type=install.fingerprint, action=install.Once,
                        help="trusted SHA-256 of the included APK")
    parser.add_argument("--signer-sha256", type=install.fingerprint, action=install.Once,
                        help="trusted signer fingerprint of the included APK")
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument("--output-dir", type=Path, help="existing directory for a new ZIP")
    commands.add_argument("--verify", type=Path, help="verify the complete ZIP without extracting it")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    try:
        name, data = contents(root, args.commit, apk=args.apk, sha256=args.sha256, signer=args.signer_sha256)
        if args.verify is not None:
            if (not args.verify.is_file() or args.verify.stat().st_size != len(data)
                    or args.verify.read_bytes() != data):
                parser.error("ZIP differs from the selected inputs")
        else:
            publish(args.output_dir, name, data)
        print(f"{hashlib.sha256(data).hexdigest()}  {name}")
    except FileExistsError:
        parser.error("choose an output directory without this archive")
    except (install.Refused, zipfile.BadZipFile):
        parser.error("check Preview package, signing certificate, payload and Android SDK")
    except (OSError, subprocess.SubprocessError, ValueError):
        parser.error("check the trusted Git commit, optional APK and fingerprints, and output location")


if __name__ == "__main__":
    main()
