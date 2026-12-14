#ifndef KEYSTONE_NET_H
#define KEYSTONE_NET_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ABI v2 for new clients. Handles are process-local identifiers. Zero is
 * invalid. Use a live native thread outside an entered Tokio runtime. Close
 * before thread/process destruction. An incompatible thread context returns
 * -6 from handle operations or 0 from constructors, leaving the node live.
 * Up to 16 v2 constructors, live nodes and closing nodes share one limit.
 * Provide initialized, readable, immutable input bytes for the call. Output
 * must be separate, exclusively writable for the supplied capacity. Length
 * validation cannot validate the accessibility of caller memory.
 * No calls retain these buffers or schedule foreign callbacks. No returned
 * buffers require freeing. Counted text never includes a trailing NUL. */
typedef uint64_t KeystoneHandleV2;

/* A nonempty UTF-8 name (<=128 bytes), without control characters. */
KeystoneHandleV2 ks_v2_node_start(const uint8_t* name, size_t len);
/* Start a LAN-only host after user consent. The caller supplies its 32-byte
 * device seed and a private IPv4 address with prefix (UTF-8, <=18 bytes).
 * Announcements disclose the public device ID. Stop on network change or
 * foreground exit. This handle accepts only nearby_neighbors and node_stop. */
KeystoneHandleV2 ks_v2_nearby_start(const uint8_t* seed, size_t seed_len,
                                   const uint8_t* address, size_t address_len);
/* 0..6 direct authenticated neighbors, including 0 for a running solo host.
 * -1 wrong mode, -3 closed, -4 discovery stopped, -6 wrong thread context. */
int32_t ks_v2_nearby_neighbors(KeystoneHandleV2 node);
/* UnderlayState JSON (1..4096 bytes). */
int32_t ks_v2_set_underlay_json(KeystoneHandleV2 node, const uint8_t* json, size_t len);
/* Returns byte count or -5 for insufficient space, without a partial write.
 * A caller may grow its own bounded buffer and take another snapshot. */
int32_t ks_v2_get_status_json(KeystoneHandleV2 node, uint8_t* output, size_t capacity);
/* 32-byte device seed, 64 output ASCII hex digits. */
int32_t ks_v2_ip_id(const uint8_t* seed, size_t len, uint8_t* output, size_t capacity);
/* Same pinned IP configuration as ks_ip_connect, with 1..1024 bytes of JSON. */
KeystoneHandleV2 ks_v2_ip_connect(const uint8_t* seed, size_t seed_len,
                                  const uint8_t* config, size_t config_len);
/* One sender and one reader may operate concurrently. Send admits 1..1280
 * bytes, read needs >=1280 writable bytes. Send 0 or read >0 means success.
 * -1 invalid input/mode, -2 another same-direction call, -3 stopped/closed,
 * -4 delivery failed. A send error does not authorize replay. */
int32_t ks_v2_ip_send(KeystoneHandleV2 node, const uint8_t* packet, size_t len);
int32_t ks_v2_ip_read(KeystoneHandleV2 node, uint8_t* output, size_t capacity);
int32_t ks_v2_ip_interrupt(KeystoneHandleV2 node);
/* Exactly one close returns 0 after draining admitted operations. Concurrent
 * or repeated close returns -3. Late calls cannot reach a replacement node.
 * The embedding must independently retire and join its own callbacks. */
int32_t ks_v2_node_stop(KeystoneHandleV2 node);

/* Pointer ABI v1 for existing embeddings. The caller must guarantee an
 * accessible NUL terminator for either C-string input, and keep the handle
 * live until all of its worker threads and callbacks have quiesced. */
typedef struct KeystoneHandle KeystoneHandle;

/** Start a compact participant node (ephemeral identity, one network worker). */
KeystoneHandle* ks_node_start(const char* name_utf8);

/* Direct host-route participant. seed is a device-local 32-byte Ed25519 seed.
 * The returned public ID is released with ks_string_free. */
char* ks_ip_id(const uint8_t* seed, size_t seed_len);

/* config is UTF-8 JSON with peer_id (64 hex), peer_tcp (numeric IPv4:port or
 * [IPv6]:port), local_ip and remote_ip (inner IPv4 hosts). The transport
 * address must be outside the assigned pairs. Supply both local_ipv6 and
 * remote_ipv6 to enable an additional assigned IPv6 pair. NULL on rejection, timeout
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
