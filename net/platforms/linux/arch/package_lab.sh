#!/usr/bin/env bash
# Test pacman transactions in a private root, with the host runtime read-only.
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: package_lab.sh LOCAL_PACKAGE [NEWER_LOCAL_PACKAGE]" >&2
    exit 2
fi
package=$(realpath -- "$1")
upgrade=""
if [[ $# == 2 ]]; then upgrade=$(realpath -- "$2"); fi
lab=$(mktemp -d)
trap 'rm -rf -- "$lab"' EXIT
unshare --user --map-root-user --mount --net --propagation private \
    bash -eu -o pipefail -s -- "$lab" "$package" "$upgrade" <<'GUEST'
lab=$1
package=$2
upgrade=$3
root="$lab/root"
runtime="$lab/runtime"
mkdir -p "$root/var/lib/pacman" "$root/home/person/.config/keystone" "$lab/cache" \
    "$lab/keyring" "$lab/hooks" "$runtime/usr" "$runtime/dev" "$runtime/etc/fonts" "$runtime/tmp/cache"
printf '%s\n' 'existing private fixture state' > "$root/home/person/.config/keystone/sentinel"
printf '%s\n' '[options]' 'Architecture = auto' 'LocalFileSigLevel = Never' > "$lab/pacman.conf"
pm=(pacman --root "$root" --dbpath "$root/var/lib/pacman" --config "$lab/pacman.conf"
    --cachedir "$lab/cache" --gpgdir "$lab/keyring" --logfile "$lab/pacman.log"
    --hookdir "$lab/hooks" --noconfirm)

# Dependencies are checked at packaging time against the real installed Arch
# runtime. This temporary package database deliberately starts empty.
check_payload_modes() {
    python3 - "$root/usr" <<'PY'
from pathlib import Path
from stat import S_IMODE
import sys

root = Path(sys.argv[1])
commands = {root / "bin" / name for name in ("keystone-node", "keystone-scope", "keystone-scope-profile")}
for path in [root, *root.rglob("*")]:
    expected = 0o755 if path.is_dir() or path in commands else 0o644
    actual = S_IMODE(path.stat().st_mode)
    if actual != expected:
        raise SystemExit(f"unexpected mode for {path.relative_to(root)}: {actual:o}, expected {expected:o}")
PY
}
"${pm[@]}" -Udd "$package" >/dev/null
check_payload_modes
"${pm[@]}" -Qkk keystone-scope
if [[ -n "$upgrade" ]]; then
    previous=$("${pm[@]}" -Q keystone-scope)
    "${pm[@]}" -Udd "$upgrade" >/dev/null
    current=$("${pm[@]}" -Q keystone-scope)
    test "$(vercmp "${current#* }" "${previous#* }")" -gt 0
    check_payload_modes
    "${pm[@]}" -Qkk keystone-scope
fi

# The installed /usr overlays the host /usr only within this test chroot.
# No writable host path or host network is mounted into it.
mount -t overlay overlay -o "ro,lowerdir=$root/usr:/usr" "$runtime/usr"
for name in bin sbin; do ln -s usr/bin "$runtime/$name"; done
for name in lib lib64; do ln -s usr/lib "$runtime/$name"; done
mount --bind /etc/fonts "$runtime/etc/fonts"
mount -o remount,bind,ro "$runtime/etc/fonts"
export XDG_CACHE_HOME=/tmp/cache
touch "$runtime/dev/null"
mount --bind /dev/null "$runtime/dev/null"
chroot "$runtime" /usr/bin/keystone-node test-vectors > "$lab/vectors.json"
python3 -m json.tool "$lab/vectors.json" >/dev/null
chroot "$runtime" /usr/bin/keystone-scope --help >/dev/null
chroot "$runtime" /usr/bin/keystone-scope-profile --help >/dev/null
desktop-file-validate "$root/usr/share/applications/org.keystone.Network.Scope.desktop"
python3 - "$root" <<'PY'
import hashlib
import json
import sys
from pathlib import Path
root = Path(sys.argv[1])
build = json.loads((root / "usr/share/keystone-scope/BUILD.json").read_text())
assert hashlib.sha256((root / "usr/bin/keystone-node").read_bytes()).hexdigest() == build["worker_sha256"]
for name, expected in build["scripts_sha256"].items():
    assert hashlib.sha256((root / "usr/lib/keystone-scope" / name).read_bytes()).hexdigest() == expected
assert not list((root / "usr").rglob("*.service"))
assert not list((root / "usr").rglob("*.hook"))
PY
umount "$runtime/dev/null" "$runtime/etc/fonts" "$runtime/usr"
"${pm[@]}" -R keystone-scope >/dev/null
test -z "$("${pm[@]}" -Qq)"
test ! -e "$root/usr/bin/keystone-node"
test ! -e "$root/usr/bin/keystone-scope"
test ! -e "$root/usr/share/applications/org.keystone.Network.Scope.desktop"
test "$(cat "$root/home/person/.config/keystone/sentinel")" = 'existing private fixture state'
echo "PASS: package integrity, installed worker and launchers, desktop entry, removal and private state"
GUEST
