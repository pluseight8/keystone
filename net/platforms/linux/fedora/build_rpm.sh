#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Run in a disposable Fedora builder with a locally generated rpm-source payload.
set -euo pipefail
source_tar=$(realpath -- "$1")
out=$(realpath -- "$2")
[[ $(basename -- "$source_tar") =~ ^keystone-scope-(0\.1\.0\.r[0-9]+\.g[0-9a-f]{12})-([1-9][0-9]*)\.rpm-source\.tar$ ]] || exit 2
version=${BASH_REMATCH[1]}
release=${BASH_REMATCH[2]}
top=$(mktemp -d)
trap 'rm -rf -- "$top"' EXIT
mkdir "$top/SOURCES"
cp "$source_tar" "$top/SOURCES/payload.tar"
rpmbuild -bb --define "_topdir $top" --define "knp_version $version" \
    --define "knp_release $release" "$(dirname "$0")/keystone-scope.spec"
mkdir -p "$out"
rpm_file=("$top"/RPMS/x86_64/*.rpm)
test "${#rpm_file[@]}" = 1
cp --update=none-fail -- "$rpm_file" "$out/"
