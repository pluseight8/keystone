#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Install Linux x86-64 Android tools in a new private directory.
set -euo pipefail
umask 077
unset UNZIP UNZIPOPT ZIPINFO ZIPINFOOPT TAR_OPTIONS GZIP JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS CLASSPATH

usage() {
    cat <<'USAGE'
Usage: setup-linux.sh [--build] --list
       setup-linux.sh [--build] --download NEW_DIRECTORY
       setup-linux.sh [--build] --offline ARCHIVE_DIRECTORY NEW_DIRECTORY

Installs Temurin JDK 17, Android build-tools 35.0.0 and platform-tools.
--build adds Android platform 35, NDK r28c and Gradle 8.13. Install Rust separately.
--list prints the SHA-256 and HTTPS URL for each original archive.
Use the SDK under the Android SDK license at https://developer.android.com/studio/terms.
No root privileges, shell profile changes, device access or license acceptance.
USAGE
}

fail() { printf '%s\n' "$*" >&2; exit 1; }

build=false
if [[ ${1:-} == --build ]]; then
    build=true
    shift
fi
case ${1:-} in
    --help) usage; exit 0 ;;
    --list) [[ $# == 1 ]] || { usage >&2; exit 2; } ;;
    --download) [[ $# == 2 ]] || { usage >&2; exit 2; } ;;
    --offline) [[ $# == 3 && -d $2 ]] || { usage >&2; exit 2; } ;;
    *) usage >&2; exit 2 ;;
esac
mode=$1
catalog() {
    local repo=https://dl.google.com/android/repository
    printf '%s  %s\n' \
        0b0ac5eab6db6abaec68c9913bcddb31321e5da411c45073d520d9c125e6f7b4 \
        'https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz' \
        bd3a4966912eb8b30ed0d00b0cda6b6543b949d5ffe00bea54c04c81e1561d88 "$repo/build-tools_r35_linux.zip" \
        214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1 "$repo/platform-tools_r37.0.3-linux.zip"
    if $build; then
        printf '%s  %s\n' \
            0988cacad01b38a18a47bac14a0695f246bc76c1b06c0eeb8eb0dc825ab0c8e0 "$repo/platform-35_r02.zip" \
            20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78 https://downloads.gradle.org/distributions/gradle-8.13-bin.zip \
            dfb20d396df28ca02a8c708314b814a4d961dc9074f9a161932746f815aa552f "$repo/android-ndk-r28c-linux.zip"
    fi
}

if [[ $mode == --list ]]; then
    catalog
    exit 0
fi
[[ $EUID != 0 ]] || fail "Run as your desktop user."
[[ $(uname -sm) == "Linux x86_64" ]] || fail "These binaries require Linux x86-64."
required=(tar gzip unzip sha256sum mktemp realpath)
if [[ $mode == --download ]]; then required+=(curl); fi
for tool in "${required[@]}"; do
    command -v "$tool" >/dev/null || fail "Missing program: $tool"
done

target=${!#}
while [[ $target == */ && $target != / ]]; do target=${target%/}; done
[[ -n $target && ! -e $target && ! -L $target && $target != *:* && $target != *[[:cntrl:]]* ]] ||
    fail "Choose a new directory without colons or control characters."
mkdir -p -- "$(dirname -- "$target")"
dest=$(realpath -m -- "$target")
[[ ! -e $dest && ! -L $dest && $dest != *:* && $dest != *[[:cntrl:]]* ]] || fail "Invalid destination."
work=$(mktemp -d -- "$(dirname -- "$dest")/.keystone-tools-XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
root="$work/root"
sdk="$root/sdk"
mkdir -p "$sdk/build-tools" "$sdk/platforms" "$sdk/ndk"
catalog >"$work/catalog"
while read -r digest url; do
    file=${url##*/}
    printf 'Preparing %s\n' "$file"
    if [[ $mode == --offline ]]; then
        [[ -f $2/$file ]] || fail "Missing archive: $file"
        cp -- "$2/$file" "$work/data"
    else
        curl --disable --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
            --connect-timeout 30 --max-time 1200 --retry 2 --max-filesize 2147483648 -o "$work/data" "$url"
    fi
    [[ $(sha256sum <"$work/data") == "$digest  -" ]] || fail "SHA-256 mismatch: $file"
    printf '%s  %s\n' "$digest" "$file" >>"$root/SHA256SUMS"
    case $file in
        *.tar.gz)
            mkdir "$root/jdk"
            tar --no-same-owner --no-same-permissions --strip-components=1 -xzf "$work/data" -C "$root/jdk"
            ;;
        *)
            unzip -q "$work/data" -d "$work/unpacked"
            case $file in
                build-tools_*) mv "$work/unpacked/android-15" "$sdk/build-tools/35.0.0" ;;
                platform-tools_*) mv "$work/unpacked/platform-tools" "$sdk/" ;;
                platform-*) mv "$work/unpacked/android-35" "$sdk/platforms/" ;;
                gradle-*) mv "$work/unpacked/gradle-8.13" "$root/" ;;
                android-ndk-*) mv "$work/unpacked/android-ndk-r28c" "$sdk/ndk/28.2.13676358" ;;
                *) fail "Unexpected archive." ;;
            esac
            rmdir "$work/unpacked"
            ;;
    esac
    rm "$work/data"
done <"$work/catalog"

export JAVA_HOME="$root/jdk"
export PATH="$JAVA_HOME/bin:$PATH"
"$JAVA_HOME/bin/javac" -version
"$sdk/platform-tools/adb" version >/dev/null
"$sdk/build-tools/35.0.0/apksigner" version >/dev/null
"$sdk/build-tools/35.0.0/aapt2" version >/dev/null
[[ -x $sdk/build-tools/35.0.0/zipalign ]]
if $build; then
    [[ -s $sdk/platforms/android-35/android.jar && -s $root/gradle-8.13/lib/kotlin-stdlib-2.0.21.jar ]]
    "$sdk/ndk/28.2.13676358/toolchains/llvm/prebuilt/linux-x86_64/bin/clang" --version >/dev/null
fi

{
    printf 'export JAVA_HOME=%q\nexport ANDROID_HOME=%q\n' "$dest/jdk" "$dest/sdk"
    printf 'export ANDROID_SDK_ROOT=%q\n' "$dest/sdk"
    if $build; then
        printf 'export ANDROID_NDK_HOME=%q\n' "$dest/sdk/ndk/28.2.13676358"
        printf 'export KOTLIN_LIB=%q\n' "$dest/gradle-8.13/lib"
    fi
    cat <<'ACTIVATE'
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/build-tools/35.0.0:$PATH"
ACTIVATE
} >"$root/activate"
mv -nT -- "$root" "$dest"
[[ ! -e $root ]] || fail "Destination appeared during preparation. Nothing overwritten."
printf 'Enable these tools in Bash with\n  source %q\n' "$dest/activate"
