// Read the cost of the Windows route to one already known, numeric neighbor IP.
// This helper makes no connections and requires no administrator privileges.
#define _WIN32_WINNT 0x0602
#define COBJMACROS
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <objbase.h>
#include <initguid.h>
#include <netlistmgr.h>
#include <stdio.h>
#include <string.h>

static int parse_peer(const char *text, NLM_SOCKADDR *result)
{
    struct sockaddr_in v4 = {0};
    v4.sin_family = AF_INET;
    if (InetPtonA(AF_INET, text, &v4.sin_addr) == 1) {
        memcpy(result->data, &v4, sizeof(v4));
        return 1;
    }
    struct sockaddr_in6 v6 = {0};
    v6.sin6_family = AF_INET6;
    if (InetPtonA(AF_INET6, text, &v6.sin6_addr) == 1) {
        memcpy(result->data, &v6, sizeof(v6));
        return 1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    NLM_SOCKADDR peer = {0};
    if (argc != 2 || !parse_peer(argv[1], &peer)) {
        fputs("Usage: neighbor-cost <numeric neighbor IPv4 or IPv6 address>\n", stderr);
        return 2;
    }
    DWORD cost = NLM_CONNECTION_COST_UNKNOWN;
    HRESULT hr = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    if (SUCCEEDED(hr)) {
        INetworkCostManager *manager = NULL;
        hr = CoCreateInstance(&CLSID_NetworkListManager, NULL, CLSCTX_ALL,
                              &IID_INetworkCostManager, (void **)&manager);
        if (SUCCEEDED(hr)) {
            hr = INetworkCostManager_GetCost(manager, &cost, &peer);
            INetworkCostManager_Release(manager);
        }
        CoUninitialize();
    }

    const char *level = "unknown";
    if (hr == S_OK) {
        switch (cost & 0xffffu) {
            case NLM_CONNECTION_COST_FIXED: level = "fixed"; break;
            case NLM_CONNECTION_COST_VARIABLE: level = "variable"; break;
            case NLM_CONNECTION_COST_UNRESTRICTED: level = "unrestricted"; break;
        }
    } else {
        cost = NLM_CONNECTION_COST_UNKNOWN;
    }
    printf("{\"cost\":\"%s\",\"flags\":%lu,\"roaming\":%s,\"cost_sensitive\":%s,\"hresult\":\"0x%08lx\"}\n",
           level, (unsigned long)cost, cost & NLM_CONNECTION_COST_ROAMING ? "true" : "false",
           cost == NLM_CONNECTION_COST_UNRESTRICTED ? "false" : "true", (unsigned long)hr);
    return hr == S_OK ? 0 : 1;
}
