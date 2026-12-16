// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.InetSocketAddress;
import java.io.DataOutputStream;
import java.net.Socket;
import java.net.SocketException;
import java.util.Collections;
import java.util.concurrent.TimeUnit;

/** Linux runner for the exact Java workload used by the Android probe. */
public final class PrivateLoad {
    private static final String V4 = "11.77.0.10";
    private static final String V6 = "2001:4860:fe::10";

    static boolean active(NetworkInterface expected) {
        try {
            NetworkInterface current = NetworkInterface.getByIndex(expected.getIndex());
            return current != null && current.equals(expected) && current.isUp();
        } catch (SocketException e) { return false; }
    }

    private static void ready(String target) throws Exception {
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
        do {
            try (Socket sock = new Socket()) {
                sock.connect(new InetSocketAddress(target, 15000), 2000);
                sock.setSoTimeout(2000);
                DataOutputStream wire = new DataOutputStream(sock.getOutputStream());
                wire.writeInt(1);
                wire.write(12);
                if (sock.getInputStream().read() != 12) throw new AssertionError("wrong ready marker");
                return;
            } catch (java.io.IOException e) { Thread.sleep(200); }
        } while (System.nanoTime() < until);
        throw new AssertionError("no initial echo");
    }

    static NetworkInterface verifiedNetwork() throws Exception {
        NetworkInterface expected = NetworkInterface.getByName("ks0");
        if (expected == null || !active(expected)) throw new AssertionError("missing interface");
        for (NetworkInterface link : Collections.list(NetworkInterface.getNetworkInterfaces())) {
            if (!link.equals(expected) && !link.isLoopback()) throw new AssertionError("unexpected network");
        }
        if (!expected.equals(NetworkInterface.getByInetAddress(InetAddress.getByName("10.77.0.2"))) ||
                !expected.equals(NetworkInterface.getByInetAddress(InetAddress.getByName("fd42:77::2"))))
            throw new AssertionError("expected the private tunnel addresses");
        ready(V4);
        ready(V6);
        if (!InetAddress.getByName("v4.knp.test").equals(InetAddress.getByName(V4)) ||
            !InetAddress.getByName("v6.knp.test").equals(InetAddress.getByName(V6)))
            throw new AssertionError("wrong test host");
        return expected;
    }

    public static void main(String[] args) throws Exception {
        boolean upload = args.length == 1 && args[0].equals("--upload");
        if (args.length != 0 && !upload) throw new IllegalArgumentException("unknown workload");
        NetworkInterface expected = verifiedNetwork();
        String tag = upload ? "UPLOAD " : "LATENCY ";
        System.out.println(tag + "v4 " + LoadProbe.measure("v4.knp.test", 4, () -> active(expected), upload));
        System.out.println(tag + "v6 " + LoadProbe.measure("v6.knp.test", 16, () -> active(expected), upload));
        System.out.println(upload ? "PASS upload" : "PASS load");
    }
}
