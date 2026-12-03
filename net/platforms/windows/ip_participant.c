// This processes the KNP session under the interactive user account. Administrative
// device and route permissions belong to the separate operator-run adapter broker.
#include "bridge.h"
#include <wincrypt.h>
#include "keystone_net.h"

typedef struct {
    Bridge bridge;
    KeystoneHandleV2 node;
} Participant;

static int unelevated(void)
{
    TOKEN_ELEVATION elevation;
    DWORD size;
    HANDLE token;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return 0;
    BOOL ok = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &size);
    CloseHandle(token);
    return ok && !elevation.TokenIsElevated;
}

static DWORD read_file(const char *path, BYTE *buf, DWORD capacity)
{
    HANDLE f = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, NULL);
    if (f == INVALID_HANDLE_VALUE) return 0;
    LARGE_INTEGER size;
    DWORD n = 0;
    if (GetFileType(f) == FILE_TYPE_DISK && GetFileSizeEx(f, &size) &&
        size.QuadPart > 0 && size.QuadPart <= capacity) {
        if (!ReadFile(f, buf, (DWORD)size.QuadPart, &n, NULL) || n != size.QuadPart) n = 0;
    }
    CloseHandle(f);
    return n;
}

static KeystoneHandleV2 connect_peer(const char *config_path, const char *identity_path)
{
    BYTE config[1024], ciphertext[4096];
    DWORD config_len = read_file(config_path, config, sizeof(config));
    DATA_BLOB input = {read_file(identity_path, ciphertext, sizeof(ciphertext)), ciphertext};
    DATA_BLOB seed = {0};
    if (!config_len || !input.cbData || !CryptUnprotectData(&input, NULL, NULL, NULL, NULL,
                                                            CRYPTPROTECT_UI_FORBIDDEN, &seed)) return 0;
    KeystoneHandleV2 node = seed.cbData == 32
        ? ks_v2_ip_connect(seed.pbData, seed.cbData, config, config_len) : 0;
    SecureZeroMemory(seed.pbData, seed.cbData);
    LocalFree(seed.pbData);
    return node;
}

static DWORD WINAPI to_network(void *ctx)
{
    Participant *s = ctx;
    BYTE ip[IP_MTU];
    DWORD size;
    while (WaitForSingleObject(s->bridge.stop, 0) == WAIT_TIMEOUT &&
           ReadFile(s->bridge.pipe, ip, sizeof(ip), &size, NULL)) {
        if (!size || ks_v2_ip_send(s->node, ip, size) != 0) break;
    }
    return WaitForSingleObject(s->bridge.stop, 0) == WAIT_OBJECT_0 ? 0 : 1;
}

static DWORD WINAPI from_network(void *ctx)
{
    Participant *s = ctx;
    BYTE ip[IP_MTU];
    while (WaitForSingleObject(s->bridge.stop, 0) == WAIT_TIMEOUT) {
        int32_t n = ks_v2_ip_read(s->node, ip, sizeof(ip));
        if (n <= 0 || n > IP_MTU || !write_packet(s->bridge.pipe, ip, (DWORD)n)) break;
    }
    return WaitForSingleObject(s->bridge.stop, 0) == WAIT_OBJECT_0 ? 0 : 1;
}

static void interrupt(void *ctx)
{
    ks_v2_ip_interrupt(((Participant *)ctx)->node);
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--help")) {
        puts("ip-participant <broker pipe ID> <IP config JSON file> <identity.dpapi>");
        return 0;
    }
    if (argc != 4 || !valid_tag(argv[1])) return 2;
    if (!unelevated()) { fputs("Run the network participant under an unelevated account.\n", stderr); return 1; }
    Participant s = {0};
    s.node = connect_peer(argv[2], argv[3]);
    if (!s.node) { fputs("Could not establish the authenticated IP session.\n", stderr); return 1; }
    char name[100];
    snprintf(name, sizeof(name), "%s%s", PIPE_PREFIX, argv[1]);
    s.bridge.pipe = CreateFileA(name, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING,
                                SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, NULL);
    int result = 1;
    if (s.bridge.pipe != INVALID_HANDLE_VALUE) {
        DWORD mode = PIPE_READMODE_MESSAGE;
        if (SetNamedPipeHandleState(s.bridge.pipe, &mode, NULL, NULL))
            result = run_pumps(&s.bridge, to_network, from_network, &s, interrupt);
        CloseHandle(s.bridge.pipe);
    }
    ks_v2_node_stop(s.node);
    return result;
}
