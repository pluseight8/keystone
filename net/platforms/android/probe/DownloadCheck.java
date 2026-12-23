// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLServerSocket;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.TrustManagerFactory;

/** Host test only. The probe APK does not include this class or the test key. */
final class DownloadCheck {
    private static final int SIZE = 2 * 1024 * 1024;

    private static void serve(SSLServerSocket listener, String test) throws Exception {
        try (SSLSocket socket = (SSLSocket) listener.accept()) {
            socket.setSoTimeout(10_000);
            BufferedReader reader = new BufferedReader(new InputStreamReader(
                    socket.getInputStream(), StandardCharsets.US_ASCII));
            if (!"GET /bulk HTTP/1.1".equals(reader.readLine())) throw new AssertionError("Unexpected request");
            while (!reader.readLine().isEmpty()) { /* consume request headers */ }
            OutputStream out = socket.getOutputStream();
            if (test.equals("open")) {
                out.write("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                        .getBytes(StandardCharsets.US_ASCII));
                return;
            }
            int size = switch (test) {
                case "short" -> SIZE - 1;
                case "extra" -> SIZE + 1;
                default -> SIZE;
            };
            byte[] entity = new byte[size];
            for (int i = 0; i < size; i++) entity[i] = (byte) i;
            if (test.equals("digest")) entity[0] ^= 1;
            // For the EOF test send every correct byte but omit the terminating chunk.
            boolean chunked = test.equals("eof");
            String framing = chunked ? "Transfer-Encoding: chunked" : "Content-Length: " + size;
            out.write(("HTTP/1.1 200 OK\r\nConnection: close\r\n" + framing + "\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            if (chunked) out.write((Integer.toHexString(size) + "\r\n").getBytes(StandardCharsets.US_ASCII));
            if (!test.equals("first")) out.write(entity, 0, test.equals("body") ? 8192 : size);
            if (chunked) out.write("\r\n".getBytes(StandardCharsets.US_ASCII));
            out.flush();
            if (chunked || test.equals("first") || test.equals("body")) Thread.sleep(16_000);
        }
    }

    private static void exercise(SSLContext context, String test) throws Exception {
        try (SSLServerSocket listener = (SSLServerSocket) context.getServerSocketFactory()
                .createServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(10_000);
            FutureTask<Void> response = new FutureTask<>(() -> {
                serve(listener, test);
                return null;
            });
            new Thread(response, "loopback-" + test).start();
            List<String> stages = new ArrayList<>();
            Exception failure = null;
            long start = System.nanoTime();
            try {
                LoadProbe.download("127.0.0.1:" + listener.getLocalPort(), stages::add);
            } catch (Exception e) {
                failure = e;
            }
            long elapsed = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            response.get(30, TimeUnit.SECONDS);
            String stage = switch (test) {
                case "short", "extra" -> "length";
                default -> test;
            };
            boolean correct = switch (test) {
                case "pass" -> failure == null && stages.isEmpty();
                case "open" -> failure instanceof java.io.FileNotFoundException;
                case "short", "extra", "digest" -> failure instanceof IllegalStateException;
                default -> failure instanceof SocketTimeoutException && elapsed >= 11_950;
            };
            if (!correct || (!test.equals("pass") && !stages.equals(List.of(stage)))) {
                throw new AssertionError("Incorrect download result for " + test + " at " + stages, failure);
            }
            System.out.println("Verified HTTPS " + test);
        }
    }

    public static void main(String[] args) throws Exception {
        char[] pass = System.getenv("PROBE_STORE_PASS").toCharArray();
        KeyStore store = KeyStore.getInstance(new File("probe.p12"), pass);
        KeyManagerFactory keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm());
        keys.init(store, pass);
        TrustManagerFactory trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        trust.init(store);
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(keys.getKeyManagers(), trust.getTrustManagers(), null);
        // Limit trust to the ephemeral loopback certificate in this process.
        // Keep the platform hostname verifier and system trust store unchanged.
        HttpsURLConnection.setDefaultSSLSocketFactory(context.getSocketFactory());
        for (String test : List.of("pass", "open", "short", "extra", "digest", "first", "body", "eof")) {
            exercise(context, test);
        }
    }
}
