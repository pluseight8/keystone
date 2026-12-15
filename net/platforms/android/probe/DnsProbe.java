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
