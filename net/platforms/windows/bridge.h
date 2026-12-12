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

/* Cancellation can race with a worker entering a synchronous syscall.
 * Join it before releasing any handle still in use by that worker. */
static void cancel_and_join(HANDLE thread)
{
    while (WaitForSingleObject(thread, 20) == WAIT_TIMEOUT)
        CancelSynchronousIo(thread);
    CloseHandle(thread);
}

static DWORD WINAPI accept_client(void *pipe)
{
    return ConnectNamedPipe(pipe, NULL) || GetLastError() == ERROR_PIPE_CONNECTED ? 0 : 1;
}

/* Preserve synchronous pipe semantics for both packet pumps. A late
 * connection during cancellation must not start a new Wintun session. */
static inline int await_client(HANDLE pipe, DWORD timeout_ms)
{
    HANDLE worker = CreateThread(NULL, 0, accept_client, pipe, 0, NULL);
    if (!worker) return 0;
    DWORD code;
    int connected = WaitForSingleObject(worker, timeout_ms) == WAIT_OBJECT_0 &&
        GetExitCodeThread(worker, &code) && code == 0;
    cancel_and_join(worker);
    return connected;
}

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
        if (threads[i]) cancel_and_join(threads[i]);
    }
    CloseHandle(bridge->stop);
    return success ? 0 : 1;
}
#endif
