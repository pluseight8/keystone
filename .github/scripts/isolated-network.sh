#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Source inside an ephemeral GitHub-hosted Ubuntu job. Keep the kernel's
# user namespace restrictions in place for everything else on the runner.
if [[ ${RUNNER_ENVIRONMENT:-} != github-hosted || ${GITHUB_ACTIONS:-} != true ]]; then
    echo "Expected a disposable GitHub-hosted runner" >&2
    return 1
fi

verify_namespaces() {
    unshare -Urn true &&
    unshare -Urn -- unshare -Urn true &&
    unshare -Urnpf --kill-child --mount-proc -- /usr/bin/python3 -I -c 'import os; os.unshare(os.CLONE_NEWNET)'
}

install_namespace_profile() {
    if ! command -v apparmor_parser >/dev/null; then
        sudo apt-get update
        sudo apt-get install --no-install-recommends -y apparmor
    fi
    local profile="$RUNNER_TEMP/knp-unshare.apparmor"
    cat > "$profile" <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
/opt/knp-ci/unshare flags=(unconfined) {
  userns,
}
PROFILE
    sudo mkdir -m 0750 /opt/knp-ci
    sudo chgrp "$(id -gn)" /opt/knp-ci
    sudo install -m 0750 -g "$(id -gn)" /usr/bin/unshare /opt/knp-ci/unshare
    sudo apparmor_parser -a "$profile"
    trap 'sudo apparmor_parser -R "$RUNNER_TEMP/knp-unshare.apparmor" && sudo unlink /opt/knp-ci/unshare && sudo rmdir /opt/knp-ci' EXIT
    export PATH="/opt/knp-ci:$PATH"
    if [[ $(command -v unshare) != /opt/knp-ci/unshare ]]; then
        echo "Runner did not select the job's copy of unshare" >&2
        return 1
    fi
    knp_profile_loaded=1
}

# An initial successful unshare did not imply later UID mappings would
# work on every runner. Check the actual policy and repeat the full probe.
knp_profile_loaded=0
restriction=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
if [[ -r $restriction && $(<"$restriction") != 0 ]]; then
    install_namespace_profile
fi
for attempt in 1 2 3; do
    echo "Checking namespace support with $(command -v unshare) on $(uname -r)"
    if verify_namespaces && verify_namespaces; then break; fi
    if [[ $attempt == 3 ]]; then return 1; fi
    if [[ $knp_profile_loaded == 0 ]]; then
        install_namespace_profile
    fi
    sleep 2
done
