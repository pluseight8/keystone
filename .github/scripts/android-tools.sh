#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# The runner's latest sdkmanager can be a bootstrapper for a second CLI.
# Use the same verified standalone SDK manager for each CI phase.
set -Eeuo pipefail
stage="environment"
fail_stage() {
    local code="$1"
    echo "::error title=Android tools::Failed during $stage (exit $code)"
    exit "$code"
}
trap 'fail_stage "$?"' ERR
: "${ANDROID_HOME:?}" "${RUNNER_TEMP:?}" "${JAVA_HOME_17_X64:?}"
export JAVA_HOME="$JAVA_HOME_17_X64"
export PATH="$JAVA_HOME/bin:$PATH"
tools="$RUNNER_TEMP/knp-cli"
sdkmanager="$tools/cmdline-tools/bin/sdkmanager"

download_tool() {
    local archive="$1" digest="$2" url
    shift 2
    for url in "$@"; do
        if curl --proto '=https' --proto-redir '=https' --tlsv1.2 --fail --silent --show-error \
            --location --retry 3 --max-time 180 --output "$archive" "$url"; then
            # Never switch sources after receiving a mismatched artifact.
            printf '%s  %s\n' "$digest" "$archive" | sha256sum --check
            return
        fi
    done
    return 1
}

install_packages() {
    local attempt
    test "$("$sdkmanager" --sdk_root="$ANDROID_HOME" --version)" = 20.0
    if (( $# == 0 )); then return; fi
    for attempt in 1 2 3; do
        if "$sdkmanager" --sdk_root="$ANDROID_HOME" "$@"; then
            return
        fi
        echo "::warning title=Android tools::$stage failed on attempt $attempt"
    done
    return 1
}

platform_ok() {
    local dir="$ANDROID_HOME/platforms/android-35"
    test -s "$dir/android.jar" &&
        grep -Eq '^AndroidVersion\.ApiLevel[[:space:]]*=[[:space:]]*35[[:space:]]*$' "$dir/source.properties"
}

build_tools_ok() {
    local dir="$ANDROID_HOME/build-tools/35.0.0" tool
    grep -Eq '^Pkg\.Revision[[:space:]]*=[[:space:]]*35\.0\.0[[:space:]]*$' "$dir/source.properties" || return 1
    for tool in aapt2 apksigner d8 zipalign; do
        test -x "$dir/$tool" || return 1
    done
}

ndk_ok() {
    local dir="$ANDROID_HOME/ndk/28.2.13676358" target
    grep -Eq '^Pkg\.Revision[[:space:]]*=[[:space:]]*28\.2\.13676358[[:space:]]*$' "$dir/source.properties" || return 1
    for target in aarch64 x86_64; do
        test -x "$dir/toolchains/llvm/prebuilt/linux-x86_64/bin/$target-linux-android29-clang" || return 1
    done
}

case "${1:-}" in
    build)
        stage="SDK manager 20.0 download and verification"
        mkdir -m700 "$tools"
        download_tool "$tools/cli.zip" 04453066b540409d975c676d781da1477479dde3761310f1a7eb92a1dfb15af7 \
            https://dl.google.com/android/repository/commandlinetools-linux-14742923_latest.zip
        unzip -q "$tools/cli.zip" -d "$tools"
        stage="Android API 35, Build Tools and NDK installation"
        # Do not depend on retrieving a live SDK catalog for preinstalled packages.
        packages=()
        platform_ok || packages+=('platforms;android-35')
        build_tools_ok || packages+=('build-tools;35.0.0')
        ndk_ok || packages+=('ndk;28.2.13676358')
        install_packages "${packages[@]}"
        stage="Android API 35 verification"
        platform_ok
        stage="Build Tools 35.0.0 verification"
        build_tools_ok
        stage="NDK r28c verification"
        ndk_ok
        stage="Rust toolchain installation"
        rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update
        stage="Android Rust targets"
        rustup target add --toolchain "$RUSTUP_TOOLCHAIN" aarch64-linux-android x86_64-linux-android
        stage="Gradle 8.13 download and verification"
        download_tool "$tools/gradle.zip" 20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78 \
            https://services.gradle.org/distributions/gradle-8.13-bin.zip \
            https://downloads.gradle.org/distributions/gradle-8.13-bin.zip
        stage="Kotlin library extraction"
        unzip -q "$tools/gradle.zip" -d "$RUNNER_TEMP"
        test -s "$RUNNER_TEMP/gradle-8.13/lib/kotlin-stdlib-2.0.21.jar"
        ;;
    35|36|37)
        stage="AOSP API $1 emulator installation"
        target="android-$1"
        if [[ "$1" == 37 ]]; then target=android-37.0; fi
        packages=("system-images;$target;default;x86_64")
        if [[ "$1" == 35 ]]; then packages+=('emulator' 'platform-tools'); fi
        install_packages "${packages[@]}"
        stage="AOSP API $1 emulator verification"
        test -x "$ANDROID_HOME/platform-tools/adb"
        test -x "$ANDROID_HOME/emulator/emulator"
        image="$ANDROID_HOME/system-images/$target/default/x86_64"
        test -s "$image/system.img"
        grep -Fxq "ro.build.version.sdk=$1" "$image/build.prop"
        ;;
    *) echo "Expected build, 35, 36 or 37" >&2; exit 2 ;;
esac
