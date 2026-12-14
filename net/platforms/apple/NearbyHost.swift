// SPDX-License-Identifier: Apache-2.0 OR MIT
import Combine
import Foundation
import Network
import NetworkExtension

// UI state stays on the main queue. A new run cannot start until the previous
// one has drained its callbacks and the native handle has been released.
final class NearbyHost: ObservableObject {
    enum Phase: Equatable {
        case idle(String), starting, running(Int), stopping, blocked

        var title: String {
            switch self {
            case .idle(let message): return message
            case .starting: return "Starting your node…"
            case .running(let count): return count == 0 ? "Your network is active" : "Networks joined"
            case .stopping: return "Stopping your node…"
            case .blocked: return "Could not confirm shutdown. Quit Keystone before reconnecting."
            }
        }
    }

    @Published private(set) var phase: Phase = .idle("Ready to start")
    private var worker: NearbyWorker?
    var engaged: Bool { worker != nil }

    func start() {
        guard worker == nil else { return }
        let run = NearbyWorker()
        worker = run
        phase = .starting
        run.report = { [weak self, weak run] next in
            DispatchQueue.main.async {
                guard let self = self, let run = run, self.worker === run else { return }
                if case .running = next, self.phase == .stopping { return }
                if case .idle = next { self.worker = nil }
                self.phase = next
            }
        }
        NETunnelProviderManager.loadAllFromPreferences { [weak self] profiles, error in
            DispatchQueue.main.async {
                guard let self = self, self.worker === run, self.phase == .starting else { return }
                guard error == nil, (profiles ?? []).allSatisfy({
                    !$0.isOnDemandEnabled && [.disconnected, .invalid].contains($0.connection.status)
                }) else {
                    self.stop("Local participation is unavailable with this VPN profile.")
                    return
                }
                run.begin()
            }
        }
    }

    func stop(_ message: String = "Disconnected") {
        guard let run = worker, phase != .stopping, phase != .blocked else { return }
        phase = .stopping
        run.stop(message)
    }

    deinit { worker?.stop("Disconnected") }
}

private final class NearbyWorker {
    var report: ((NearbyHost.Phase) -> Void)?
    private let queue = DispatchQueue(label: "org.keystone.net.nearby")
    private let monitor = NWPathMonitor()
    private let lock = NSLock()
    private var cancelled = false
    private var handle: UInt64 = 0
    private var finished = false
    private var previous: Int32 = -1
    private let changed = "Network changed. Check the connection and press Connect again."

    func begin() {
        monitor.pathUpdateHandler = { [weak self] path in self?.pathChanged(path) }
        monitor.start(queue: queue)
        queue.asyncAfter(deadline: .now() + 10) { [weak self] in
            guard let self = self, self.handle == 0 else { return }
            self.finish("Could not check the local network. Try again.")
        }
    }

    func stop(_ message: String) {
        lock.withLock { cancelled = true }
        queue.async { self.finish(message) }
    }

    private func pathChanged(_ path: Network.NWPath) {
        guard !finished else { return }
        guard handle == 0 else { finish(changed); return }
        guard let lan = NearbyLAN.current(path) else {
            finish("Local participation requires a single private IPv4 Wi-Fi or Ethernet network and is unavailable with a VPN.")
            return
        }
        do {
            handle = try KeystoneDeviceIdentity.withSeed { seed, length in
                // Keychain access can outlive a network change or background transition.
                guard !lock.withLock({ cancelled }), NearbyLAN.current(monitor.currentPath) == lan else { return 0 }
                return Array(lan.cidr.utf8).withUnsafeBufferPointer {
                    ks_v2_nearby_start(seed, length, $0.baseAddress, $0.count)
                }
            }
        } catch { finish("Could not open this device’s key."); return }
        guard !lock.withLock({ cancelled }) else { return }
        guard handle != 0 else { finish("Could not start. Check Local Network permission and try again."); return }
        poll(lan)
    }

    private func poll(_ lan: NearbyLAN) {
        guard !finished else { return }
        guard NearbyLAN.current(monitor.currentPath) == lan else { finish(changed); return }
        let count = ks_v2_nearby_neighbors(handle)
        guard (0...6).contains(count) else { finish("Local node stopped. Check the network and try again."); return }
        if previous != count {
            previous = count
            report?(.running(Int(count)))
        }
        queue.asyncAfter(deadline: .now() + 1) { [weak self] in self?.poll(lan) }
    }

    private func finish(_ message: String) {
        guard !finished else { return }
        finished = true
        monitor.cancel()
        let stopped = handle == 0 || ks_v2_node_stop(handle) == 0
        report?(stopped ? .idle(message) : .blocked)
        report = nil
    }
}
