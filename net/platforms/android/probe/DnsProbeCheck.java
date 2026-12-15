// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Arrays;

/** Host test only. The answers come from the actual dual-stack exit fixture. */
public final class DnsProbeCheck {
    public static void main(String[] args) throws Exception {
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
}
