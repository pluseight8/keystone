// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.nio.file.Files;
import java.nio.file.Paths;
import java.net.InetAddress;
import java.util.Arrays;

/** Host test only. The answers come from the actual dual-stack exit fixture. */
public final class DnsProbeCheck {
    public static void main(String[] args) throws Exception {
        InetAddress d4 = DnsProbe.directAddress(false), d6 = DnsProbe.directAddress(true);
        InetAddress e4 = DnsProbe.expectedAddress(false), e6 = DnsProbe.expectedAddress(true);
        checkLookup("direct4", d4);
        checkLookup("direct6", d6);
        checkLookup("direct46", d6, d4);
        checkLookup("exit4", e4);
        checkLookup("exit6", e6);
        checkLookup("exit46", e4, e6);
        checkLookup("invalid");
        checkLookup("invalid", e4, e4);
        checkLookup("invalid", d6, d6);
        checkLookup("invalid", d4, e6);
        checkLookup("invalid", e4, d6);
        checkLookup("invalid", InetAddress.getByName("192.0.2.55"));
        try {
            DnsProbe.lookup("invalid");
            throw new AssertionError("unexpected lookup marker");
        } catch (IllegalArgumentException expected) {
            // Invalid markers must fail before resolution.
        }
        int changes = 0;
        for (boolean ipv6 : new boolean[]{false, true}) {
            String family = ipv6 ? "v6" : "v4";
            byte[] query = Files.readAllBytes(Paths.get(args[0], family + ".query"));
            byte[] answer = Files.readAllBytes(Paths.get(args[0], family + ".answer"));
            if (!Arrays.equals(query, DnsProbe.question(ipv6))
                    || !DnsProbe.validAnswer(ipv6, answer)
                    || DnsProbe.validAnswer(!ipv6, answer)
                    || DnsProbe.validAnswer(ipv6, Arrays.copyOf(answer, answer.length - 1))
                    || DnsProbe.validAnswer(ipv6, Arrays.copyOf(answer, answer.length + 1))) {
                throw new AssertionError("unexpected DNS result for " + family);
            }
            for (int i = 0; i < answer.length; i++) {
                for (int bit = 1; bit < 256; bit <<= 1) {
                    answer[i] ^= bit;
                    if (DnsProbe.validAnswer(ipv6, answer)) {
                        throw new AssertionError("accepted changed " + family + " answer at " + i);
                    }
                    answer[i] ^= bit;
                    changes++;
                }
            }
        }
        System.out.println("Verified both DNS records and rejected " + changes + " single-bit changes.");
    }

    private static void checkLookup(String expected, InetAddress... answers) throws Exception {
        if (!expected.equals(DnsProbe.lookupResult(answers))) throw new AssertionError("unexpected host result");
    }
}
