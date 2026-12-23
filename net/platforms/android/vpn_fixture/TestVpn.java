// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.testvpn;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Intent;
import android.net.VpnService;
import android.os.ParcelFileDescriptor;
import android.system.Os;
import android.util.Log;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;

/** A single application, IPv4 route and TCP endpoint in an offline emulator. */
public final class TestVpn extends VpnService {
    private static final int MTU = 1280;
    private volatile DatagramSocket transport;
    private ParcelFileDescriptor tun;

    private static int u16(byte[] p, int i) {
        return ((p[i] & 255) << 8) | (p[i + 1] & 255);
    }

    private boolean discovery;

    private boolean allowed(byte[] p, int size, boolean outbound) {
        if (discovery && size == 140 && p[0] == 0x45 && p[9] == 17 && u16(p, 2) == size
                && (u16(p, 6) & 0x3fff) == 0 && p[12] == 10 && p[13] == 77 && p[14] == 42
                && p[15] == (outbound ? 1 : 2) && u16(p, 16) == 0xefff && u16(p, 18) == 0x4b4e
                && u16(p, 20) == 45718 && u16(p, 22) == 45718) return true;
        return size >= 40 && size <= MTU && p[0] == 0x45 && u16(p, 2) == size
                && (u16(p, 6) & 0x3fff) == 0 && p[9] == 6
                && p[12] == 10 && p[13] == 77 && p[14] == 42 && p[15] == (outbound ? 1 : 2)
                && p[16] == 10 && p[17] == 77 && p[18] == 42 && p[19] == (outbound ? 2 : 1)
                && (u16(p, outbound ? 22 : 20) == 45718 || (discovery && u16(p, outbound ? 20 : 22) == 45718));
    }

    private void pump(boolean outbound) {
        byte[] buffer = new byte[MTU + 1];
        DatagramPacket packet = new DatagramPacket(buffer, buffer.length);
        try {
            while (!transport.isClosed()) {
                if (outbound) {
                    int n = Os.read(tun.getFileDescriptor(), buffer, 0, buffer.length);
                    if (n <= 0) break;
                    if (!allowed(buffer, n, true)) continue;
                    packet.setLength(n);
                    transport.send(packet);
                } else {
                    packet.setLength(buffer.length);
                    transport.receive(packet);
                    int n = packet.getLength();
                    if (allowed(buffer, n, false) && Os.write(tun.getFileDescriptor(), buffer, 0, n) != n)
                        break;
                }
            }
        } catch (Exception ignored) {
            Log.i("KNPTestVPN", "pump ended " + ignored.getClass().getSimpleName());
        } finally {
            stopSelf();
        }
    }

    private void connect() {
        // Only Keystone is in the VPN. The transport is a separate application UID.
        try (DatagramSocket socket = new DatagramSocket()) {
            transport = socket;
            if (!tun.getFileDescriptor().valid()) return;
            socket.connect(InetAddress.getByName("10.0.2.2"), 45719);
            new Thread(() -> pump(true)).start();
            pump(false);
        } catch (Exception error) {
            Log.i("KNPTestVPN", "connect failed " + error.getClass().getSimpleName());
            stopSelf();
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        Log.i("KNPTestVPN", "starting");
        if (!Consent.fixture() || prepare(this) != null) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (tun != null) return START_NOT_STICKY;
        String channel = "fixture";
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(channel, "Isolated VPN test", NotificationManager.IMPORTANCE_LOW));
        startForeground(1, new Notification.Builder(this, channel)
                .setSmallIcon(android.R.drawable.stat_sys_warning)
                .setContentTitle("Isolated VPN test").build());
        try {
            discovery = intent.getBooleanExtra("discovery", false);
            Builder builder = new Builder().setSession("KNP test fixture").setMtu(MTU).setBlocking(true)
                    .addAllowedApplication("org.keystone.net")
                    .addAddress("10.77.42.1", discovery ? 24 : 32).addRoute("10.77.42.2", 32);
            if (discovery) builder.addRoute("239.255.75.78", 32);
            tun = builder.establish();
            if (tun == null) throw new IOException("VPN permission required");
            Log.i("KNPTestVPN", "established");
            new Thread(this::connect).start();
        } catch (Exception ignored) {
            Log.i("KNPTestVPN", "start failed " + ignored.getClass().getSimpleName());
            stopSelf();
        }
        return START_NOT_STICKY;
    }

    @Override public void onDestroy() {
        if (transport != null) transport.close();
        if (tun != null) {
            try { tun.close(); } catch (IOException ignored) {}
        }
        super.onDestroy();
    }
}
