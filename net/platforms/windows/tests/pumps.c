#include "../bridge.h"

static DWORD WINAPI lost(void *ctx)
{
    (void)ctx;
    return 1;
}

static DWORD WINAPI clean(void *ctx)
{
    (void)ctx;
    return 0;
}

static DWORD WINAPI wait_stop(void *ctx)
{
    Bridge *bridge = ctx;
    return WaitForSingleObject(bridge->stop, 5000) == WAIT_OBJECT_0 ? 0 : 1;
}

static int attachment(int early_client)
{
    char name[100];
    snprintf(name, sizeof(name), "%stest-%lu", PIPE_PREFIX, GetCurrentProcessId());
    HANDLE pipe = CreateNamedPipeA(name, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS,
        1, IP_MTU, IP_MTU, 0, NULL);
    if (pipe == INVALID_HANDLE_VALUE) return 0;
    HANDLE client = INVALID_HANDLE_VALUE;
    if (early_client) {
        client = CreateFileA(name, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING,
                             SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, NULL);
    }
    int ok = await_client(pipe, early_client ? 2000 : 50) == early_client;
    if (early_client) {
        BYTE sent = 42, received = 0;
        DWORD length;
        ok = ok && write_packet(pipe, &sent, 1) &&
            ReadFile(client, &received, 1, &length, NULL) && length == 1 && received == sent;
    }
    if (client != INVALID_HANDLE_VALUE) CloseHandle(client);
    CloseHandle(pipe);
    return ok;
}

static DWORD WINAPI test_attachment(void *ctx)
{
    (void)ctx;
    return attachment(0) && attachment(1) ? 0 : 1;
}

int main(void)
{
    Bridge bridge = {0};
    if (!run_pumps(&bridge, lost, wait_stop, &bridge, NULL)) return 1;
    if (!run_pumps(&bridge, wait_stop, lost, &bridge, NULL)) return 1;
    if (run_pumps(&bridge, clean, wait_stop, &bridge, NULL)) return 1;
    // A missing participant must not block the broker or the test runner forever.
    HANDLE test = CreateThread(NULL, 0, test_attachment, NULL, 0, NULL);
    DWORD code;
    if (!test || WaitForSingleObject(test, 5000) != WAIT_OBJECT_0 ||
        !GetExitCodeThread(test, &code) || code != 0) return 1;
    CloseHandle(test);
    return 0;
}
