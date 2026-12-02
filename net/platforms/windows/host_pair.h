#ifndef KEYSTONE_HOST_PAIR_H
#define KEYSTONE_HOST_PAIR_H
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Broker-side permissions are independent of configuration in the worker. */
typedef struct {
    uint8_t local4[4], remote4[4];
    uint8_t local6[16], remote6[16];
    int has_v6;
} HostPair;

static inline unsigned network16(const uint8_t *p)
{
    return (unsigned)p[0] << 8 | p[1];
}

static inline int allowed_host_packet(const HostPair *pair, const uint8_t *ip,
                                      size_t length, int incoming)
{
    if (length < 20 || length > 1280) return 0;
    size_t header, width, offset;
    const uint8_t *local, *remote;
    uint8_t protocol;
    if (ip[0] == 0x45) {
        if ((ip[6] & ~0x40) || ip[7] || network16(ip + 2) != length) return 0;
        header = 20; width = 4; offset = 12; protocol = ip[9];
        local = pair->local4; remote = pair->remote4;
    } else if (ip[0] >> 4 == 6 && pair->has_v6) {
        if (length < 40 || network16(ip + 4) != length - 40) return 0;
        header = 40; width = 16; offset = 8; protocol = ip[6];
        local = pair->local6; remote = pair->remote6;
    } else return 0;
    if (memcmp(ip + offset, incoming ? remote : local, width) ||
        memcmp(ip + offset + width, incoming ? local : remote, width)) return 0;
    const uint8_t *transport = ip + header;
    size_t payload = length - header;
    if (protocol == 6) {
        return payload >= 20 && transport[12] >> 4 >= 5 && 4u * (transport[12] >> 4) <= payload;
    }
    return protocol == 17 && payload >= 8 && network16(transport + 4) == payload;
}
#endif
