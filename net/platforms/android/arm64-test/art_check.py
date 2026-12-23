# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Additional inputs for the optional isolated Android Runtime probe."""

import os
from pathlib import Path
import shutil
import subprocess
import zipfile

HERE = Path(__file__).resolve().parent
ANDROID = HERE.parent
# Fixed file names on the Android 15 ARM64 r02 disk pinned by run.py.
# No directory extraction, host mounts or copying device linker policy.
SYSTEM_LIBS = """libbinder_ndk libdebugstore_cxx heapprofd_client_api liblog libartpalette-system
libz libbinder libpackagelistparser libapexsupport libselinux libvndksupport libcutils libpcre2
libtombstoned_client libprocessgroup libutils libcgrouprc libprocinfo""".split()
MODULE_LIBS = {
    "art": """libandroidio libart libartbase libartpalette libbase libc++ libdexfile libexpat
        libjavacore liblz4 liblzma libnativebridge libnativehelper libnativeloader libopenjdk
        libopenjdkjvm libprofile libsigchain libunwindstack""".split(),
    "i18n": "libandroidicu libicu libicu_jni libicui18n libicuuc".split(),
    "conscrypt": "libcrypto libjavacrypto libssl".split(),
    "os.statsd": ["libstats_jni", "libstatspull", "libstatssocket"],
}
RESOURCES = {
    "art": ["bin/dalvikvm64"] + ["javalib/" + s + ".jar" for s in
                                ("core-oj", "core-libart", "okhttp", "bouncycastle", "apache-xml")],
    "i18n": ["etc/icu/icudt75l.dat", "javalib/core-icu4j.jar"],
    "conscrypt": ["javalib/conscrypt.jar"],
    "tzdata": ["etc/tz/tzdata", "etc/tz/tz_version"],
}
PUBLIC = {"libc.so", "libdl.so", "libm.so", "libz.so", "liblog.so", "libicu.so",
          "libicuuc.so", "libicui18n.so", "libnativehelper.so", "libbinder_ndk.so"}


def compile_driver(work, apk):
    sdk = Path(os.environ["ANDROID_HOME"]).resolve()
    kotlin = Path(os.environ["KOTLIN_LIB"]).resolve()
    android = sdk / "platforms/android-35/android.jar"
    stdlib = kotlin / "kotlin-stdlib-2.0.21.jar"
    classes = work / "classes.jar"
    # Same compiler inputs as build.sh. No Bridge implementation in driver.dex.
    sources = ("DeviceKey", "DocumentIo", "VpnProfile", "KeystoneVpnService", "UnderlayTracker", "LocalParticipant",
               "UiProtection", "VpnProtection", "ModeTileService", "MainActivity")
    subprocess.run(["java", "-cp", str(kotlin / "*"), "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
                    "-no-jdk", "-no-stdlib", "-no-reflect", "-jvm-target", "1.8",
                    "-classpath", f"{android}:{stdlib}", "-d", classes,
                    *(ANDROID / (s + ".kt") for s in sources)], check=True)
    d8 = [sdk / "build-tools/35.0.0/d8", "--min-api", "29", "--lib", android]
    subprocess.run([*d8, "--output", work, classes, stdlib], check=True)
    with zipfile.ZipFile(apk) as client:
        if (work / "classes.dex").read_bytes() != client.read("classes.dex"):
            raise ValueError("The rebuilt DEX differs from the pinned APK")
    out = work / "driver"
    out.mkdir()
    subprocess.run(["javac", "--release", "8", "-proc:none", "-d", out, "-cp", f"{classes}:{android}",
                    HERE / "AndroidBridgeCheck.java"], check=True)
    subprocess.run([*d8, "--classpath", classes, "--output", out,
                    out / "lab/keystone/AndroidBridgeCheck.class"], check=True)
    return out / "classes.dex"


def linker_config():
    # Export only the three APEX namespaces in the probe's boot class path.
    modules = ("art", "i18n", "conscrypt")
    roots = ["/apex/com.android.runtime/lib64/bionic"]
    roots.extend("/apex/com.android." + name + "/lib64" for name in MODULE_LIBS)
    paths = ":".join([*roots, "/system/lib64"])
    shared = {name + ".so" for group in [SYSTEM_LIBS, *MODULE_LIBS.values()] for name in group}
    shared.update(("libc.so", "libm.so", "libdl.so", "libdl_android.so"))
    lines = ["dir.art = /apex/com.android.art/bin", "[art]",
             "additional.namespaces = " + ",".join("com_android_" + m for m in modules),
             "namespace.default.isolated = true", "namespace.default.visible = true",
             "namespace.default.search.paths = " + paths, "namespace.default.permitted.paths = " + paths]
    for module in modules:
        ns = "namespace.com_android_" + module
        lines.extend([ns + ".visible = true", ns + ".isolated = true",
                      ns + ".search.paths = /apex/com.android." + module + "/lib64",
                      ns + ".links = default", ns + ".link.default.shared_libs = " + ":".join(sorted(shared))])
    return "\n".join(lines) + "\n"


def prepare(work, image, apk):
    # bionic() has verified the SHA-256 of this exact system.img and included
    # the runtime APEX linker and Bionic libraries in the same ramdisk.
    files = {"client.apk": apk, "system/lib64/libkeystone_android.so": work / "libkeystone_android.so",
             "driver.dex": compile_driver(work, apk)}
    system = str(image) + "?offset=3145728"

    def dump(source, path):
        dest = work / ("part-" + path.replace("/", "_"))
        if dest.exists():
            raise ValueError("Duplicate module entry")
        subprocess.run(["debugfs", "-R", f"dump /{path} {dest.name}", source], cwd=work, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if dest.is_symlink() or not dest.is_file() or not dest.stat().st_size:
            raise ValueError(f"Missing guest file {path}")
        return dest

    def unpack(module, name, filename):
        target = work / filename
        with zipfile.ZipFile(module) as archive, archive.open(name) as data, target.open("xb") as result:
            shutil.copyfileobj(data, result)
        return target

    for module in sorted(MODULE_LIBS.keys() | RESOURCES.keys()):
        base = "com.android." + module
        suffix = ".capex" if module in {"art", "conscrypt"} else ".apex"
        archive = dump(system, "system/apex/" + base + suffix)
        if suffix == ".capex":
            archive = unpack(archive, "original_apex", module + ".apex")
        payload = unpack(archive, "apex_payload.img", module + ".img")
        paths = ["lib64/" + name + ".so" for name in MODULE_LIBS.get(module, ())]
        for path in [*paths, *RESOURCES.get(module, ())]:
            files["apex/" + base + "/" + path] = dump(payload, path)
    for name in SYSTEM_LIBS:
        path = "system/lib64/" + name + ".so"
        files[path] = dump(system, path)
    public = "system/etc/public.libraries.txt"
    present = dump(system, public).read_text().splitlines()
    subset = [lib for lib in present if lib in PUBLIC]
    if set(subset) != PUBLIC:
        raise ValueError("Unexpected public library list")
    files[public] = work / "public.txt"
    files[public].write_text("\n".join(subset) + "\n")
    files["linkerconfig/ld.config.txt"] = work / "ld.config.txt"
    files["linkerconfig/ld.config.txt"].write_text(linker_config())
    return files
