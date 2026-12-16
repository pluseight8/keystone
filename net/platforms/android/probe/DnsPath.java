// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import android.net.ConnectivityManager;
import android.net.DnsResolver;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.CancellationSignal;
import android.system.ErrnoException;
import android.system.OsConstants;
import java.net.InetAddress;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** System resolver on the default network of the independent application UID. */
final class DnsPath {
    private DnsPath() {}

    static String link(ConnectivityManager cm, Network initial) {
        if (initial == null) {
            if (cm.getActiveNetwork() != null) throw new IllegalStateException();
            return "none";
        }
        NetworkCapabilities caps = cm.getNetworkCapabilities(initial);
        if (caps == null || !initial.equals(cm.getActiveNetwork())) throw new IllegalStateException();
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return "vpn";
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)) return "wifi";
        throw new IllegalStateException();
    }

    static String resolve(String record, boolean v6) throws Exception {
        if (!("ranchu".equals(android.os.Build.HARDWARE) || "goldfish".equals(android.os.Build.HARDWARE))
                || !record.matches("[a-f0-9]{12}")) throw new IllegalArgumentException();
        String name = "ks-" + record + (v6 ? ".v6.knp.test." : ".v4.knp.test.");
        int flags = DnsResolver.FLAG_NO_CACHE_LOOKUP | DnsResolver.FLAG_NO_CACHE_STORE | DnsResolver.FLAG_NO_RETRY;
        InetAddress direct = InetAddress.getByName(v6 ? "2001:db8::76" : "192.0.2.76");
        InetAddress exit = DnsProbe.expectedAddress(v6);
        CountDownLatch completed = new CountDownLatch(1);
        CancellationSignal cancel = new CancellationSignal();
        String[] result = {"invalid"};
        // null deliberately selects Android's default DNS network. Do not bind
        // to the physical network, even when checking a stopped gateway.
        DnsResolver.getInstance().query(null, name, v6 ? DnsResolver.TYPE_AAAA : DnsResolver.TYPE_A,
                flags, Runnable::run, cancel, new DnsResolver.Callback<List<InetAddress>>() {
                    @Override public void onAnswer(List<InetAddress> answers, int code) {
                        if (code == 0 && answers.size() == 1) {
                            if (direct.equals(answers.get(0))) result[0] = "direct";
                            if (exit.equals(answers.get(0))) result[0] = "exit";
                        }
                        completed.countDown();
                    }

                    @Override public void onError(DnsResolver.DnsException error) {
                        if (error.code == DnsResolver.ERROR_SYSTEM && error.getCause() instanceof ErrnoException) {
                            int errno = ((ErrnoException) error.getCause()).errno;
                            if (errno == OsConstants.ETIMEDOUT) result[0] = "timeout";
                            if (errno == OsConstants.ENETUNREACH || errno == OsConstants.EHOSTUNREACH ||
                                    errno == OsConstants.ENONET)
                                result[0] = "unreachable";
                            if (errno == OsConstants.EPERM || errno == OsConstants.EACCES) result[0] = "denied";
                        }
                        completed.countDown();
                    }
                });
        if (!completed.await(25, TimeUnit.SECONDS)) {
            cancel.cancel();
            throw new IllegalStateException();
        }
        return result[0];
    }
}
