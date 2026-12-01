// This process only transfers TCP/UDP IPv4 packets for one administrator-assigned
// /32 pair. It has no network dialer, private key, or adapter/route creation API.
#include "bridge.h"
#include <ws2tcpip.h>
#include <sddl.h>
#include <bcrypt.h>

typedef struct {
    Bridge bridge;
    HANDLE session;
    struct in_addr local_ip, remote_ip;
    HANDLE (WINAPI *read_event)(HANDLE);
    BYTE *(WINAPI *receive)(HANDLE, DWORD *);
    void (WINAPI *release)(HANDLE, BYTE *);
    BYTE *(WINAPI *allocate)(HANDLE, DWORD);
    void (WINAPI *send)(HANDLE, BYTE *);
} Broker;

static int allowed(const Broker *s, const BYTE *ip, DWORD length, int incoming)
{
    if (length < 20 || length > IP_MTU || ip[0] != 0x45 || (ip[6] & ~0x40) || ip[7] ||
        (((DWORD)ip[2] << 8) | ip[3]) != length) return 0;
    if (ip[9] == IPPROTO_TCP) {
        if (length < 40 || (ip[32] >> 4) < 5 || 20u + 4u * (ip[32] >> 4) > length) return 0;
    } else if (ip[9] == IPPROTO_UDP) {
        if (length < 28 || (((DWORD)ip[24] << 8) | ip[25]) != length - 20) return 0;
    } else return 0;
    const struct in_addr *src = incoming ? &s->remote_ip : &s->local_ip;
    const struct in_addr *dst = incoming ? &s->local_ip : &s->remote_ip;
    return !memcmp(ip+12, src, 4) && !memcmp(ip+16, dst, 4);
}

static DWORD WINAPI from_pipe(void *ctx)
{
    Broker *s = ctx;
    BYTE packet[IP_MTU];
    DWORD size;
    while (WaitForSingleObject(s->bridge.stop, 0) == WAIT_TIMEOUT &&
           ReadFile(s->bridge.pipe, packet, sizeof(packet), &size, NULL)) {
        if (!allowed(s, packet, size, 1)) break;
        BYTE *out = s->allocate(s->session, size);
        if (!out) {
            if (GetLastError() == ERROR_BUFFER_OVERFLOW) continue;
            break;
        }
        memcpy(out, packet, size);
        s->send(s->session, out);
    }
    return 0;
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
        int keep = allowed(s, ip, size, 0);
        if (keep) memcpy(copy, ip, size);
        s->release(s->session, ip);
        if (keep && !write_packet(s->bridge.pipe, copy, size)) break;
    }
    return 0;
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

static int private_v4(const char *text, struct in_addr *out)
{
    if (InetPtonA(AF_INET, text, out) != 1) return 0;
    const BYTE *b = (const BYTE *)out;
    return b[0] == 10 || (b[0] == 172 && b[1] >= 16 && b[1] <= 31) || (b[0] == 192 && b[1] == 168);
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--help")) {
        puts("wintun-broker <existing-adapter> <local-private-IPv4> <remote-private-IPv4>");
        return 0;
    }
    Broker s = {0};
    WCHAR adapter_name[256];
    if (argc != 4 || !private_v4(argv[2], &s.local_ip) || !private_v4(argv[3], &s.remote_ip) ||
        s.local_ip.s_addr == s.remote_ip.s_addr ||
        !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, argv[1], -1, adapter_name, 256)) return 2;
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
        if (ConnectNamedPipe(s.bridge.pipe, NULL) || GetLastError() == ERROR_PIPE_CONNECTED) {
            s.session = start(adapter, 128 * 1024);
            if (s.session) {
                result = run_pumps(&s.bridge, from_adapter, from_pipe, &s, NULL);
                end(s.session);
            }
        }
        CloseHandle(s.bridge.pipe);
    }
    close_adapter(adapter);
    FreeLibrary(dll);
    return result;
}
