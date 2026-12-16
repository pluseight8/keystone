// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.io.File;
import java.io.IOException;
import java.net.NetworkInterface;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.concurrent.TimeUnit;

/** Same Java HTTPS reader in one Linux application namespace through exit loss. */
public final class PrivateRecovery {
    public static void main(String[] args) throws Exception {
        if (args.length != 2 || !(args[0].equals("v4") || args[0].equals("v6")))
            throw new IllegalArgumentException("expected address family and private directory");
        Path work = Path.of(args[1]);
        File partial = work.resolve("partial").toFile();
        NetworkInterface network = PrivateLoad.verifiedNetwork();
        String domain = args[0] + ".knp.test";
        String reason = RangeProbe.interrupt(partial, domain, () -> PrivateLoad.active(network), () -> {
            try { Files.createFile(work.resolve("prefix")); }
            catch (IOException e) { throw new IllegalStateException(e); }
        });
        Files.createFile(work.resolve("interrupted"));
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(45);
        while (!Files.isRegularFile(work.resolve("restarted"))) {
            if (System.nanoTime() > deadline) throw new AssertionError("exit not restarted");
            Thread.sleep(50);
        }
        if (!network.equals(PrivateLoad.verifiedNetwork())) throw new AssertionError("changed application interface");
        RangeProbe.finish(partial, domain, () -> PrivateLoad.active(network));
        Files.writeString(work.resolve("result"), "PASS resumed " + args[0] + " " + reason,
                StandardOpenOption.CREATE_NEW);
    }
}
