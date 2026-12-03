#ifndef KEYSTONE_WINDOWS_BRIDGE_H
#define KEYSTONE_WINDOWS_BRIDGE_H
#define _WIN32_WINNT 0x0602
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <string.h>
#define IP_MTU 1280
#define PIPE_PREFIX "\\\\.\\pipe\\Keystone-IP-"

typedef struct {
    HANDLE stop;
    HANDLE pipe;
} Bridge;

static inline int valid_tag(const char *tag)
{
    return strlen(tag) == 32 && strspn(tag, "0123456789abcdef") == 32;
}

static int write_packet(HANDLE pipe, const BYTE *packet, DWORD length)
{
    DWORD written = 0;
    return WriteFile(pipe, packet, length, &written, NULL) && written == length;
}

/* Once either direction ends, cancel blocked reads/writes before freeing the
 * session. The repeated cancellation covers a worker entering a syscall just
 * after observing the previous stop state. */
static int run_pumps(Bridge *bridge, LPTHREAD_START_ROUTINE a, LPTHREAD_START_ROUTINE b,
                     void *state, void (*interrupt)(void *))
{
    HANDLE threads[2];
    bridge->stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!bridge->stop) return 1;
    threads[0] = CreateThread(NULL, 0, a, state, 0, NULL);
    threads[1] = threads[0] ? CreateThread(NULL, 0, b, state, 0, NULL) : NULL;
    DWORD ended = threads[1] ? WaitForMultipleObjects(2, threads, FALSE, INFINITE) : WAIT_FAILED;
    DWORD code = 1;
    int success = ended < WAIT_OBJECT_0 + 2 &&
        GetExitCodeThread(threads[ended - WAIT_OBJECT_0], &code) && code == 0;
    SetEvent(bridge->stop);
    if (interrupt) interrupt(state);
    for (int i = 0; i < 2; i++) {
        if (!threads[i]) continue;
        while (WaitForSingleObject(threads[i], 20) == WAIT_TIMEOUT)
            CancelSynchronousIo(threads[i]);
        CloseHandle(threads[i]);
    }
    CloseHandle(bridge->stop);
    return success ? 0 : 1;
}
#endif
