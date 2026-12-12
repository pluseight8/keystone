#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Only run in the disposable test image. The test signing key dies with it.
set -euo pipefail
test -f /run/.containerenv || test -f /.dockerenv
test "$#" = 2 && test ! -e /usr/bin/keystone-scope
export GNUPGHOME=$(mktemp -d)
work=$(mktemp -d)
trap 'rm -rf -- "$GNUPGHOME" "$work"' EXIT
gpg --batch --passphrase '' --quick-generate-key 'Keystone disposable RPM test' rsa3072 sign 1d
key=$(gpg --batch --with-colons --list-keys | awk -F: '$1=="fpr"{print $10; exit}')
gpg --batch --export --armor "$key" > "$work/pub.asc"
rpmkeys --import "$work/pub.asc"
mkdir -p "$HOME/.config/keystone"
profile=$(mktemp "$HOME/.config/keystone/fixture.XXXXXXXX")
echo fixture > "$profile"
for source in "$@"; do
    cp "$source" "$work/test.rpm"
    rpmsign --define "_openpgp_sign_id $key" --addsign "$work/test.rpm"
    rpmkeys --checksig "$work/test.rpm"
    rpm -U "$work/test.rpm"
    rpm -V keystone-scope
    keystone-scope --help >/dev/null
    keystone-scope-profile --help >/dev/null
    keystone-node test-vectors | python3 -m json.tool >/dev/null
    python3 - <<'PY'
from pathlib import Path
import hashlib, json
build = json.loads(Path("/usr/share/keystone-scope/BUILD.json").read_text())
assert hashlib.sha256(Path("/usr/bin/keystone-node").read_bytes()).hexdigest() == build["worker_sha256"]
for name, digest in build["scripts_sha256"].items():
    assert hashlib.sha256((Path("/usr/lib/keystone-scope") / name).read_bytes()).hexdigest() == digest
PY
    if rpm -ql keystone-scope | grep -E '\.service$|^/etc/|^/var/'; then exit 1; fi
done
rpm -e keystone-scope
test ! -e /usr/bin/keystone-node
test ! -e /usr/bin/keystone-scope
test ! -e /usr/share/applications/org.keystone.Network.Scope.desktop
test "$(cat "$profile")" = fixture
echo "PASS Fedora RPM lifecycle"
