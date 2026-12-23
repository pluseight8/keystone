#!/usr/bin/env python3
"""Build the scoped client for Arch or stage the same payload for Fedora/portable use."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
TARGET = "x86_64-unknown-linux-gnu"


def output(*args):
    return subprocess.check_output(args, cwd=REPO, text=True).strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy(source, destination, mode=0o644):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(mode)


def notices(dest, source):
    cargo = ["--manifest-path", str(source / "net/Cargo.toml"), "--locked", "--offline"]
    packages = json.loads(
        output(
            "cargo",
            "metadata",
            *cargo,
            "--format-version",
            "1",
            "--filter-platform",
            TARGET,
        )
    )["packages"]
    tree = output(
        "cargo",
        "tree",
        *cargo,
        "-p",
        "keystone-node",
        "--target",
        TARGET,
        "--edges",
        "normal,build",
        "--no-dedupe",
        "--prefix",
        "none",
        "--format",
        "{p}",
    )
    used = {tuple(line.split()[:2]) for line in tree.splitlines()}
    inventory = []
    for package in sorted(packages, key=lambda p: (p["name"], p["version"])):
        name, version = package["name"], package["version"]
        if not package["source"] or (name, f"v{version}") not in used:
            continue
        crate = Path(package["manifest_path"]).parent
        license_dir = dest / "crates" / f"{name}-{version}"
        inputs = [
            p
            for p in crate.rglob("*")
            if p.is_file()
            and p.name.lower().startswith(
                ("license", "licence", "copyright", "notice", "copying")
            )
        ]
        if package["license_file"]:
            inputs.append(crate / package["license_file"])
        if not inputs:
            raise ValueError(f"review missing dependency notice for {name} {version}")
        for path in inputs:
            relative = path.resolve().relative_to(crate.resolve())
            copy(path, license_dir / relative)
        inventory.append(
            {"name": name, "version": version, "license": package["license"]}
        )
    (dest / "crates.json").write_text(json.dumps(inventory, indent=2) + "\n")
    rust_docs = Path(output("rustc", "--print", "sysroot")) / "share/doc/rust"
    copy(rust_docs / "COPYRIGHT-library.html", dest / "rust/COPYRIGHT-library.html")
    for path in (rust_docs / "licenses").glob("*.txt"):
        copy(path, dest / "rust/licenses" / path.name)
    copy(source / "net/LICENSE.md", dest / "LICENSE.md")
    for path in (source / "net/licenses").glob("*.txt"):
        copy(path, dest / "licenses" / path.name)


def build(args):
    if not re.fullmatch(r"[a-f0-9]{40}", args.worker_commit) or not re.fullmatch(
        r"[a-f0-9]{64}", args.worker_sha256
    ):
        raise ValueError("supply the complete source commit and SHA-256")
    if args.release < 1:
        raise ValueError("release must be positive")
    package_commit = args.package_commit or output("git", "rev-parse", "HEAD")
    if not re.fullmatch(r"[a-f0-9]{40}", package_commit):
        raise ValueError("supply the complete packaging commit")
    modules = ("client_gui", "app_profile", "connection_code", "participant", "vpn_underlay",
               "vpn_application", "ip_client", "ip_gateway", "netns_lab")
    # A separate packaging revision identifies the actual launcher and recipe.
    inputs = [
        HERE / name
        for name in (
            "build_package.py",
            "PKGBUILD.in",
            "org.keystone.Network.Scope.desktop",
        )
    ]
    inputs.extend(HERE.parent / f"{module}.py" for module in modules)
    subprocess.run(
        ["git", "diff", "--quiet", package_commit, "--", *inputs], cwd=REPO, check=True
    )
    # Copy the exact supplied ELF before checking its bytes or handing it to makepkg.
    with tempfile.TemporaryDirectory(prefix="keystone-package-") as tmp:
        work = Path(tmp)
        payload = work / "payload"
        binary = payload / "usr/bin/keystone-node"
        copy(args.binary, binary, 0o755)
        if digest(binary) != args.worker_sha256:
            raise ValueError("worker SHA-256 mismatch")
        with binary.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
            raise ValueError("the worker must be a little-endian x86-64 ELF")
        for module in modules:
            copy(
                HERE.parent / f"{module}.py",
                payload / f"usr/lib/keystone-scope/{module}.py",
            )
        for command, module in (
            ("keystone-scope", "client_gui"),
            ("keystone-scope-profile", "ip_client"),
        ):
            launcher = binary.parent / command
            # Resolve once so an upgrade cannot mix a running GUI with a newer worker.
            if args.format == "portable":
                launcher.write_text(
                    '#!/bin/sh\nset -eu\nself=$(/usr/bin/readlink -f -- "$0")\n'
                    'root=${self%/bin/*}\n'
                    f'exec /usr/bin/python3 -EsB "$root/lib/keystone-scope/{module}.py" '
                    '--binary "$root/bin/keystone-node" "$@"\n'
                )
            else:
                launcher.write_text(
                    f"#!/bin/sh\nexec /usr/bin/python3 -EsB /usr/lib/keystone-scope/{module}.py "
                    '--binary /usr/bin/keystone-node "$@"\n'
                )
            launcher.chmod(0o755)
        desktop = HERE / "org.keystone.Network.Scope.desktop"
        subprocess.run(["desktop-file-validate", desktop], check=True)
        copy(desktop, payload / "usr/share/applications" / desktop.name)
        # Resolve the dependency tree from the specified worker revision even
        # when the checkout has moved on to different features or dependencies.
        source = work / "worker-source"
        archive = work / "worker-source.tar"
        subprocess.run(
            [
                "git",
                "archive",
                "--format=tar",
                "-o",
                archive,
                args.worker_commit,
                "net/Cargo.toml",
                "net/Cargo.lock",
                "net/crates",
                "net/platforms/android/native",
                "net/LICENSE.md",
                "net/licenses",
            ],
            cwd=REPO,
            check=True,
        )
        with tarfile.open(archive, "r:") as tree:
            tree.extractall(source, filter="data")
        notices(payload / "usr/share/licenses/keystone-scope", source)
        metadata = payload / "usr/share/keystone-scope/BUILD.json"
        metadata.parent.mkdir(parents=True)
        metadata.write_text(
            json.dumps(
                {
                    "package_commit": package_commit,
                    "format": args.format,
                    "release": args.release,
                    "worker_commit": args.worker_commit,
                    "worker_sha256": args.worker_sha256,
                    "scripts_sha256": {
                        p.name: digest(p)
                        for p in sorted(
                            (payload / "usr/lib/keystone-scope").glob("*.py")
                        )
                    },
                    "notice_toolchain": output("rustc", "--version"),
                },
                indent=2,
            )
            + "\n"
        )
        count = output("git", "rev-list", "--count", package_commit)
        version = f"0.1.0.r{count}.g{package_commit[:12]}"
        epoch = output("git", "show", "-s", "--format=%ct", package_commit)
        archive = work / "payload.tar"
        subprocess.run(
            [
                "tar",
                "--sort=name",
                "--mode=u=rwX,go=rX",
                f"--mtime=@{epoch}",
                "--owner=0",
                "--group=0",
                "-cf",
                archive,
                "-C",
                payload,
                "usr",
            ],
            check=True,
        )
        args.output.mkdir(parents=True, exist_ok=True)
        out = args.output.resolve()
        if args.format != "arch":
            dest = out / f"keystone-scope-{version}-{args.release}.{args.format}.tar"
            with archive.open("rb") as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            return dest
        recipe = (HERE / "PKGBUILD.in").read_text().replace("@DIGEST@", digest(archive))
        (work / "PKGBUILD").write_text(
            recipe.replace("@VERSION@", version).replace("@RELEASE@", str(args.release))
        )
        env = {
            **os.environ,
            "PACKAGER": "Keystone local build",
            "PKGDEST": str(out),
            "SOURCE_DATE_EPOCH": epoch,
        }
        package_paths = subprocess.check_output(
            ["makepkg", "--packagelist"], cwd=work, env=env, text=True
        ).splitlines()
        if len(package_paths) != 1 or Path(package_paths[0]).resolve().parent != out:
            raise ValueError(
                "makepkg configuration selects an unexpected package location"
            )
        subprocess.run(
            ["makepkg", "--clean", "--noconfirm", "--nosign"],
            cwd=work,
            env=env,
            umask=0o022,
            check=True,
        )
        return Path(package_paths[0]).resolve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("arch", "portable", "rpm-source"), default="arch")
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--worker-commit", required=True)
    parser.add_argument(
        "--package-commit", help="separate source revision of the launcher and recipe"
    )
    parser.add_argument("--worker-sha256", required=True)
    parser.add_argument("--release", type=int, default=1)
    parser.add_argument("--output", required=True, type=Path)
    package = build(parser.parse_args())
    print(json.dumps({"file": package.name, "sha256": digest(package)}))
