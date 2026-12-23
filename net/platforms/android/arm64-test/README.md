# Native ARM64 check for a signed Android build

This test runs on an x86-64 Linux development machine without KVM or root.
It loads the ARM64 library from a verified APK with Android 15's dynamic
linker and Bionic. Two short QEMU guests boot real Android kernels with
4 KiB and 16 KiB pages. They have no disk, network interface or host share.
The probe and Rust tests run as UID 10001 with no supplementary groups and
no new privileges.

## Inputs

Use the same revision, pinned Rust toolchain, flags, SDK and NDK used to
[build the APK](../README.md#build). The runner uses the same path mapping
as the APK builder. For an older APK use its original checkout, build scripts
and dependency paths. Keep the exact library digest check in place.
Set `ANDROID_NDK_HOME` to r28c and
`ANDROID_HOME` to the SDK. Use Python 3.11 or later, e2fsprogs with
`debugfs` and `qemu-system-aarch64` with seccomp and TCG. The initial
run used QEMU 10.0.13. Obtain the following SDK components under their
respective licenses.

| SDK system image | Revision | Required files |
|---|---:|---|
| `system-images;android-35;default;arm64-v8a` | 2 | `system.img`, `kernel-ranchu` |
| `system-images;android-35;google_apis_ps16k;arm64-v8a` | 5 | `kernel-ranchu` only |

The SDK archive digests from the initial run are
`1e6ae4fca6449c07278a333311f0ef29c5101d1e3e18ba48fbe9bd2dc5006926`
for `android/arm64-v8a-35_r02.zip` and
`991c7c08258a0a32d7851ae8f9fb7dcd62f5b3907f1a91a2514cd94e75005cb3`
for `google_apis/arm64-v8a-ps16k-35_r05.zip`. The runner pins both
compressed kernels, the AOSP disk and the runtime APEX separately. The
fixed disk offset is specific to that AOSP image. A newer SDK revision
requires independent verification of its provenance and partition layout.

## Run

Set `APK`, `APK_SHA256` and `SIGNER_SHA256` from a trusted build record.
Choose a new output file. Omit `--preview` for the main package.

```sh
python3 -IB net/platforms/android/arm64-test/run.py "$APK" --preview \
  --sha256 "$APK_SHA256" --signer-sha256 "$SIGNER_SHA256" \
  --kernel-16k "$ANDROID_HOME/system-images/android-35/google_apis_ps16k/arm64-v8a/kernel-ranchu" \
  --output arm64-result.json
```

The installer checks a private copy offline. The runner rebuilds and strips
the release library, requiring the same SHA-256 as the APK member. This can
fail when build paths, compiler settings or toolchains change. Each kernel
must report the requested page size in both PID 1 and the dynamic probe.
The probe calls `dlopen(RTLD_NOW)` and resolves all 11 JNI entry points.
The guest then runs the checkout's separate ARM64 Rust test executable.
Both guests must exit cleanly before the aggregate receipt is written.
The receipt records the SHA-256 of each **decompressed** kernel.

## Running the packaged Kotlin bridge

Pass `--art` to the same command to also test calls from the APK's own
Kotlin code into the native library. Use the JDK, `KOTLIN_LIB`, Android
35 platform and build tools from the APK build. Allow about 6 GiB of guest
address space for ART reservations. The two machines run sequentially.
The runner rebuilds `classes.dex` and requires a byte-for-byte match before
compiling a Java caller against the Kotlin classes. Only the caller is
added to the test DEX. The packaged DEX and the extracted ARM64 library
are read-only inputs to `dalvikvm64` in the guest.

The runner extracts selected libraries and boot class path modules from
the pinned AOSP disk. The minimal guest uses private linker namespaces,
interpreter mode and CheckJNI. The caller checks the known NodeId vector,
invalid seed lengths, rejection of a malformed invitation, invalid start
and join requests, and the stopped state. Both page sizes must return
success after all eleven methods are called. The JSON includes a driver
digest, the system image digest and a separate result for each kernel.

The default Bionic run omits the runtime and the Java caller. Neither mode
starts the Android framework or a VPN, accesses the Keystore, or measures
performance or battery use. Keep full emulator and physical device tests
separate.
