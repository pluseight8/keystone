// SPDX-License-Identifier: Apache-2.0 OR MIT
package lab.keystone;

import org.keystone.net.Bridge;

// Compile against the real Kotlin Bridge. The VM must load it from the APK.
public final class AndroidBridgeCheck {
    static void verify(boolean value) {
        if (!value) throw new AssertionError("unexpected Android bridge result");
    }

    public static void main(String[] args) {
        System.out.println("KNP_ART_ENTER");
        Bridge bridge = Bridge.INSTANCE;
        byte[] vector = new byte[32];
        for (int i = 0; i < vector.length; i++) vector[i] = (byte) i;
        String node = "2babf69cb7a38ac2f49f72f90655cc8313d9d70ac80d18940e8d10c86aeb7b3e";
        verify(node.equals(bridge.identity(vector)));
        verify(bridge.identity(new byte[31]) == null);
        verify(bridge.identity(new byte[33]) == null);
        verify(bridge.invitation(new byte[0], node) == null);
        verify("Stopped".equals(bridge.status(0L)));
        verify("".equals(bridge.details(0L)));
        verify(bridge.localNeighbors() == -1);
        // Refuse an invalid seed, a connection to self and a missing TUN. All must
        // return before any network, service callback or file operation.
        verify(bridge.joinLocal(new byte[31], "") == -1);
        verify(bridge.joinVpnPeer(vector, node, "192.0.2.1:443", new Object()) == -1);
        verify(bridge.start(-1, vector, "", "", null) == -1);
        bridge.underlay("{}", 1L);
        bridge.leaveLocal();
        bridge.stop();
        verify(node.equals(bridge.identity(vector)));
        verify(bridge.localNeighbors() == -1 && "Stopped".equals(bridge.status(0L)));
        System.out.println("KNP_ART_JNI_OK METHODS=11");
    }
}
