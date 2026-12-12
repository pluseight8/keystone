#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Exercise the same private home across fresh, offline Fedora roots.
set -euo pipefail
test "$#" = 4
engine=$1
case "$engine" in podman|docker) ;; *) exit 2 ;; esac
context=$(mktemp -d)
volume=
image=localhost/keystone-home-test-$(cat /proc/sys/kernel/random/uuid)
cleanup() {
    rm -rf -- "$context"
    if [[ -n $volume ]]; then "$engine" volume rm "$volume"; fi
    "$engine" image rm "$image" >/dev/null
}
trap cleanup EXIT
install -m 0644 "$(dirname "$0")/portable.py" "$context/portable.py"
install -m 0644 "$3" "$context/one.tar"
install -m 0644 "$4" "$context/two.tar"
cat >"$context/Dockerfile" <<'EOF'
ARG BASE=keystone-dev:45
FROM ${BASE}
RUN rmdir /home && ln -s var/home /home && install -d -m 0700 -o 10001 -g 10001 /var/home/tester
WORKDIR /fixture
COPY portable.py one.tar two.tar ./
USER 10001:10001
EOF
"$engine" build --network=none --build-arg "BASE=$2" -t "$image" "$context"
volume=$("$engine" volume create "keystone-home-$(cat /proc/sys/kernel/random/uuid)")

run_phase() {
    "$engine" run -i --rm --network=none --read-only --security-opt=no-new-privileges \
        --cap-drop=ALL --tmpfs /tmp:rw,noexec,nosuid,nodev --volume "$volume:/var/home" \
        --env "HOME=$1/tester" "$image" bash -seu -- "$2" <<'EOF'
umask 077
test "$(id -u)" = 10001
test "$HOME" -ef /var/home/tester
python3 -c 'import os
assert all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/", "/usr", "/fixture"))
assert not os.statvfs(os.environ["HOME"]).f_flag & os.ST_RDONLY'
data=$HOME/.local/share
current=$data/keystone-scope/current
desktop=$data/applications/org.keystone.Network.Scope.desktop
profile=$HOME/.config/keystone/sample
install_test_release() {
    python3 -B portable.py install "$1" --sha256 "$(sha256sum "$1" | cut -d" " -f1)"
}
case "$1" in
    install)
        mkdir -p "$(dirname "$profile")"
        echo unchanged > "$profile"
        install_test_release one.tar
        readlink "$current" > "$HOME/initial"
        ;;
    update)
        python3 -B portable.py check
        test "$(readlink "$current")" = "$(cat "$HOME/initial")"
        install_test_release two.tar
        test "$(readlink "$current")" != "$(cat "$HOME/initial")"
        ;;
    restore)
        python3 -B portable.py check
        rm -- "$desktop"
        python3 -B portable.py check
        test -f "$desktop"
        install_test_release one.tar
        test "$(readlink "$current")" = "$(cat "$HOME/initial")"
        ;;
    remove)
        python3 -B portable.py remove
        test ! -e "$data/keystone-scope"
        test ! -L "$desktop"
        ;;
    *) exit 2 ;;
esac
if [[ "$1" != remove ]]; then
    desktop-file-validate "$desktop"
    test "$desktop" -ef "$current/org.keystone.Network.Scope.desktop"
fi
test "$(cat "$profile")" = unchanged
echo "PASS fresh read-only root, $1 under $HOME"
EOF
}
run_phase /home install
run_phase /var/home update
run_phase /home restore
run_phase /var/home remove
