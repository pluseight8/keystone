// SPDX-License-Identifier: Apache-2.0 OR MIT
// Resolve the packaged JNI entry points without passing a counterfeit JNIEnv.
#include <dlfcn.h>
#include <stdio.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc != 2 || getuid() != 10001) return 10;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        fprintf(stderr, "%s\n", dlerror());
        return 11;
    }
    const char *methods[] = {
        "identity", "invitation", "start", "stop", "status", "details", "underlay",
        "joinLocal", "joinVpnPeer", "leaveLocal", "localNeighbors",
    };
    const unsigned count = sizeof(methods) / sizeof(methods[0]);
    for (unsigned i = 0; i < count; ++i) {
        char symbol[128];
        snprintf(symbol, sizeof(symbol), "Java_org_keystone_net_Bridge_%s", methods[i]);
        if (!dlsym(library, symbol)) {
            fprintf(stderr, "Missing %s\n", symbol);
            return 12;
        }
    }
    if (dlclose(library)) return 13;
    printf("KNP_BIONIC_PAGE=%ld RESOLVED=%u\n", sysconf(_SC_PAGESIZE), count);
    return 0;
}
