#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Load an installed-format ARM64 APK library and run native tests under two Android kernels."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ANDROID = HERE.parent
# Android 15 AOSP ARM64 r02. The system logical partition is a single
# extent at 3 MiB on this exact disk. Refuse a different layout.
SYSTEM = "794b4c44ed71c18399fdc20027212e2cdbb2cb9c8616daf2996983d79bccf1ff"
RUNTIME = "0a0c915eb302579fdeefd956bc3b042af0b08d19c3cc3e792607920dc705798a"
KERNELS = {
    4096: "a9dda2ae115395ea352bca2201294b4df0020a7f425cbfae879ee66a03a8f19f",
    16384: "e8ac73e75665e94ae692c782cdde9a5f98f905d47eee4d9fde48892510232a58",
}


def digest(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def checked(path, expected):
    if digest(path) != expected:
        raise ValueError(f"Unexpected image digest for {path.name}")


def ramdisk(path, files):
    # Emit a newc initramfs in memory. Device nodes exist only in the guest.
    with gzip.GzipFile(filename=path, mode="xb", mtime=0, compresslevel=2) as out:
        inode = 0

        def add(name, mode, content=b"", major=0, minor=0, uid=0):
            nonlocal inode
            inode += 1
            encoded = name.encode("ascii") + b"\0"
            fields = inode, mode, uid, uid, 1, 0, len(content), 0, 0, major, minor, len(encoded), 0
            header = b"070701" + b"".join(b"%08x" % value for value in fields) + encoded
            out.write(header + bytes(-len(header) % 4))
            out.write(content + bytes(-len(content) % 4))

        directories = {"dev", "proc", "system", "system/bin", "system/lib64"}
        for name in files:
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("Invalid guest path")
            directories.update(str(p) for p in Path(name).parents if p != Path("."))
        if "driver.dex" in files:
            directories.update(("sys", "system/framework", "system/framework/arm64"))
            for directory in ("data", "data/dalvik-cache", "data/dalvik-cache/arm64", "data/local", "data/local/tmp"):
                add(directory, stat.S_IFDIR | 0o700, uid=10001)
        for directory in sorted(directories):
            add(directory, stat.S_IFDIR | 0o755)
        add("tmp", stat.S_IFDIR | 0o700, uid=10001)
        add("dev/console", stat.S_IFCHR | 0o600, major=5, minor=1)
        for name, minor in (("null", 3), ("random", 8), ("urandom", 9), ("zero", 5)):
            add("dev/" + name, stat.S_IFCHR | 0o666, major=1, minor=minor)
        for name, source in files.items():
            add(name, stat.S_IFREG | 0o555, source.read_bytes())
            if name.startswith("apex/com.android.runtime/"):
                subdir = "bin/" if name.endswith("linker64") else "lib64/"
                add("system/" + subdir + source.name, stat.S_IFLNK | 0o777, ("../../" + name).encode("ascii"))
        add("TRAILER!!!", 0)


def bionic(work, image):
    def extract(disk, src, dest):
        subprocess.run(["debugfs", "-R", f"dump /{src} {dest}", disk], check=True, cwd=work)
        if not (work / dest).is_file():
            raise ValueError(f"Could not extract {src}")

    checked(image, SYSTEM)
    extract(str(image) + "?offset=3145728", "system/apex/com.android.runtime.apex", "runtime.apex")
    checked(work / "runtime.apex", RUNTIME)
    with zipfile.ZipFile(work / "runtime.apex") as apex:
        apex.extract("apex_payload.img", work)
    files = {}
    for path in ("bin/linker64", "lib64/bionic/libc.so", "lib64/bionic/libm.so",
                 "lib64/bionic/libdl.so", "lib64/bionic/libdl_android.so"):
        name = Path(path).name
        extract("apex_payload.img", path, name)
        files["apex/com.android.runtime/" + path] = work / name
    return files


def compile_tests(work, packaged):
    ndk = Path(os.environ["ANDROID_NDK_HOME"]).resolve() / "toolchains/llvm/prebuilt/linux-x86_64/bin"
    clang = ndk / "aarch64-linux-android29-clang"
    for source, target, option in (("guest.c", "init", "-static"), ("probe.c", "probe", "-ldl")):
        subprocess.run([clang, "-Wall", "-Wextra", "-Werror", "-O2", "-Wl,-z,max-page-size=16384",
                        HERE / source, option, "-o", work / target], check=True)
    env = dict(os.environ, PATH=str(ndk) + os.pathsep + os.environ["PATH"],
               CC_aarch64_linux_android=clang.name, AR_aarch64_linux_android="llvm-ar",
               CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER=clang.name)

    def cargo(*command):
        build = subprocess.check_output([
            sys.executable, "-IB", ANDROID / "native_build.py", "aarch64-linux-android",
            *command, "--message-format=json-render-diagnostics",
        ], env=env)
        artifact, = [row for row in map(json.loads, build.splitlines())
                     if row["reason"] == "compiler-artifact" and row["target"]["name"] == "keystone_android"]
        return artifact

    # Bind the separate test executable to a checkout that reproduces the
    # installed library, including build.sh's stripping step.
    library, = [path for path in cargo("build")["filenames"] if path.endswith(".so")]
    subprocess.run([ndk / "llvm-strip", "-o", work / "rebuilt.so", library], check=True)
    if digest(work / "rebuilt.so") != digest(packaged):
        raise ValueError("The rebuilt ARM64 library differs from the pinned APK")
    shutil.copyfile(cargo("test", "--no-run")["executable"], work / "tests")


def prepare_kernel(work, source, pages):
    saved = work / f"kernel-{pages}.gz"
    shutil.copyfile(source, saved)
    checked(saved, KERNELS[pages])
    kernel = work / f"kernel-{pages}"
    with gzip.open(saved, "rb") as compressed, kernel.open("xb") as raw:
        shutil.copyfileobj(compressed, raw)
    return kernel


def boot(work, kernel, pages, art=False):
    # No NIC, drive, shared filesystem, host KVM or guest peripherals beyond the console.
    result = subprocess.run([
        "qemu-system-aarch64", "-no-user-config", "-nodefaults", "-accel", "tcg", "-machine", "virt,gic-version=3",
        # ART reserves a large LinearAlloc address range even in interpreter mode.
        "-cpu", "max", "-smp", "1", "-m", "5632" if art else "1536",
        "-display", "none", "-monitor", "none", "-serial", "stdio",
        "-nic", "none", "-no-reboot", "-kernel", kernel, "-initrd", work / "init.gz", "-append",
        "console=ttyAMA0 rdinit=/init panic=-1", "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
    ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=420 if art else 240)
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    versions = [m[1] for line in lines
                if (m := re.fullmatch(rf"KNP_KERNEL=([a-zA-Z0-9._+-]+) ARCH=aarch64 PAGE={pages}", line))]
    passed = [int(m[1]) for line in lines
              if (m := re.match(r"test result: ok\. ([1-9][0-9]*) passed; 0 failed; 0 ignored; 0 measured; 0 filtered out;", line))]
    if (result.returncode or len(versions) != 1 or len(passed) != 1 or
            f"KNP_BIONIC_PAGE={pages} RESOLVED=11" not in lines or "KNP_GUEST_STATUS=0" not in lines):
        status = [line for line in lines if re.fullmatch(r"KNP_GUEST_STATUS=[0-9]+", line)]
        milestones = [name for name, marker in (
            ("kernel", "Linux version "), ("init", "KNP_KERNEL="), ("bionic", "KNP_BIONIC_PAGE="),
            ("rust", "test result: ok."), ("art", "KNP_ART_ENTER"), ("jni", "KNP_ART_JNI_OK"),
            ("panic", "Kernel panic"), ("memory", "Out of memory:"), ("shutdown", "Power down"),
        ) if any(marker in line for line in lines)]
        raise RuntimeError(f"ARM64 {pages}-byte page check failed, QEMU exit {result.returncode}, "
                           f"guest status {status or 'unavailable'}, observed {milestones}")
    result = dict(kernel=versions[0], kernel_sha256=digest(kernel), page_bytes=pages, native_tests=passed[0],
                  resolved_jni_symbols=11)
    if art:
        markers = [s for s in lines if s.startswith(("KNP_ART_", "KNP_GUEST_STATUS="))]
        if markers != ["KNP_ART_ENTER", "KNP_ART_JNI_OK METHODS=11", "KNP_GUEST_STATUS=0"]:
            raise RuntimeError(f"Incomplete ART JNI result on {pages}-byte pages")
        result["art_jni_methods_checked"] = 11
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--signer-sha256", required=True)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--art", action="store_true", help="Also invoke the Kotlin bridge from the APK under Android ART")
    parser.add_argument("--kernel-16k", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new output file")
    image = Path(os.environ["ANDROID_HOME"]).resolve() / "system-images/android-35/default/arm64-v8a"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        apk = work / "client.apk"
        shutil.copyfile(args.apk, apk)
        subprocess.run([sys.executable, "-IB", ANDROID / "install.py", apk, "--sha256", args.sha256,
                        "--signer-sha256", args.signer_sha256, *(["--preview"] if args.preview else [])], check=True)
        small = prepare_kernel(work, image / "kernel-ranchu", 4096)
        large = prepare_kernel(work, args.kernel_16k, 16384)
        files = bionic(work, image / "system.img")
        with zipfile.ZipFile(apk) as client:
            (work / "libkeystone_android.so").write_bytes(client.read("lib/arm64-v8a/libkeystone_android.so"))
        compile_tests(work, work / "libkeystone_android.so")
        files.update({name: work / name for name in ("libkeystone_android.so", "init", "probe", "tests")})
        if args.art:
            sys.path.insert(0, str(HERE))
            from art_check import prepare
            files.update(prepare(work, image / "system.img", apk))
            checked(image / "system.img", SYSTEM)
        ramdisk(work / "init.gz", files)
        checks = [boot(work, kernel, pages, args.art) for kernel, pages in ((small, 4096), (large, 16384))]
        report = dict(apk_sha256=digest(apk), library_sha256=digest(work / "libkeystone_android.so"),
                      tests_sha256=digest(work / "tests"), rebuilt_library_matches=True,
                      runtime_apex_sha256=RUNTIME, guests=checks)
        if args.art:
            report.update(system_sha256=SYSTEM, art_driver_sha256=digest(files["driver.dex"]),
                          rebuilt_dex_matches=True)
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
