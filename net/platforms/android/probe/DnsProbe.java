// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.net.InetAddress;
import java.net.UnknownHostException;
import java.util.Arrays;

/** Exact wire checks for the private fixture's two deterministic DNS records. */
final class DnsProbe {
    private DnsProbe() {}

    static InetAddress expectedAddress(boolean ipv6) throws UnknownHostException {
        // Numeric literals only. Do not ask the resolver for the expected answer.
        return InetAddress.getByName(ipv6 ? "2001:4860:fe::10" : "11.77.0.10");
    }

    static InetAddress directAddress(boolean ipv6) throws UnknownHostException {
        return InetAddress.getByName(ipv6 ? "2001:db8::76" : "192.0.2.76");
    }

    /** A fresh name for the ordinary application lookup, distinct from the two typed DNS queries. */
    static String lookup(String record) throws UnknownHostException {
        if (!record.matches("[a-f0-9]{12}")) throw new IllegalArgumentException();
        InetAddress[] answers;
        try {
            answers = InetAddress.getAllByName("ks-" + record + ".app.knp.test.");
        } catch (UnknownHostException unavailable) {
            return "unresolved";
        }
        return lookupResult(answers);
    }

    static String lookupResult(InetAddress[] answers) throws UnknownHostException {
        // Android may choose one family or both. Neither mixed paths nor
        // duplicate, empty or unrelated answer sets establish a valid path.
        String path = null;
        boolean v4 = false;
        boolean v6 = false;
        for (InetAddress answer : answers) {
            boolean ipv6 = answer.getAddress().length == 16;
            if (ipv6 ? v6 : v4) return "invalid";
            String source;
            if (answer.equals(directAddress(ipv6))) source = "direct";
            else if (answer.equals(expectedAddress(ipv6))) source = "exit";
            else return "invalid";
            if (path != null && !path.equals(source)) return "invalid";
            path = source;
            if (ipv6) v6 = true;
            else v4 = true;
        }
        return path == null ? "invalid" : path + (v4 ? "4" : "") + (v6 ? "6" : "");
    }

    static byte[] question(boolean ipv6) {
        return new byte[] {0, (byte) (ipv6 ? 8 : 7), 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
            2, 'v', (byte) (ipv6 ? '6' : '4'), 3, 'k', 'n', 'p', 4, 't', 'e', 's', 't', 0,
            0, (byte) (ipv6 ? 28 : 1), 0, 1};
    }

    static boolean validAnswer(boolean ipv6, byte[] response) throws UnknownHostException {
        byte[] query = question(ipv6);
        byte[] address = expectedAddress(ipv6).getAddress();
        // QR, RD, RA, NOERROR and exactly one answer to the original question.
        query[2] = (byte) 0x81;
        query[3] = (byte) 0x80;
        query[7] = 1;
        byte[] record = {(byte) 0xc0, 12, 0, (byte) (ipv6 ? 28 : 1), 0, 1,
                         0, 0, 0, 0, 0, (byte) address.length};
        byte[] expected = Arrays.copyOf(query, query.length + record.length + address.length);
        System.arraycopy(record, 0, expected, query.length, record.length);
        System.arraycopy(address, 0, expected, query.length + record.length, address.length);
        return Arrays.equals(response, expected);
    }
}
