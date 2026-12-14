// Standalone, unelevated Win32 participant. No adapter or route configuration.
#define _WIN32_WINNT 0x0602
#define COBJMACROS
#define _UNICODE
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <iphlpapi.h>
#include <netioapi.h>
#include <objbase.h>
#include <initguid.h>
#include <netlistmgr.h>
#include <wchar.h>

typedef struct {
    GUID network;
    NET_LUID adapter;
    BYTE endpoint[5]; // network byte order IPv4 followed by prefix length
} Link;

static HWND status, action;
static HANDLE input, output, worker;
static Link selected;
static BOOL russian;
static ULONGLONG last_report;
#define text(en, ru) (russian ? L##ru : L##en)

static BOOL eligible(ULONG address, unsigned prefix)
{
    ULONG ip = ntohl(address);
    unsigned min = (ip >> 24) == 10 ? 8 : (ip >> 20) == 0xac1 ? 12 :
                   (ip >> 16) == 0xc0a8 ? 16 : 32;
    if (prefix < min || prefix > 30) return FALSE;
    ULONG mask = (1UL << (32 - prefix)) - 1;
    return (ip & mask) != 0 && (ip & mask) != mask;
}

// Require one unambiguous Private profile, physical adapter and host address.
static BOOL get_link(Link *result)
{
    INetworkListManager *manager = NULL;
    IEnumNetworkConnections *items = NULL;
    MIB_UNICASTIPADDRESS_TABLE *addresses = NULL;
    unsigned matches = 0;
    HRESULT hr = CoCreateInstance(&CLSID_NetworkListManager, NULL, CLSCTX_ALL,
                                  &IID_INetworkListManager, (void **)&manager);
    if (FAILED(hr)) return FALSE;
    hr = INetworkListManager_GetNetworkConnections(manager, &items);
    INetworkListManager_Release(manager);
    if (FAILED(hr)) return FALSE;
    if (GetUnicastIpAddressTable(AF_INET, &addresses) != NO_ERROR) {
        IEnumNetworkConnections_Release(items);
        return FALSE;
    }
    INetworkConnection *connection = NULL;
    ULONG fetched;
    while ((hr = IEnumNetworkConnections_Next(items, 1, &connection, &fetched)) == S_OK) {
        INetwork *network = NULL;
        NLM_NETWORK_CATEGORY category;
        GUID adapter, network_id;
        VARIANT_BOOL connected = VARIANT_FALSE;
        MIB_IF_ROW2 row = {0};
        if (SUCCEEDED(INetworkConnection_get_IsConnected(connection, &connected)) &&
            connected == VARIANT_TRUE &&
            SUCCEEDED(INetworkConnection_GetAdapterId(connection, &adapter)) &&
            ConvertInterfaceGuidToLuid(&adapter, &row.InterfaceLuid) == NO_ERROR &&
            GetIfEntry2(&row) == NO_ERROR && row.OperStatus == IfOperStatusUp &&
            row.InterfaceAndOperStatusFlags.HardwareInterface &&
            (row.Type == IF_TYPE_ETHERNET_CSMACD || row.Type == IF_TYPE_IEEE80211) &&
            SUCCEEDED(INetworkConnection_GetNetwork(connection, &network)) &&
            SUCCEEDED(INetwork_GetCategory(network, &category)) &&
            category == NLM_NETWORK_CATEGORY_PRIVATE &&
            SUCCEEDED(INetwork_GetNetworkId(network, &network_id))) {
            for (ULONG i = 0; i < addresses->NumEntries; ++i) {
                MIB_UNICASTIPADDRESS_ROW *ip = &addresses->Table[i];
                ULONG addr = ip->Address.Ipv4.sin_addr.s_addr;
                if (ip->InterfaceLuid.Value != row.InterfaceLuid.Value ||
                    ip->DadState != IpDadStatePreferred || ip->SkipAsSource ||
                    !eligible(addr, ip->OnLinkPrefixLength)) continue;
                result->network = network_id;
                result->adapter = row.InterfaceLuid;
                memcpy(result->endpoint, &addr, 4);
                result->endpoint[4] = ip->OnLinkPrefixLength;
                ++matches;
            }
        }
        if (network) INetwork_Release(network);
        INetworkConnection_Release(connection);
    }
    FreeMibTable(addresses);
    IEnumNetworkConnections_Release(items);
    return hr == S_FALSE && matches == 1;
}

static void stop(HWND window, LPCWSTR message)
{
    KillTimer(window, 1);
    if (input) CloseHandle(input);
    if (output) CloseHandle(output);
    if (worker) {
        WaitForSingleObject(worker, 1000);
        CloseHandle(worker);
    }
    input = output = worker = NULL;
    SetWindowText(action, text("Connect", "Подключиться"));
    SetWindowText(status, message);
}

static BOOL send_bytes(const BYTE *data, DWORD size)
{
    DWORD n = 0;
    return WriteFile(input, data, size, &n, NULL) && n == size;
}

static BOOL start(HWND window)
{
    WCHAR path[MAX_PATH];
    DWORD size = GetModuleFileName(NULL, path, MAX_PATH);
    if (!size || size >= MAX_PATH) return FALSE;
    WCHAR *name = wcsrchr(path, L'\\');
    if (!name || wcscpy_s(name + 1, MAX_PATH - (name + 1 - path), L"nearby_windows.exe")) return FALSE;

    SECURITY_ATTRIBUTES security = {sizeof(security), NULL, TRUE};
    STARTUPINFO si = {0};
    PROCESS_INFORMATION process = {0};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    BOOL ready = CreatePipe(&si.hStdInput, &input, &security, 0) &&
                 CreatePipe(&output, &si.hStdOutput, &security, 0) &&
                 SetHandleInformation(input, HANDLE_FLAG_INHERIT, 0) &&
                 SetHandleInformation(output, HANDLE_FLAG_INHERIT, 0);
    si.hStdError = si.hStdOutput;
    BOOL started = ready && CreateProcess(path, NULL, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                                           NULL, NULL, &si, &process);
    if (si.hStdInput) CloseHandle(si.hStdInput);
    if (si.hStdOutput) CloseHandle(si.hStdOutput);
    if (!started) return FALSE;
    CloseHandle(process.hThread);
    worker = process.hProcess;
    last_report = GetTickCount64();
    return send_bytes(selected.endpoint, 5) && SetTimer(window, 1, 1000, NULL);
}

static void update(HWND window)
{
    Link now;
    if (!get_link(&now) || !IsEqualGUID(&now.network, &selected.network) ||
        now.adapter.Value != selected.adapter.Value || memcmp(now.endpoint, selected.endpoint, 5)) {
        stop(window, text("Network changed. Connect again.", "Сеть изменилась. Подключитесь снова."));
        return;
    }
    BYTE ping = 1, count;
    DWORD size, n;
    if (WaitForSingleObject(worker, 0) != WAIT_TIMEOUT || !send_bytes(&ping, 1) ||
        !PeekNamedPipe(output, NULL, 0, NULL, &size, NULL)) goto failed;
    if (GetTickCount64() - last_report > 7000) goto failed;
    if (!size) return;
    last_report = GetTickCount64();
    if (size > 6) goto failed;
    while (size--) {
        if (!ReadFile(output, &count, 1, &n, NULL) || n != 1 || count > 6) goto failed;
    }
    // The companion cannot report zero until its local listener is running.
    WCHAR label[80];
    swprintf(label, 80, count
        ? text("Networks joined\nDirect neighbors · %u", "Сети объединены\nПрямых соседей · %u")
        : text("Your network is active\nDirect neighbors · %u", "Ваша сеть активна\nПрямых соседей · %u"),
        (unsigned)count);
    SetWindowText(status, label);
    return;
failed:
    stop(window, text("Connection unavailable", "Подключение недоступно"));
}

static HWND control(HWND parent, LPCWSTR kind, LPCWSTR label, int top, int height, int id)
{
    HWND child = CreateWindow(kind, label, WS_CHILD | WS_VISIBLE | (id ? WS_TABSTOP | BS_DEFPUSHBUTTON : SS_CENTER),
                              16, top, 368, height, parent, (HMENU)(INT_PTR)id, NULL, NULL);
    SendMessage(child, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT), TRUE);
    return child;
}

static LRESULT CALLBACK handle(HWND window, UINT msg, WPARAM w, LPARAM l)
{
    switch (msg) {
    case WM_CREATE:
        status = control(window, L"STATIC", text("Disconnected", "Не подключено"), 18, 42, 0);
        if (!status || !control(window, L"STATIC", text(
            "This PC hosts a network. Nearby hosts join automatically. Others on this private network can see your public ID.\nNo VPN, relay or access to this PC.",
            "Этот компьютер станет хостом. Сети рядом объединятся автоматически. В частной сети виден ваш публичный ID.\nБез VPN, транзита и доступа к компьютеру."),
            66, 94, 0)) return -1;
        action = control(window, L"BUTTON", text("Connect", "Подключиться"), 166, 48, 1);
        if (!action) return -1;
        SetFocus(action);
        return 0;
    case WM_COMMAND:
        if ((HWND)l != action || HIWORD(w) != BN_CLICKED) break;
        if (worker) stop(window, text("Disconnected", "Не подключено"));
        else if (!get_link(&selected)) SetWindowText(status,
            text("One private Wi-Fi or Ethernet network required", "Нужна одна частная сеть Wi-Fi или Ethernet"));
        else if (!start(window)) stop(window, text("Could not start participant", "Не удалось подключиться"));
        else {
            SetWindowText(action, text("Disconnect", "Отключиться"));
            SetWindowText(status, text("Starting…", "Подключение…"));
        }
        return 0;
    case WM_TIMER:
        if (worker && w == 1) update(window);
        return 0;
    case WM_POWERBROADCAST:
        if (w == PBT_APMSUSPEND && worker) stop(window, text("Disconnected", "Не подключено"));
        return TRUE;
    case WM_DESTROY:
        stop(window, L"");
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProc(window, msg, w, l);
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show)
{
    (void)previous;
    (void)args;
    if (FAILED(CoInitializeEx(NULL, COINIT_APARTMENTTHREADED))) return 1;
    russian = PRIMARYLANGID(GetUserDefaultUILanguage()) == LANG_RUSSIAN;
    WNDCLASS wc = {0};
    wc.hInstance = instance;
    wc.lpszClassName = L"KeystoneNearby";
    wc.lpfnWndProc = handle;
    wc.hCursor = LoadCursor(NULL, IDC_ARROW);
    wc.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    if (!RegisterClass(&wc)) return 1;
    DWORD style = WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    RECT rect = {0, 0, 400, 234};
    AdjustWindowRect(&rect, style, FALSE);
    HWND window = CreateWindow(wc.lpszClassName, text("Keystone · Nearby", "Keystone · Участники рядом"),
        style, CW_USEDEFAULT, CW_USEDEFAULT, rect.right - rect.left, rect.bottom - rect.top,
        NULL, NULL, instance, NULL);
    if (!window) return 1;
    ShowWindow(window, show);
    MSG message;
    while (GetMessage(&message, NULL, 0, 0) > 0) {
        if (IsDialogMessage(window, &message)) continue;
        TranslateMessage(&message);
        DispatchMessage(&message);
    }
    CoUninitialize();
    return 0;
}
