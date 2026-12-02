// SPDX-License-Identifier: Apache-2.0 OR MIT
// Native BFE lifetime fixture. The rule only matches this executable's IPv4
// outbound UDP requests to loopback port 9. It has no persistent objects.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <initguid.h>
#include <fwpmu.h>
#include <rpc.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static DWORD install_filter(HANDLE engine, const GUID *key)
{
    wchar_t image[32768];
    DWORD length = GetModuleFileNameW(NULL, image, 32768);
    if (!length || length == 32768) return ERROR_BAD_PATHNAME;
    FWP_BYTE_BLOB *app = NULL;
    DWORD status = FwpmGetAppIdFromFileName0(image, &app);
    if (status != ERROR_SUCCESS) return status;

    FWPM_FILTER_CONDITION0 conditions[4] = {0};
    conditions[0].fieldKey = FWPM_CONDITION_ALE_APP_ID;
    conditions[0].conditionValue.type = FWP_BYTE_BLOB_TYPE;
    conditions[0].conditionValue.byteBlob = app;
    conditions[1].fieldKey = FWPM_CONDITION_IP_REMOTE_ADDRESS;
    conditions[1].conditionValue.type = FWP_UINT32;
    conditions[1].conditionValue.uint32 = 0x7f000001;
    conditions[2].fieldKey = FWPM_CONDITION_IP_REMOTE_PORT;
    conditions[2].conditionValue.type = FWP_UINT16;
    conditions[2].conditionValue.uint16 = 9;
    conditions[3].fieldKey = FWPM_CONDITION_IP_PROTOCOL;
    conditions[3].conditionValue.type = FWP_UINT8;
    conditions[3].conditionValue.uint8 = 17;
    for (size_t i = 0; i < 4; ++i) conditions[i].matchType = FWP_MATCH_EQUAL;

    FWPM_FILTER0 filter = {0};
    filter.filterKey = *key;
    filter.displayData.name = L"Keystone private WFP lifecycle test";
    filter.layerKey = FWPM_LAYER_ALE_AUTH_CONNECT_V4;
    filter.subLayerKey = FWPM_SUBLAYER_UNIVERSAL;
    filter.action.type = FWP_ACTION_BLOCK;
    filter.filterCondition = conditions;
    filter.numFilterConditions = 4;
    status = FwpmFilterAdd0(engine, &filter, NULL, NULL);
    FwpmFreeMemory0((void **)&app);
    return status;
}

int main(int argc, char **argv)
{
    GUID key;
    if (argc != 3 || UuidFromStringA((RPC_CSTR)argv[2], &key) != RPC_S_OK) return 2;
    int holder = strcmp(argv[1], "hold") == 0;
    if (!holder && strcmp(argv[1], "lookup") != 0) return 2;

    FWPM_SESSION0 session = {0};
    session.flags = FWPM_SESSION_FLAG_DYNAMIC;
    HANDLE engine = NULL;
    DWORD status = FwpmEngineOpen0(NULL, RPC_C_AUTHN_WINNT, NULL, &session, &engine);
    if (status == ERROR_SUCCESS) {
        if (holder) {
            status = install_filter(engine, &key);
            if (status == ERROR_SUCCESS) Sleep(45000);
        } else {
            FWPM_FILTER0 *found = NULL;
            status = FwpmFilterGetByKey0(engine, &key, &found);
            if (status == ERROR_SUCCESS) FwpmFreeMemory0((void **)&found);
        }
        FwpmEngineClose0(engine);
    }
    if (status == ERROR_SUCCESS) return 0;
    if (!holder && status == (DWORD)FWP_E_FILTER_NOT_FOUND) return 3;
    fprintf(stderr, "BFE operation failed with status 0x%08lx\n", (unsigned long)status);
    return 1;
}
