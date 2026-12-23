// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.io.DataInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.nio.ByteBuffer;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import javax.net.ssl.HttpsURLConnection;

/** Ordinary sockets and HTTPS transfers. All elapsed times are monotonic nanoseconds. */
final class LoadProbe {
    private static final String BULK_SHA = "91d3beb88a9b2f778a6c44a1c53b63d3c79931845a9aef84b3fb414610bd1938";

    private static void check(boolean value, String reason) {
        if (!value) throw new IllegalStateException(reason);
    }

    private static final class Window {
        final CountDownLatch started = new CountDownLatch(1);
        volatile long first, last, receipt;
        String phase = "open";
    }

    static void download(String domain, Consumer<String> failure) throws Exception {
        Window window = new Window();
        try {
            download(domain, window);
        } catch (Exception e) {
            // getInputStream() includes the connection and response headers.
            // Keep exception messages, URLs and network data out of the log.
            failure.accept(window.phase);
            throw e;
        }
    }

    private static void download(String domain, Window window) throws Exception {
        HttpsURLConnection file = (HttpsURLConnection) new URL("https://" + domain + "/bulk").openConnection();
        file.setConnectTimeout(5000);
        file.setReadTimeout(12000);
        file.setInstanceFollowRedirects(false);
        file.setUseCaches(false);
        try (InputStream source = file.getInputStream()) {
            window.phase = "first";
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            byte[] buffer = new byte[8192];
            int read;
            long total = 0;
            while ((read = source.read(buffer)) != -1) {
                if (read == 0) continue;
                if (total == 0) {
                    window.first = System.nanoTime();
                    window.started.countDown();
                    window.phase = "body";
                }
                total += read;
                if (total == 2097152) {
                    window.last = System.nanoTime();
                    window.phase = "eof";
                }
                if (total > 2097152) {
                    window.phase = "length";
                    throw new IllegalStateException("oversized HTTPS response");
                }
                hash.update(buffer, 0, read);
            }
            window.phase = "length";
            check(total == 2097152, "wrong file size");
            window.phase = "digest";
            StringBuilder hex = new StringBuilder();
            for (byte b : hash.digest()) hex.append(String.format("%02x", b & 255));
            check(BULK_SHA.equals(hex.toString()), "wrong HTTPS SHA-256");
            window.phase = "close";
        } finally { file.disconnect(); }
    }

    private static void upload(String domain, Window window) throws Exception {
        // Use a fresh block per request. Compute the expected response before
        // measuring so local hashing cannot inflate the write window.
        byte[] block = new byte[8192];
        new SecureRandom().nextBytes(block);
        int count = 2097152 / block.length;
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        for (int i = 0; i < count; ++i) digest.update(block);
        byte[] expected = digest.digest();
        HttpsURLConnection file = (HttpsURLConnection) new URL("https://" + domain + "/upload").openConnection();
        file.setConnectTimeout(5000);
        file.setReadTimeout(12000);
        file.setInstanceFollowRedirects(false);
        file.setUseCaches(false);
        file.setRequestMethod("POST");
        file.setDoOutput(true);
        file.setRequestProperty("Content-Type", "application/octet-stream");
        file.setFixedLengthStreamingMode(count * block.length);
        try {
            try (OutputStream target = file.getOutputStream()) {
                target.write(block);
                target.flush();
                // Measure client writes only. Exclude setup and the potentially
                // long wait for buffered data and the server acknowledgement.
                window.first = System.nanoTime();
                window.started.countDown();
                for (int i = 1; i < count; ++i) target.write(block);
                target.flush();
                window.last = System.nanoTime();
            }
            check(file.getResponseCode() == 200 && "application/octet-stream".equals(file.getContentType())
                    && file.getContentLength() == expected.length, "wrong upload receipt header");
            byte[] receipt = new byte[expected.length];
            try (DataInputStream source = new DataInputStream(file.getInputStream())) {
                source.readFully(receipt);
                check(source.read() == -1 && MessageDigest.isEqual(expected, receipt), "wrong upload receipt");
                window.receipt = System.nanoTime();
            }
        } finally { file.disconnect(); }
    }

    // Send a length-prefixed, numbered packet in one write. Use the same
    // ordinary socket for the reference and concurrent HTTPS measurements.
    private static long[] echo(Socket conn, int sequence) throws Exception {
        byte[] sent = ByteBuffer.allocate(68).putInt(64).putInt(sequence).array();
        byte[] received = new byte[64];
        DataInputStream input = new DataInputStream(conn.getInputStream());
        java.io.OutputStream output = conn.getOutputStream();
        long start = System.nanoTime();
        output.write(sent);
        input.readFully(received);
        long finish = System.nanoTime();
        check(Arrays.equals(received, Arrays.copyOfRange(sent, 4, sent.length)), "wrong timed echo");
        return new long[] {start, finish};
    }

    static List<Object> measure(String domain, int addressBytes, BooleanSupplier sameNetwork) throws Exception {
        return measure(domain, addressBytes, sameNetwork, false);
    }

    static List<Object> measure(String domain, int addressBytes, BooleanSupplier sameNetwork,
                                boolean uploading) throws Exception {
        check(sameNetwork.getAsBoolean(), "network missing before transfer");
        InetAddress address = InetAddress.getByName(domain);
        check(address.getAddress().length == addressBytes, "wrong load family");
        List<Long> idle = new ArrayList<>();
        List<List<Object>> loads = new ArrayList<>();
        int next = 0, completed = 0;
        try (Socket conn = new Socket()) {
            conn.setTcpNoDelay(true);
            conn.connect(new InetSocketAddress(address, 15000), 5000);
            conn.setSoTimeout(5000);
            for (int i = 0; i < 24; ++i) {
                long[] sample = echo(conn, next++);
                idle.add(sample[1] - sample[0]);
            }
            for (int run = 0; completed < 24 && run < 8; ++run) {
                Window window = new Window();
                FutureTask<Void> transfer = new FutureTask<>(() -> {
                    try {
                        if (uploading) upload(domain, window);
                        else download(domain, window);
                    }
                    finally { window.started.countDown(); }
                    return null;
                });
                new Thread(transfer).start();
                try {
                    check(window.started.await(20, TimeUnit.SECONDS), "no HTTPS response");
                    List<List<Long>> attempts = new ArrayList<>();
                    while (attempts.size() < 24 - completed && !transfer.isDone() && window.last == 0) {
                        long[] sample = echo(conn, next++);
                        attempts.add(Arrays.asList(sample[0] - window.first, sample[1] - window.first));
                    }
                    transfer.get(45, TimeUnit.SECONDS);
                    long duration = window.last - window.first;
                    check(duration > 0, "empty HTTPS measurement");
                    // Retain even the exchange crossing the final byte. It
                    // is reported separately from the concurrent percentiles.
                    for (List<Long> sample : attempts) {
                        if (sample.get(1) <= duration) completed++;
                    }
                    if (uploading) {
                        check(window.receipt > window.last, "missing upload receipt timing");
                        loads.add(Arrays.asList(duration, attempts, window.receipt - window.first));
                    } else {
                        loads.add(Arrays.asList(duration, attempts));
                    }
                    check(sameNetwork.getAsBoolean(), "network changed during transfer");
                } finally { transfer.cancel(true); }
            }
        }
        check(completed == 24, "insufficient overlapping samples");
        return Arrays.asList(idle, loads);
    }
}
