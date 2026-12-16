// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net.probe;

import java.io.EOFException;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.security.MessageDigest;
import java.util.function.BooleanSupplier;
import javax.net.ssl.HttpsURLConnection;

/** Real interrupted HTTPS response, then a conditional byte range in a fresh process. */
final class RangeProbe {
    private static final int PREFIX = 524288;
    private static final int TOTAL = 2097152;
    private static final String FIRST_SHA = "32282307041a5d59732b23c2741fcaf9cd5aa04e57168696e7d8029be05e37f5";
    private static final String FILE_SHA = "a092a54b01266475db8f0600bbf5be2a697c96764ef1f1e266b076b18d703421";
    private static final String TAG = "\"" + FILE_SHA + "\"";

    private static void check(boolean valid) {
        if (!valid) throw new IllegalStateException("Invalid interrupted HTTPS transfer");
    }

    private static HttpsURLConnection open(String domain, boolean resume) throws Exception {
        HttpsURLConnection request = (HttpsURLConnection) new URL("https://" + domain + "/mobile-file").openConnection();
        request.setUseCaches(false);
        request.setInstanceFollowRedirects(false);
        request.setRequestProperty("Accept-Encoding", "identity");
        request.setConnectTimeout(5000);
        request.setReadTimeout(18000);
        if (resume) {
            request.setRequestProperty("Range", "bytes=" + PREFIX + "-");
            request.setRequestProperty("If-Match", TAG);
        }
        return request;
    }

    private static void headers(HttpsURLConnection request, boolean resume) throws Exception {
        check(request.getResponseCode() == (resume ? 206 : 200));
        check(TAG.equals(request.getHeaderField("ETag"))
                && "application/octet-stream".equals(request.getContentType())
                && request.getContentEncoding() == null
                && request.getContentLength() == (resume ? TOTAL - PREFIX : TOTAL));
        String range = request.getHeaderField("Content-Range");
        check(resume ? ("bytes " + PREFIX + "-" + (TOTAL - 1) + "/" + TOTAL).equals(range) : range == null);
    }

    private static String digest(MessageDigest hash) {
        StringBuilder hex = new StringBuilder();
        for (byte b : hash.digest()) hex.append(String.format("%02x", b & 255));
        return hex.toString();
    }

    private static byte[] prefix(InputStream source) throws Exception {
        byte[] bytes = new byte[PREFIX];
        for (int offset = 0; offset < PREFIX;) {
            int n = source.read(bytes, offset, PREFIX - offset);
            check(n > 0);
            offset += n;
        }
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        sha.update(bytes);
        check(FIRST_SHA.equals(digest(sha)));
        return bytes;
    }

    static String interrupt(File partial, String domain, BooleanSupplier vpn, Runnable checkpoint) throws Exception {
        check(vpn.getAsBoolean() && partial.createNewFile());
        HttpsURLConnection request = open(domain, false);
        try {
            headers(request, false);
            try (InputStream source = request.getInputStream()) {
                byte[] bytes = prefix(source);
                try (FileOutputStream output = new FileOutputStream(partial)) {
                    output.write(bytes);
                    output.getFD().sync();
                }
                check(vpn.getAsBoolean());
                checkpoint.run();
                String cause;
                try {
                    check(source.read() == -1);
                    cause = "eof";
                } catch (EOFException eof) {
                    cause = "eof";
                } catch (SocketTimeoutException timeout) {
                    cause = "timeout";
                } catch (SocketException closed) {
                    cause = "socket";
                }
                check(vpn.getAsBoolean());
                return cause;
            }
        } finally { request.disconnect(); }
    }

    static void finish(File partial, String domain, BooleanSupplier vpn) throws Exception {
        check(vpn.getAsBoolean() && partial.length() == PREFIX);
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        try (InputStream file = new FileInputStream(partial)) {
            sha.update(prefix(file));
            check(file.read() == -1);
        }
        HttpsURLConnection request = open(domain, true);
        try {
            headers(request, true);
            try (InputStream source = request.getInputStream()) {
                int total = PREFIX;
                byte[] buffer = new byte[8192];
                for (int n; (n = source.read(buffer)) != -1;) {
                    check(n > 0 && total <= TOTAL - n);
                    total += n;
                    sha.update(buffer, 0, n);
                }
                check(total == TOTAL && FILE_SHA.equals(digest(sha)) && vpn.getAsBoolean());
            }
        } finally { request.disconnect(); }
        check(partial.delete());
    }
}
