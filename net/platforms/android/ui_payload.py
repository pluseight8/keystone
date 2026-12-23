# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Keep the complete compiled UI from the tested, unconfigured Android package."""

import hashlib
import io
from pathlib import Path
import re
import sys
import zipfile


# Keep an explicit allowlist. Adding an Android resource must update the
# payload gate before it can appear in a hosted build artifact.
UI = frozenset({
    "AndroidManifest.xml", "classes.dex", "resources.arsc",
    "res/xml/data_extraction_rules.xml", "res/xml/locales_config.xml",
    *(f"res/drawable/{name}_mark.xml" for name in ("keystone", "keystone_preview")),
    *(f"res/mipmap-anydpi-v{api}/{name}.xml" for api in (26, 33) for name in ("keystone", "keystone_preview")),
})
LIBRARIES = frozenset(f"lib/{abi}/libkeystone_android.so" for abi in ("arm64-v8a", "x86_64"))


def check_entries(package):
    names = package.namelist()
    entries = {name for name in names if not re.fullmatch(
        r"META-INF/(?:MANIFEST\.MF|[A-Za-z0-9_-]{1,8}\.(?:SF|RSA|EC|DSA))", name)}
    if (len(names) != len(set(names)) or entries != UI | LIBRARIES
            or any(not package.getinfo(name).file_size for name in entries)):
        raise ValueError("Expected the complete unconfigured Android build")


def compare(first, second, *, variants):
    """Check default main and Preview builds, or the same build after signing."""
    with zipfile.ZipFile(first) as a, zipfile.ZipFile(second) as b:
        check_entries(a)
        check_entries(b)
        for name in sorted(UI | LIBRARIES):
            differs = a.read(name) != b.read(name)
            if differs != (variants and name == "AndroidManifest.xml"):
                raise ValueError(f"Unexpected Android payload comparison for {name}")


def export_ui(apk, digest, destination):
    data = apk.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Android build changed after verification")
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        check_entries(package)
        files = {name: package.read(name) for name in sorted(UI)}
    destination.mkdir(mode=0o700)
    for name, content in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(content)
        print(hashlib.sha256(content).hexdigest(), name)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("Expected tested APK, its SHA-256 and a new UI directory")
    export_ui(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
