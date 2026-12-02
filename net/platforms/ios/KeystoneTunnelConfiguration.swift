import Foundation
import NetworkExtension

// Called by the containing app after the user chooses the peer and host route.
// The underlay profile uses a numeric IPv4 endpoint. Obtain the device's pairing pin with
// KeystoneDeviceIdentity.publicNodeID(), then authorize it on the target peer.
enum KeystoneTunnelConfiguration {
    enum Failure: Error { case duplicateProfiles, incompleteIPv6Pair }

    static func save(
        providerBundleID: String, peerID: String, peerTCP: String, localIP: String, remoteIP: String,
        localIPv6: String = "", remoteIPv6: String = "",
        completion: @escaping (Result<NETunnelProviderManager, Error>) -> Void
    ) {
        guard localIPv6.isEmpty == remoteIPv6.isEmpty else {
            completion(.failure(Failure.incompleteIPv6Pair))
            return
        }
        var settings = [
            "peer_id": peerID, "peer_tcp": peerTCP, "local_ip": localIP, "remote_ip": remoteIP
        ]
        if !localIPv6.isEmpty {
            settings["local_ipv6"] = localIPv6
            settings["remote_ipv6"] = remoteIPv6
        }
        NETunnelProviderManager.loadAllFromPreferences { managers, error in
            if let error = error { completion(.failure(error)); return }
            let matches = (managers ?? []).filter {
                ($0.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier == providerBundleID
            }
            guard matches.count <= 1 else { completion(.failure(Failure.duplicateProfiles)); return }
            let manager = matches.first ?? NETunnelProviderManager()
            let proto = NETunnelProviderProtocol()
            proto.providerBundleIdentifier = providerBundleID
            proto.serverAddress = peerTCP
            proto.includeAllNetworks = false
            proto.providerConfiguration = settings
            manager.localizedDescription = "Keystone peer " + remoteIP
            manager.protocolConfiguration = proto
            manager.isOnDemandEnabled = false
            manager.isEnabled = true
            manager.saveToPreferences { error in
                if let error = error { completion(.failure(error)); return }
                manager.loadFromPreferences { error in
                    if let error = error { completion(.failure(error)) }
                    else { completion(.success(manager)) }
                }
            }
        }
    }
}
