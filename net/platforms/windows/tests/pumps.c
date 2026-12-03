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

int main(void)
{
    Bridge bridge = {0};
    if (!run_pumps(&bridge, lost, wait_stop, &bridge, NULL)) return 1;
    if (!run_pumps(&bridge, wait_stop, lost, &bridge, NULL)) return 1;
    if (run_pumps(&bridge, clean, wait_stop, &bridge, NULL)) return 1;
    return 0;
}
