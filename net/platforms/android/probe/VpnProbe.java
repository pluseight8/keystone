package org.keystone.net.probe;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Bundle;
import android.os.IBinder;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.OsConstants;
import android.util.Log;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.function.Consumer;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;

/** Acceptance fixture in a separate ordinary application UID. */
public final class VpnProbe extends Activity {
    private static final String TAG = "KeystoneProbe";
    private String record;
    private static void check(boolean value, String reason) {
        if (!value) throw new IllegalStateException(reason);
    }
    private void report(String value) { Log.i(TAG, record + " " + value); }

    // Android can freeze a cached Activity while the user changes a setting.
    // Keep continuous probes in a user-visible dataSync service in the same
    // ordinary probe UID. No binding, reconnect, wake lock or power exemption.
    public static final class ActiveTransfer extends Service {
        private boolean started;

        @Override public IBinder onBind(Intent intent) { return null; }

        @Override public int onStartCommand(Intent intent, int flags, int startId) {
            if (started) return START_NOT_STICKY;
            String id = intent.getStringExtra("record");
            check(id != null && id.matches("[0-9a-f]{12}"), "invalid transfer marker");
            boolean observeRestart = intent.getBooleanExtra("guard", false);
            int port = intent.getIntExtra("port", 0);
            NotificationChannel channel = new NotificationChannel(
                    "transfer", "Test transfer", NotificationManager.IMPORTANCE_LOW);
            getSystemService(NotificationManager.class).createNotificationChannel(channel);
            startForeground(1, new Notification.Builder(this, channel.getId())
                    .setSmallIcon(android.R.drawable.stat_notify_sync)
                    .setContentTitle("Keystone lab probe")
                    .setContentText(observeRestart ? "Checking VPN continuity" : "Verifying a TCP transfer")
                    .setOngoing(true).build());
            started = true;
            Consumer<String> report = row -> Log.i(TAG, id + " " + row);
            new Thread(() -> {
                try {
                    if (observeRestart) {
                        guard(this, id, port, report);
                    } else {
                        hold(this, false, true, report);
                    }
                } catch (Exception ex) {
                    report.accept(observeRestart ? "FAIL guard service" : "FAIL " + ex.getClass().getName());
                } finally {
                    stopSelf();
                }
            }, "ActiveTransfer").start();
            return START_NOT_STICKY;
        }
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        String action = getIntent().getStringExtra("action");
        record = getIntent().getStringExtra("record");
        if ("browser".equals(action)) {
            final String page = "https://v4.knp.test/";
            WebView web = new WebView(this);
            setContentView(web);
            web.setWebViewClient(new WebViewClient() {
                private boolean completed;
                private void result(String message) {
                    if (!completed) {
                        completed = true;
                        report(message);
                    }
                }
                @Override public boolean onRenderProcessGone(WebView view, android.webkit.RenderProcessGoneDetail detail) {
                    result("FAIL WebView renderer");
                    if (view.getParent() instanceof android.view.ViewGroup) {
                        ((android.view.ViewGroup) view.getParent()).removeView(view);
                    }
                    view.destroy();
                    return true;
                }
                @Override public void onReceivedError(WebView view, android.webkit.WebResourceRequest request,
                                                       android.webkit.WebResourceError error) {
                    if (request.isForMainFrame()) result("FAIL WebView main resource");
                }
                @Override public void onReceivedHttpError(WebView view, android.webkit.WebResourceRequest request,
                                                           android.webkit.WebResourceResponse response) {
                    if (request.isForMainFrame()) result("FAIL WebView HTTP status");
                }
                @Override public void onPageFinished(WebView view, String url) {
                    if (page.equals(url) && "KNP HTTPS".equals(view.getTitle())) result("PASS WebView HTTPS");
                }
            });
            web.loadUrl(page);
            return;
        }
        if ("session".equals(action) || "guard".equals(action)) {
            check(record != null && record.matches("[0-9a-f]{12}"), "invalid transfer marker");
            startForegroundService(new Intent(this, ActiveTransfer.class)
                    .putExtra("record", record).putExtra("guard", "guard".equals(action))
                    .putExtra("port", getIntent().getIntExtra("port", 0)));
            return;
        }
        boolean background = "background".equals(action);
        boolean holding = "hold".equals(action) || "bound".equals(action) || background;
        new Thread(() -> {
            try {
                if (holding) {
                    hold(this, "bound".equals(action), background, this::report);
                } else if ("dns-path".equals(action) || "dns-path-host".equals(action)) {
                    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
                    Network initial = cm.getActiveNetwork();
                    String link = DnsPath.link(cm, initial);
                    for (boolean v6 : new boolean[]{false, true}) {
                        String result = DnsPath.resolve(record, v6);
                        check(link.equals(DnsPath.link(cm, initial)), "network changed during DNS control");
                        report("DNS PATH " + link + (v6 ? " AAAA " : " A ") + result);
                    }
                    if ("dns-path-host".equals(action)) {
                        // Both resolve() calls above verify the emulator and marker first.
                        String lookup = DnsProbe.lookup(record);
                        check(link.equals(DnsPath.link(cm, initial)), "network changed during host lookup");
                        report("DNS HOST " + link + " " + lookup);
                    }
                    report("PASS DNS paths");
                } else if ("controls".equals(action)) {
                    int port = getIntent().getIntExtra("port", 0);
                    check(port >= 1024 && port != 15000 && port <= 65535, "invalid control port");
                    check(record.matches("[a-f0-9]{12}"), "invalid control marker");
                    byte[] marker = record.getBytes(StandardCharsets.US_ASCII);
                    for (String host : new String[]{"10.0.2.2", "fec0::2"}) {
                        String family = host.indexOf(':') < 0 ? "v4" : "v6";
                        InetSocketAddress address = new InetSocketAddress(host, port);
                        report("CONTROL TCP " + family + " " + tcpControl(address, marker));
                        report("CONTROL UDP " + family + " " + udpControl(address, marker));
                    }
                    report("PASS controls");
                } else if ("interrupt-v4".equals(action) || "interrupt-v6".equals(action)
                        || "resume-v4".equals(action) || "resume-v6".equals(action)) {
                    String family = action.endsWith("v6") ? "v6" : "v4";
                    String domain = family + ".knp.test";
                    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
                    Network vpn = activeVpn(cm);
                    check(vpn != null, "VPN required");
                    check(InetAddress.getByName(domain).equals(DnsProbe.expectedAddress(family.equals("v6"))),
                          "wrong test destination");
                    java.io.File partial = new java.io.File(getFilesDir(), "partial-" + family);
                    if (action.startsWith("interrupt-")) {
                        String cause = RangeProbe.interrupt(partial, domain, () -> vpn.equals(activeVpn(cm)),
                                () -> report("FILE checkpoint " + family));
                        report("FILE interrupted " + cause);
                        report("PASS interruption");
                    } else {
                        RangeProbe.finish(partial, domain, () -> vpn.equals(activeVpn(cm)));
                        report("PASS resumed " + family);
                    }
                } else if ("latency".equals(action) || "upload".equals(action)) {
                    boolean upload = "upload".equals(action);
                    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
                    Network vpn = activeVpn(cm);
                    check(vpn != null, "VPN required");
                    for (String family : new String[]{"v4", "v6"}) {
                        String domain = family + ".knp.test";
                        boolean v6 = family.equals("v6");
                        check(InetAddress.getByName(domain).equals(DnsProbe.expectedAddress(v6)),
                              "wrong test destination");
                        JSONArray samples = new JSONArray(LoadProbe.measure(domain, v6 ? 16 : 4,
                                () -> vpn.equals(activeVpn(cm)), upload));
                        report((upload ? "UPLOAD " : "LATENCY ") + family + " " + samples);
                    }
                    report(upload ? "PASS upload" : "PASS load");
                } else if ("ready".equals(action)) {
                    ConnectivityManager cm = getSystemService(ConnectivityManager.class);
                    Network vpn = activeVpn(cm);
                    try (Socket conn = new Socket()) {
                        if (!connectControl(conn, new InetSocketAddress("11.77.0.10", 15000), 1500)) return;
                        conn.setSoTimeout(1500);
                        DataOutputStream out = new DataOutputStream(conn.getOutputStream());
                        out.writeInt(1);
                        out.write(12);
                        check(conn.getInputStream().read() == 12, "missing exit echo");
                        check("same".equals(vpnChange(cm, vpn)), "default VPN changed during fresh echo");
                        report("PASS exit ready");
                    }
                } else if ("socket".equals(action) || "initial".equals(action)) {
                    String destination = getIntent().getStringExtra("destination");
                    int port = getIntent().getIntExtra("port", 0);
                    InetSocketAddress address = new InetSocketAddress(destination, port);
                    Network initial = "initial".equals(action) ? awaitInitialWifi(address) : null;
                    try (Socket conn = new Socket()) {
                        if (!connectControl(conn, address, 2500)) return;
                        conn.setSoTimeout(2500);
                        DataOutputStream output = new DataOutputStream(conn.getOutputStream());
                        output.write(11);
                        check(conn.getInputStream().read() == 11, "missing decoy reply");
                        if (initial != null) {
                            check(initial.equals(getSystemService(ConnectivityManager.class).getActiveNetwork()),
                                  "initial Wi-Fi changed during direct control");
                        }
                        report("PASS direct socket");
                    }
                } else if ("suite".equals(action)) {
                    // Earlier log entries can rotate out during a long transfer
                    // or a busy Android restart. Send all checks as one record.
                    JSONArray rows = new JSONArray();
                    try {
                        suite(rows);
                        rows.put("PASS suite");
                    } catch (Throwable failure) {
                        rows.put("FAIL " + failure.getClass().getName());
                    }
                    String receipt = "SUITE/1 " + rows;
                    check(receipt.getBytes(StandardCharsets.UTF_8).length <= 3000, "suite receipt too large");
                    report(receipt);
                } else {
                    report("FAIL unknown probe action");
                }
            } catch (Throwable ex) {
                boolean privateError = holding || "dns-path".equals(action)
                        || "dns-path-host".equals(action)
                        || (action != null && (action.startsWith("interrupt-") || action.startsWith("resume-")));
                report("FAIL " + ex.getClass().getName() + (privateError ? "" : ": " + ex.getMessage()));
            }
        }).start();
    }

    // A matching LinkProperties route can precede the app UID's kernel route.
    // UDP connect selects a source without sending a datagram. Require that
    // source on this Wi-Fi link before making the single positive TCP attempt.
    private static InetAddress selectedSource(InetSocketAddress destination, LinkProperties link) {
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.connect(destination);
            InetAddress selected = socket.getLocalAddress();
            if (!selected.isAnyLocalAddress() && !selected.isLoopbackAddress()
                    && link.getLinkAddresses().stream().anyMatch(a -> selected.equals(a.getAddress())))
                return selected;
        } catch (IOException ignored) {
            // DHCP or UID routing may still be settling.
        }
        return null;
    }

    // No socket binding or wait for Wi-Fi in a protected or negative test.
    private Network awaitInitialWifi(InetSocketAddress destination) throws InterruptedException {
        ConnectivityManager cm = getSystemService(ConnectivityManager.class);
        long deadline = SystemClock.elapsedRealtime() + 20000;
        Network previous = null;
        InetAddress lastSource = null;
        long since = 0;
        String stage = "default";
        while (SystemClock.elapsedRealtime() < deadline) {
            Network network = cm.getActiveNetwork();
            NetworkCapabilities caps = network == null ? null : cm.getNetworkCapabilities(network);
            LinkProperties link = network == null ? null : cm.getLinkProperties(network);
            InetAddress source = null;
            if (network == null) stage = "default";
            else if (caps == null) stage = "capabilities";
            else if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) stage = "transport";
            else if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)) stage = "vpn";
            else if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_SUSPENDED)) stage = "suspended";
            else if (link == null) stage = "link";
            else if (link.getRoutes().stream().noneMatch(r -> r.matches(destination.getAddress()))) stage = "route";
            else {
                source = selectedSource(destination, link);
                stage = source == null ? "source" : "settling";
            }
            if (source != null && network.equals(cm.getActiveNetwork())) {
                long now = SystemClock.elapsedRealtime();
                if (!network.equals(previous) || !source.equals(lastSource)) since = now;
                else if (now - since >= 2000) return network;
                previous = network;
                lastSource = source;
            } else {
                previous = null;
                lastSource = null;
            }
            Thread.sleep(500);
        }
        throw new IllegalStateException("initial Wi-Fi unavailable to application (" + stage + ")");
    }

    // A read timeout or bad echo after the TCP handshake is never evidence
    // that a direct connection was blocked. Only classify connect() itself.
    private boolean connectControl(Socket conn, InetSocketAddress target, int timeout) throws IOException {
        try {
            conn.connect(target, timeout);
            return true;
        } catch (IOException failure) {
            report("NO CONNECTION " + controlFailure(failure));
            return false;
        }
    }

    private static String controlFailure(IOException failure) throws IOException {
        String reason = null;
        for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
            if (cause instanceof java.net.SocketTimeoutException) reason = "timeout";
            if (cause instanceof java.net.NoRouteToHostException) reason = "unreachable";
            if (cause instanceof java.net.PortUnreachableException) reason = "refused";
            if (cause instanceof ErrnoException) {
                int errno = ((ErrnoException) cause).errno;
                if (errno == OsConstants.ETIMEDOUT) reason = "timeout";
                if (errno == OsConstants.EACCES || errno == OsConstants.EPERM) reason = "denied";
                if (errno == OsConstants.ECONNREFUSED) reason = "refused";
                if (errno == OsConstants.ENETDOWN || errno == OsConstants.ENETUNREACH ||
                        errno == OsConstants.EHOSTUNREACH) reason = "unreachable";
            }
        }
        if (reason == null) throw failure;
        return reason;
    }

    private static String tcpControl(InetSocketAddress target, byte[] marker) throws IOException {
        try (Socket conn = new Socket()) {
            try {
                conn.connect(target, 2500);
            } catch (IOException failure) {
                return controlFailure(failure);
            }
            conn.setSoTimeout(2500);
            conn.getOutputStream().write(marker);
            byte[] answer = new byte[marker.length];
            new DataInputStream(conn.getInputStream()).readFully(answer);
            check(Arrays.equals(answer, marker), "incorrect direct TCP reply");
            return "echo";
        }
    }

    private static String udpControl(InetSocketAddress target, byte[] marker) throws IOException {
        try (DatagramSocket conn = new DatagramSocket()) {
            conn.setSoTimeout(2500);
            DatagramPacket reply = new DatagramPacket(new byte[marker.length + 1], marker.length + 1);
            try {
                conn.connect(target);
                conn.send(new DatagramPacket(marker, marker.length));
                conn.receive(reply);
            } catch (IOException failure) {
                // Every sent datagram is counted by the independent host.
                // A timeout alone cannot prove that the request was blocked.
                return controlFailure(failure);
            }
            check(reply.getLength() == marker.length &&
                  Arrays.equals(Arrays.copyOf(reply.getData(), reply.getLength()), marker), "incorrect direct UDP reply");
            return "echo";
        }
    }

    private static Network activeVpn(ConnectivityManager cm) {
        Network network = cm.getActiveNetwork();
        NetworkCapabilities caps = network == null ? null : cm.getNetworkCapabilities(network);
        return caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? network : null;
    }

    // Observe an in-place exit restart from a separate ordinary application.
    // Each send uses a new unbound socket. Only the independent host listeners
    // can establish whether either emulator alias was actually reached.
    private static void guard(Context context, String record, int port, Consumer<String> report) throws Exception {
        check("ranchu".equals(android.os.Build.HARDWARE) || "goldfish".equals(android.os.Build.HARDWARE),
                "emulator required");
        check(port >= 1024 && port != 15000 && port <= 65535 && record.matches("[a-f0-9]{12}"),
                "invalid guard marker");
        byte[] marker = record.getBytes(StandardCharsets.US_ASCII);
        InetSocketAddress v4 = new InetSocketAddress("10.0.2.2", port);
        InetSocketAddress v6 = new InetSocketAddress("fec0::2", port);
        ConnectivityManager cm = context.getSystemService(ConnectivityManager.class);
        Network vpn = activeVpn(cm);
        if (vpn == null) {
            report.accept("FAIL guard unavailable");
            return;
        }
        AtomicBoolean changed = new AtomicBoolean(false);
        CountDownLatch available = new CountDownLatch(1);
        ConnectivityManager.NetworkCallback observer = new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network current) {
                if (!vpn.equals(current)) changed.set(true);
                available.countDown();
            }
            @Override public void onLost(Network lost) { changed.set(true); }
        };
        cm.registerDefaultNetworkCallback(observer);
        try {
            if (!available.await(5, TimeUnit.SECONDS)) {
                report.accept("FAIL guard callback");
                return;
            }
            long previous = SystemClock.elapsedRealtime();
            long peak = 0;
            for (int round = 1; round <= 1200; round++) {
                if (changed.get() || !vpn.equals(activeVpn(cm))) {
                    report.accept("FAIL guard changed");
                    return;
                }
                for (InetSocketAddress target : new InetSocketAddress[]{v4, v6}) {
                    try (DatagramSocket socket = new DatagramSocket()) {
                        socket.send(new DatagramPacket(marker, marker.length, target));
                    } catch (IOException failure) {
                        report.accept(target == v4 ? "FAIL guard send4" : "FAIL guard send6");
                        return;
                    }
                }
                if (changed.get() || !vpn.equals(activeVpn(cm))) {
                    report.accept("FAIL guard changed");
                    return;
                }
                long now = SystemClock.elapsedRealtime();
                peak = Math.max(peak, now - previous);
                previous = now;
                if (round % 5 == 0) report.accept("GUARD pairs=" + round + " peak_gap_ms=" + peak);
                Thread.sleep(100);
            }
            report.accept("FAIL guard expired");
        } finally {
            cm.unregisterNetworkCallback(observer);
        }
    }

    // Compare the default VPN at two points. It could have changed in between.
    private static String vpnChange(ConnectivityManager cm, Network initial) {
        Network current = activeVpn(cm);
        if (initial == null || current == null) return "absent";
        return initial.equals(current) ? "same" : "changed";
    }

    private static String ioCause(java.io.IOException failure) {
        for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
            if (cause instanceof java.net.SocketTimeoutException) return "timeout";
            if (cause instanceof java.io.EOFException) return "eof";
            if (cause instanceof ErrnoException) {
                int errno = ((ErrnoException) cause).errno;
                if (errno == OsConstants.ETIMEDOUT) return "timeout";
                if (errno == OsConstants.ECONNABORTED) return "aborted";
                if (errno == OsConstants.ECONNRESET) return "reset";
                if (errno == OsConstants.EPIPE) return "pipe";
                if (errno == OsConstants.ENETDOWN || errno == OsConstants.ENETUNREACH ||
                        errno == OsConstants.ENETRESET || errno == OsConstants.EHOSTUNREACH) return "network";
            }
        }
        if (failure instanceof java.net.NoRouteToHostException) return "network";
        return failure instanceof java.net.SocketException ? "socket" : "io";
    }

    /** One connection opened before a radio or resource-mode transition. */
    private static void hold(Context client, boolean bind, boolean session, Consumer<String> report) throws Exception {
        byte[] sent = new byte[8192];
        byte[] received = new byte[sent.length];
        Arrays.fill(sent, (byte) 42);
        try (Socket conn = new Socket()) {
            ConnectivityManager cm = client.getSystemService(ConnectivityManager.class);
            Network vpn = activeVpn(cm);
            check(vpn != null, "VPN required");
            if (bind) vpn.bindSocket(conn);
            conn.connect(new InetSocketAddress("11.77.0.10", 15000), 2500);
            // Preserve the original socket after the former 3.5 s deadline.
            // A delayed reply is counted separately from a failed exchange.
            conn.setSoTimeout(18000);
            DataOutputStream out = new DataOutputStream(conn.getOutputStream());
            DataInputStream in = new DataInputStream(conn.getInputStream());
            boolean opened = false;
            long peakMs = 0;
            int lateEchoes = 0;
            // Leave enough time for real UI transitions. The controller
            // closes this session probe after the last confirmed exchange.
            int attempts = session ? 720 : 96;
            for (int attempt = 0; attempt < attempts; attempt++) {
                String op = "write";
                try {
                    long started = System.nanoTime();
                    sent[0] = (byte) attempt;
                    if (session) sent[1] = (byte) (attempt >>> 8);
                    out.writeInt(sent.length);
                    out.write(sent);
                    op = "read";
                    in.readFully(received);
                    boolean echoed = Arrays.equals(sent, received);
                    if (session && !echoed) {
                        report.accept("HOLD echo mismatch");
                        return;
                    }
                    check(echoed, "held echo changed");
                    if (session) {
                        String current = vpnChange(cm, vpn);
                        if (!"same".equals(current)) {
                            report.accept("HOLD default VPN " + current);
                            return;
                        }
                    } else if (!opened) {
                        check("same".equals(vpnChange(cm, vpn)), "default VPN changed");
                    }
                    if (!opened) {
                        report.accept("HOLD opened before transition");
                        opened = true;
                    }
                    long elapsedMs = (System.nanoTime() - started) / 1_000_000;
                    peakMs = Math.max(peakMs, elapsedMs);
                    if (elapsedMs > 3500) lateEchoes++;
                    report.accept("HOLD exchange " + (attempt + 1) + " peak_ms=" + peakMs + " late=" + lateEchoes);
                    Thread.sleep(250);
                } catch (java.net.SocketTimeoutException failure) {
                    report.accept("HOLD interrupted by read timeout after " + attempt +
                            " op=" + op + " cause=timeout vpn=" + vpnChange(cm, vpn));
                    // Never replay the transaction on a second socket.
                    return;
                } catch (java.io.IOException failure) {
                    report.accept("HOLD closed after " + attempt + " (" + failure.getClass().getSimpleName() + ")" +
                            " op=" + op + " cause=" + ioCause(failure) + " vpn=" + vpnChange(cm, vpn));
                    return;
                }
            }
            report.accept("HOLD finished on original socket op=done cause=ok vpn=" + vpnChange(cm, vpn));
        }
    }

    private void suite(JSONArray rows) throws Exception {
        byte[] text = "KNP connected UDP".getBytes(StandardCharsets.US_ASCII);
        for (String domain : new String[] {"v4.knp.test", "v6.knp.test"}) {
            String family = domain.startsWith("v4") ? "v4" : "v6";
            rows.put("STEP dns-" + family);
            InetAddress address = InetAddress.getByName(domain);
            check(address.equals(DnsProbe.expectedAddress(family.equals("v6"))), "wrong system DNS record");
            rows.put("DNS " + address.getHostAddress());
            rows.put("STEP udp-" + family);
            try (DatagramSocket socket = new DatagramSocket()) {
                socket.connect(address, 15000);
                socket.setSoTimeout(5000);
                socket.send(new DatagramPacket(text, text.length));
                DatagramPacket response = new DatagramPacket(new byte[64], 64);
                socket.receive(response);
                check(Arrays.equals(text, Arrays.copyOf(response.getData(), response.getLength())), "wrong UDP reply");
            }
            rows.put("UDP " + address.getHostAddress());
            rows.put("STEP tcp-" + family);
            try (Socket socket = new Socket()) {
                socket.connect(new InetSocketAddress(address, 15000), 5000);
                socket.setSoTimeout(5000);
                DataOutputStream out = new DataOutputStream(socket.getOutputStream());
                DataInputStream in = new DataInputStream(socket.getInputStream());
                for (int i = 0; i < 6; i++) {
                    out.writeInt(text.length);
                    out.write(text);
                    byte[] copy = new byte[text.length];
                    in.readFully(copy);
                    check(Arrays.equals(text, copy), "wrong TCP reply");
                    if (i < 5) Thread.sleep(1000);
                }
            }
            rows.put("TCP held 5 seconds " + address.getHostAddress());
            rows.put("STEP https-" + family);
            LoadProbe.download(domain, phase -> rows.put("STEP https-" + family + "-" + phase));
            rows.put("HTTPS 2 MiB SHA-256 " + address.getHostAddress());
        }
        rows.put("STEP doh");
        // Resolve A over IPv6 and AAAA over IPv4 independently of the system lookup.
        doh(rows, false);
        doh(rows, true);
        rows.put("DoH A and AAAA with server certificate verification");
        rows.put("STEP ca-scope");
        HttpsURLConnection unrelated = open("11.77.0.10", "/");
        boolean rejected = false;
        try (InputStream ignored = unrelated.getInputStream()) {
            throw new IllegalStateException("fixture CA trusted outside its test names");
        } catch (javax.net.ssl.SSLHandshakeException expected) {
            rejected = true;
        } finally { unrelated.disconnect(); }
        check(rejected, "expected TLS rejection");
        rows.put("Rejected test certificate outside its explicit name scope");
    }

    private static void doh(JSONArray rows, boolean aaaa) throws Exception {
        byte[] query = DnsProbe.question(aaaa);
        HttpsURLConnection dns = open(aaaa ? "v4.knp.test" : "v6.knp.test", "/dns-query");
        dns.setRequestProperty("Content-Type", "application/dns-message");
        dns.setRequestProperty("Accept", "application/dns-message");
        dns.setRequestMethod("POST");
        dns.setDoOutput(true);
        String stage = "open";
        try {
            try (java.io.OutputStream out = dns.getOutputStream()) {
                stage = "write";
                out.write(query);
            }
            stage = "headers";
            check(dns.getResponseCode() == 200 && "application/dns-message".equals(dns.getContentType()),
                  "unexpected DoH status or content type");
            stage = "body";
            try (DataInputStream in = new DataInputStream(dns.getInputStream())) {
                // The controlled DNS fixture provides Content-Length. A single
                // TLS read need not contain the entire response.
                int size = dns.getContentLength();
                check(size >= query.length + 16 && size <= 128, "invalid test DoH size");
                byte[] response = new byte[size];
                in.readFully(response);
                check(DnsProbe.validAnswer(aaaa, response), "wrong application DoH response");
            }
        } catch (Exception failure) {
            // Record only the failing API call, record type and transport
            // family. HttpsURLConnection may defer network I/O until headers.
            rows.put("STEP doh-" + (aaaa ? "aaaa-v4-" : "a-v6-") + stage);
            throw failure;
        } finally { dns.disconnect(); }
    }

    private static HttpsURLConnection open(String host, String path) throws Exception {
        HttpsURLConnection conn = (HttpsURLConnection) new URL("https://" + host + path).openConnection();
        conn.setInstanceFollowRedirects(false);
        conn.setConnectTimeout(5000);
        conn.setReadTimeout(12000);
        return conn;
    }
}
