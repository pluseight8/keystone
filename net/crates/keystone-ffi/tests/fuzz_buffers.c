#include "keystone_net.h"
#include <assert.h>
#include <stdint.h>
#include <pthread.h>
#include <stdlib.h>

/* All extents refer to harness-owned allocations. This local participant has
 * no contacts or routes. The harness never dials addresses from fuzz input. */
static KeystoneHandleV2 node;
static void *close_on_thread(void *arg) {
    (void)arg;
    assert(ks_v2_node_stop(node) == 0);
    return NULL;
}
static void close_node(void) {
    int32_t result = ks_v2_node_stop(node);
    if (result == 0) return;
    /* glibc can destroy the main thread TLS before invoking atexit. */
    assert(result == -6);
    pthread_t thread;
    assert(pthread_create(&thread, NULL, close_on_thread, NULL) == 0);
    assert(pthread_join(thread, NULL) == 0);
}

int LLVMFuzzerInitialize(int *argc, char ***argv) {
    (void)argc;
    (void)argv;
    static const uint8_t name[] = "ffi-buffer-test";
    node = ks_v2_node_start(name, sizeof(name) - 1);
    assert(node != 0 && atexit(close_node) == 0);
    return 0;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    int32_t result = ks_v2_set_underlay_json(node, data, size);
    assert(result == 0 || result == -1);

    /* A participant without a packet assignment rejects packet I/O. */
    assert(ks_v2_ip_send(node, data, size) == -1);
    uint8_t out[65] = {0};
    size_t capacity = size ? data[0] % sizeof(out) : 0;
    int32_t written = ks_v2_ip_id(data, size, out, capacity);
    assert(written == (size == 32 ? (capacity >= 64 ? 64 : -5) : -1));
    assert(out[capacity] == 0);

    if (size > 128 || (size && data[0] == 0)) {
        assert(ks_v2_node_start(data, size) == 0);
    }
    return 0;
}
