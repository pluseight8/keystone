import Darwin
import Foundation
import NetworkExtension

// One blocking native reader and at most one outstanding outbound packet batch.
// Lifecycle and packetFlow calls use the provider's serial queue. I/O completion
// releases its group references before the native handle can be freed.
private final class PacketChannel {
    let handle: KeystoneHandleV2
    let readers = DispatchQueue(label: "org.keystone.net.receive")
    let writers = DispatchQueue(label: "org.keystone.net.send")
    let io = DispatchGroup()

    init(profile: PeerProfile) throws {
        let result = try KeystoneDeviceIdentity.withSeed { seed, length in
            profile.configJSON.withUnsafeBytes { bytes in
                ks_v2_ip_connect(seed, length, bytes.bindMemory(to: UInt8.self).baseAddress, bytes.count)
            }
        }
        guard result != 0 else { throw TunnelError.peerUnavailable }
        self.handle = result
    }

    func stop(on queue: DispatchQueue, completion: @escaping () -> Void) {
        ks_v2_ip_interrupt(handle)
        io.notify(queue: queue) { [self] in
            ks_v2_node_stop(handle)
            completion()
        }
    }
}

final class KeystonePacketTunnelProvider: NEPacketTunnelProvider {
    private let state = DispatchQueue(label: "org.keystone.net.lifecycle")
    private lazy var session = PacketSession<PacketChannel> { [queue = self.state] channel, done in
        channel.stop(on: queue, completion: done)
    }
    private var startCompletion: ((Error?) -> Void)?

    private func packetFailure(_ channel: PacketChannel) {
        session.finish(channel) {
            self.cancelTunnelWithError(TunnelError.packetFlow)
        }
    }

    override func startTunnel(options: [String: NSObject]?, completionHandler: @escaping (Error?) -> Void) {
        state.async {
            guard self.session.canStart else {
                completionHandler(TunnelError.profile)
                return
            }
            do {
                let profile = try PeerProfile(self.protocolConfiguration)
                let channel = try PacketChannel(profile: profile)
                self.session.begin(channel)
                self.startCompletion = completionHandler
                self.setTunnelNetworkSettings(profile.networkSettings()) { error in
                    self.state.async {
                        guard self.session.active === channel, let complete = self.startCompletion else { return }
                        self.startCompletion = nil
                        if let error = error {
                            self.session.finish(channel) { complete(error) }
                            return
                        }
                        self.receive(channel)
                        self.readBatch(channel)
                        complete(nil)
                    }
                }
            } catch {
                completionHandler(error)
            }
        }
    }

    private static func family(of packet: Data) -> Int32? {
        guard let first = packet.first else { return nil }
        switch first >> 4 {
        case 4: return AF_INET
        case 6: return AF_INET6
        default: return nil
        }
    }

    private func receive(_ channel: PacketChannel) {
        channel.io.enter()
        channel.readers.async {
            defer { channel.io.leave() }
            var buffer = [UInt8](repeating: 0, count: 1280)
            while true {
                let size = buffer.withUnsafeMutableBufferPointer {
                    ks_v2_ip_read(channel.handle, $0.baseAddress, $0.count)
                }
                if size <= 0 {
                    self.state.async { self.packetFailure(channel) }
                    return
                }
                let packet = Data(buffer.prefix(Int(size)))
                // Synchronous handoff avoids an unbounded queue of replies.
                let delivered = self.state.sync {
                    guard self.session.active === channel, let family = Self.family(of: packet) else { return false }
                    return self.packetFlow.writePackets([packet], withProtocols: [NSNumber(value: family)])
                }
                if !delivered {
                    self.state.async { self.packetFailure(channel) }
                    return
                }
            }
        }
    }

    private func readBatch(_ channel: PacketChannel) {
        packetFlow.readPackets { [weak self, weak channel] packets, families in
            guard let self = self, let channel = channel else { return }
            self.state.async {
                guard self.session.active === channel else { return }
                channel.io.enter()
                channel.writers.async {
                    defer { channel.io.leave() }
                    let ok = PeerBatch.send(packets, families) { packet in
                        packet.withUnsafeBytes {
                            ks_v2_ip_send(channel.handle, $0.bindMemory(to: UInt8.self).baseAddress, $0.count) == 0
                        }
                    }
                    self.state.async {
                        guard self.session.active === channel else { return }
                        if ok { self.readBatch(channel) }
                        else { self.packetFailure(channel) }
                    }
                }
            }
        }
    }

    override func stopTunnel(with reason: NEProviderStopReason, completionHandler: @escaping () -> Void) {
        state.async {
            let starting = self.startCompletion
            self.startCompletion = nil
            self.session.stop {
                starting?(TunnelError.cancelled)
                completionHandler()
            }
        }
    }
}
