#ifndef KEYSTONE_NET_H
#define KEYSTONE_NET_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct KeystoneHandle KeystoneHandle;

/** Start a compact participant node (ephemeral identity, one network worker). */
KeystoneHandle* ks_node_start(const char* name_utf8);

/* Direct host-route participant. seed is a device-local 32-byte Ed25519 seed.
 * The returned public ID is released with ks_string_free. */
char* ks_ip_id(const uint8_t* seed, size_t seed_len);

/* config is UTF-8 JSON with peer_id (64 hex), peer_tcp (numeric IPv4:port),
 * local_ip and remote_ip (inner IPv4 addresses). NULL on rejection, timeout
 * or unnegotiated RAW_IP_TUN. Call on a worker thread before installing routes. */
KeystoneHandle* ks_ip_connect(const uint8_t* seed, size_t seed_len,
                              const uint8_t* config, size_t config_len);

/* One sender and one reader may operate concurrently. Send returns 0 after a
 * successful send or a negative value on failure. Each packet is 1..1280 B.
 * Read blocks for a validated complete packet. Supply at least 1280 writable
 * bytes. A positive result is its size. A negative result indicates failure.
 * A send error does not authorize replay. */
int32_t ks_ip_send(KeystoneHandle* handle, const uint8_t* packet, size_t len);
int32_t ks_ip_read(KeystoneHandle* handle, uint8_t* output, size_t capacity);

/* Stops packet I/O and wakes the reader. Join all calls before ks_node_stop. */
void ks_ip_interrupt(KeystoneHandle* handle);

/** Push OS-observed UnderlayState JSON (metered, roaming, hotspot, battery, thermal). */
int32_t ks_set_underlay_json(KeystoneHandle* handle, const char* underlay_json);

/** Fetch NodeSnapshot JSON (caller must free with ks_string_free). */
char* ks_get_status_json(KeystoneHandle* handle);

/** Free string returned by ks_get_status_json. */
void ks_string_free(char* s);

/** Shut down and free the node handle after all concurrent calls have finished. */
void ks_node_stop(KeystoneHandle* handle);

#ifdef __cplusplus
}
#endif

#endif /* KEYSTONE_NET_H */
