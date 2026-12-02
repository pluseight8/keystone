#include "../host_pair.h"
#include <assert.h>

int main(void)
{
    HostPair pair = {.local4 = {10, 0, 0, 1}, .remote4 = {10, 0, 0, 2}};
    uint8_t v4[40] = {0x45, 0, 0, 40};
    v4[9] = 6;
    v4[32] = 0x50;
    memcpy(v4 + 12, pair.local4, 4);
    memcpy(v4 + 16, pair.remote4, 4);
    assert(allowed_host_packet(&pair, v4, sizeof(v4), 0));
    assert(!allowed_host_packet(&pair, v4, sizeof(v4), 1));
    v4[6] = 0x20;
    assert(!allowed_host_packet(&pair, v4, sizeof(v4), 0));
    v4[6] = 0;
    v4[32] = 0x40;
    assert(!allowed_host_packet(&pair, v4, sizeof(v4), 0));

    pair.local6[0] = pair.remote6[0] = 0xfd;
    pair.local6[15] = 1;
    pair.remote6[15] = 2;
    uint8_t v6[60] = {0x60};
    v6[5] = 8; v6[6] = 17; v6[45] = 8;
    memcpy(v6 + 8, pair.remote6, 16);
    memcpy(v6 + 24, pair.local6, 16);
    assert(!allowed_host_packet(&pair, v6, 48, 1));
    pair.has_v6 = 1;
    assert(allowed_host_packet(&pair, v6, 48, 1));
    assert(!allowed_host_packet(&pair, v6, 48, 0));
    v6[23] ^= 4;
    assert(!allowed_host_packet(&pair, v6, 48, 1));
    v6[23] ^= 4;
    for (size_t len = 0; len < 48; ++len) assert(!allowed_host_packet(&pair, v6, len, 1));
    v6[45] = 7;
    assert(!allowed_host_packet(&pair, v6, 48, 1));
    v6[5] = 20; v6[6] = 6; v6[52] = 0x50;
    assert(allowed_host_packet(&pair, v6, sizeof(v6), 1));
    v6[52] = 0x60;
    assert(!allowed_host_packet(&pair, v6, sizeof(v6), 1));
    v6[6] = 44;
    assert(!allowed_host_packet(&pair, v6, sizeof(v6), 1));
    return 0;
}
