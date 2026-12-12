// SPDX-License-Identifier: Apache-2.0 OR MIT

// Confined to the provider's lifecycle queue, including drain completion.
// Retire the channel immediately on failure, even without a later OS stop.
final class PacketSession<Channel: AnyObject> {
    private(set) var active: Channel?
    private var waiters: [() -> Void]?
    private let drain: (Channel, @escaping () -> Void) -> Void

    init(drain: @escaping (Channel, @escaping () -> Void) -> Void) {
        self.drain = drain
    }

    var canStart: Bool { active == nil && waiters == nil }

    func begin(_ channel: Channel) {
        precondition(canStart)
        active = channel
    }

    // Both packet directions can observe the same failure. A stale callback
    // must not report another error or interrupt a replacement channel.
    func finish(_ channel: Channel, completion: @escaping () -> Void) {
        guard active === channel else { return }
        active = nil
        waiters = [completion]
        drain(channel) {
            let callbacks = self.waiters ?? []
            self.waiters = nil
            callbacks.forEach { $0() }
        }
    }

    func stop(completion: @escaping () -> Void) {
        if let channel = active {
            finish(channel, completion: completion)
        } else if waiters != nil {
            waiters?.append(completion)
        } else {
            completion()
        }
    }
}
