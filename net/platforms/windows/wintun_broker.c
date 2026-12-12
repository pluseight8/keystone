// Transfers assigned TCP/UDP packets for one IPv4 and optional IPv6 host pair.
// It has no network dialer, private key, or adapter/route creation API.
#include "bridge.h"
#include "host_pair.h"
#include <ws2tcpip.h>
#include <sddl.h>
#include <bcrypt.h>

typedef struct {
    Bridge bridge;
    HANDLE session;
    HostPair pair;
    HANDLE (WINAPI *read_event)(HANDLE);
    BYTE *(WINAPI *receive)(HANDLE, DWORD *);
    void (WINAPI *release)(HANDLE, BYTE *);
    BYTE *(WINAPI *allocate)(HANDLE, DWORD);
    void (WINAPI *send)(HANDLE, BYTE *);
} Broker;

static DWORD WINAPI from_pipe(void *ctx)
{
    Broker *s = ctx;
    BYTE packet[IP_MTU];
    DWORD size;
    while (WaitForSingleObject(s->bridge.stop, 0) == WAIT_TIMEOUT &&
           ReadFile(s->bridge.pipe, packet, sizeof(packet), &size, NULL)) {
        if (!allowed_host_packet(&s->pair, packet, size, 1)) break;
        BYTE *out = s->allocate(s->session, size);
        if (!out) {
            if (GetLastError() == ERROR_BUFFER_OVERFLOW) continue;
            break;
        }
        memcpy(out, packet, size);
        s->send(s->session, out);
    }
    return WaitForSingleObject(s->bridge.stop, 0) == WAIT_OBJECT_0 ? 0 : 1;
}

static DWORD WINAPI from_adapter(void *ctx)
{
    Broker *s = ctx;
    HANDLE events[] = {s->bridge.stop, s->read_event(s->session)};
    while (WaitForSingleObject(events[0], 0) == WAIT_TIMEOUT) {
        DWORD size = 0;
        BYTE *ip = s->receive(s->session, &size);
        if (!ip) {
            if (GetLastError() != ERROR_NO_MORE_ITEMS ||
                WaitForMultipleObjects(2, events, FALSE, INFINITE) != WAIT_OBJECT_0 + 1) break;
            continue;
        }
        BYTE copy[IP_MTU];
        int keep = allowed_host_packet(&s->pair, ip, size, 0);
        if (keep) memcpy(copy, ip, size);
        s->release(s->session, ip);
        if (keep && !write_packet(s->bridge.pipe, copy, size)) break;
    }
    return WaitForSingleObject(s->bridge.stop, 0) == WAIT_OBJECT_0 ? 0 : 1;
}

static HANDLE local_pipe(char *tag)
{
    BYTE random[16];
    if (BCryptGenRandom(NULL, random, sizeof(random), BCRYPT_USE_SYSTEM_PREFERRED_RNG) < 0)
        return INVALID_HANDLE_VALUE;
    for (size_t i = 0; i < sizeof(random); i++) sprintf(tag + 2*i, "%02x", random[i]);

    HANDLE token;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return INVALID_HANDLE_VALUE;
    union { TOKEN_USER alignment; BYTE bytes[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]; } user;
    DWORD size;
    BOOL ok = GetTokenInformation(token, TokenUser, &user, sizeof(user), &size);
    CloseHandle(token);
    LPSTR sid = NULL;
    if (!ok || !ConvertSidToStringSidA(((TOKEN_USER *)&user)->User.Sid, &sid)) return INVALID_HANDLE_VALUE;
    char sddl[512], name[100];
    snprintf(sddl, sizeof(sddl), "D:P(A;;GA;;;%s)S:(ML;;NW;;;ME)", sid);
    LocalFree(sid);
    PSECURITY_DESCRIPTOR descriptor;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorA(sddl, SDDL_REVISION_1, &descriptor, NULL))
        return INVALID_HANDLE_VALUE;
    SECURITY_ATTRIBUTES security = {sizeof(security), descriptor, FALSE};
    snprintf(name, sizeof(name), "%s%s", PIPE_PREFIX, tag);
    HANDLE pipe = CreateNamedPipeA(name, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS,
        1, 16 * IP_MTU, 16 * IP_MTU, 0, &security);
    LocalFree(descriptor);
    return pipe;
}

static int private_v4(const char *text, uint8_t *b)
{
    struct in_addr address;
    if (InetPtonA(AF_INET, text, &address) != 1) return 0;
    memcpy(b, &address, 4);
    return b[0] == 10 || (b[0] == 172 && b[1] >= 16 && b[1] <= 31) || (b[0] == 192 && b[1] == 168);
}

static int private_v6(const char *text, uint8_t *bytes)
{
    struct in6_addr address;
    if (InetPtonA(AF_INET6, text, &address) != 1) return 0;
    memcpy(bytes, &address, 16);
    return bytes[0] == 0xfd;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--help")) {
        puts("wintun-broker <existing-adapter> <local-private-IPv4> <remote-private-IPv4> [<local-ULA-IPv6> <remote-ULA-IPv6>]");
        return 0;
    }
    Broker s = {0};
    WCHAR adapter_name[256];
    if ((argc != 4 && argc != 6) || !private_v4(argv[2], s.pair.local4) ||
        !private_v4(argv[3], s.pair.remote4) || !memcmp(s.pair.local4, s.pair.remote4, 4) ||
        !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, argv[1], -1, adapter_name, 256)) return 2;
    if (argc == 6) {
        if (!private_v6(argv[4], s.pair.local6) || !private_v6(argv[5], s.pair.remote6) ||
            !memcmp(s.pair.local6, s.pair.remote6, 16)) return 2;
        s.pair.has_v6 = 1;
    }
    HMODULE dll = LoadLibraryExW(L"wintun.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!dll) { fputs("Missing trusted System32 Wintun runtime.\n", stderr); return 1; }
    HANDLE (WINAPI *open_adapter)(LPCWSTR);
    void (WINAPI *close_adapter)(HANDLE);
    HANDLE (WINAPI *start)(HANDLE, DWORD);
    void (WINAPI *end)(HANDLE);
#define BIND(target, symbol) do { FARPROC proc = GetProcAddress(dll, symbol); \
    if (!proc) { FreeLibrary(dll); return 1; } memcpy(&(target), &proc, sizeof(proc)); } while (0)
    BIND(open_adapter, "WintunOpenAdapter"); BIND(close_adapter, "WintunCloseAdapter");
    BIND(start, "WintunStartSession"); BIND(end, "WintunEndSession");
    BIND(s.read_event, "WintunGetReadWaitEvent"); BIND(s.receive, "WintunReceivePacket");
    BIND(s.release, "WintunReleaseReceivePacket"); BIND(s.allocate, "WintunAllocateSendPacket");
    BIND(s.send, "WintunSendPacket");
    HANDLE adapter = open_adapter(adapter_name);
    if (!adapter) { fputs("Could not open existing adapter.\n", stderr); FreeLibrary(dll); return 1; }
    int result = 1;
    char tag[33];
    s.bridge.pipe = local_pipe(tag);
    if (s.bridge.pipe != INVALID_HANDLE_VALUE) {
        puts(tag); fflush(stdout);
        if (await_client(s.bridge.pipe, 120000)) {
            s.session = start(adapter, 128 * 1024);
            if (s.session) {
                result = run_pumps(&s.bridge, from_adapter, from_pipe, &s, NULL);
                end(s.session);
            }
        } else {
            fputs("Participant attachment failed or timed out. Restart the broker for a new ID.\n", stderr);
        }
        CloseHandle(s.bridge.pipe);
    }
    close_adapter(adapter);
    FreeLibrary(dll);
    return result;
}
