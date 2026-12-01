//! Fair bounded packet scheduler enforcing:
//! - Short bounded queues (no bufferbloat)
//! - Strict priority: OwnInteractive > OwnBulk > Control (capped share) > Transit
//! - Per-peer Deficit Round-Robin (DRR) for Transit so one peer opening many flows
//!   cannot capture the link from other peers
//! - Automatic transit shedding when user's own traffic experiences queue pressure
//! - Zero payload inspection (relays only see coarse `TrafficClass` + peer `NodeId`)

use std::collections::{HashMap, VecDeque};

use keystone_proto::identity::NodeId;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum QueueClass {
    OwnInteractive,
    OwnBulk,
    Control,
    Transit,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum QueueDropReason {
    OwnQueueFull,
    ControlBudgetExceeded,
    TransitDisabledOrShed,
    TransitGlobalQueueFull,
    TransitPeerQueueFull,
    TooManyTransitPeers,
    InvalidSize,
    TooManyItems,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SchedulerConfig {
    pub max_own_queue_bytes: usize,
    pub max_control_queue_bytes: usize,
    pub max_transit_queue_bytes: usize,
    pub max_per_peer_transit_bytes: usize,
    pub max_transit_peers: usize,
    /// DRR quantum in bytes per round per transit peer.
    pub drr_quantum_bytes: usize,
    /// Maximum control frames dequeued consecutively before yielding.
    pub control_burst_limit: usize,
    /// Shed new/queued transit when own queue exceeds this byte threshold.
    pub own_pressure_shed_threshold_bytes: usize,
}

impl Default for SchedulerConfig {
    fn default() -> Self {
        Self {
            max_own_queue_bytes: 512 * 1024,
            max_control_queue_bytes: 64 * 1024,
            max_transit_queue_bytes: 256 * 1024,
            max_per_peer_transit_bytes: 64 * 1024,
            max_transit_peers: 64,
            drr_quantum_bytes: 16_384,
            control_burst_limit: 4,
            own_pressure_shed_threshold_bytes: 64 * 1024,
        }
    }
}

#[derive(Debug, Clone)]
pub struct QueuedItem<T> {
    pub class: QueueClass,
    pub peer_id: NodeId,
    pub size_bytes: usize,
    pub payload: T,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SchedulerStats {
    pub own_interactive_enqueued: u64,
    pub own_bulk_enqueued: u64,
    pub control_enqueued: u64,
    pub transit_enqueued: u64,
    pub transit_dropped: u64,
    pub transit_shed_for_own_priority: u64,
    pub transit_purged_on_policy: u64,
    pub current_own_bytes: usize,
    pub current_control_bytes: usize,
    pub current_transit_bytes: usize,
}

struct PeerQueue<T> {
    items: VecDeque<QueuedItem<T>>,
    bytes: usize,
    deficit: usize,
    continuing_turn: bool,
}

impl<T> Default for PeerQueue<T> {
    fn default() -> Self {
        Self {
            items: VecDeque::new(),
            bytes: 0,
            deficit: 0,
            continuing_turn: false,
        }
    }
}

pub struct FairScheduler<T> {
    cfg: SchedulerConfig,
    transit_enabled: bool,
    transit_config_limit: usize,
    queued_items: usize,
    own_interactive: VecDeque<QueuedItem<T>>,
    own_bulk: VecDeque<QueuedItem<T>>,
    control: VecDeque<QueuedItem<T>>,
    transit_peers: HashMap<NodeId, PeerQueue<T>>,
    transit_rr_order: VecDeque<NodeId>,
    own_bytes: usize,
    control_bytes: usize,
    transit_bytes: usize,
    control_streak: usize,
    stats: SchedulerStats,
}

impl<T> FairScheduler<T> {
    pub fn new(cfg: SchedulerConfig, transit_enabled: bool) -> Self {
        Self {
            transit_config_limit: cfg.max_transit_queue_bytes,
            queued_items: 0,
            cfg,
            transit_enabled,
            own_interactive: VecDeque::new(),
            own_bulk: VecDeque::new(),
            control: VecDeque::new(),
            transit_peers: HashMap::new(),
            transit_rr_order: VecDeque::new(),
            own_bytes: 0,
            control_bytes: 0,
            transit_bytes: 0,
            control_streak: 0,
            stats: SchedulerStats::default(),
        }
    }

    pub fn set_transit_limit(&mut self, policy_limit: usize) {
        self.cfg.max_transit_queue_bytes = self.transit_config_limit.min(policy_limit);
        if self.transit_bytes > self.cfg.max_transit_queue_bytes {
            self.purge_all_transit();
        }
    }

    pub fn set_transit_enabled(&mut self, enabled: bool) {
        self.transit_enabled = enabled;
        if !enabled {
            self.purge_all_transit();
        }
    }

    /// Immediately discard all queued transit packets (invoked on Wi-Fi -> Cellular switch,
    /// quota exhaustion, or thermal shutdown).
    pub fn purge_all_transit(&mut self) -> usize {
        let mut dropped = 0usize;
        for (_, pq) in self.transit_peers.drain() {
            dropped += pq.items.len();
        }
        self.queued_items -= dropped;
        self.transit_rr_order.clear();
        self.transit_bytes = 0;
        self.stats.transit_purged_on_policy += dropped as u64;
        self.stats.current_transit_bytes = 0;
        dropped
    }

    pub fn enqueue(&mut self, item: QueuedItem<T>) -> Result<(), QueueDropReason> {
        if item.size_bytes == 0 || item.size_bytes > keystone_proto::MAX_WIRE_FRAME_BYTES + 4 {
            return Err(QueueDropReason::InvalidSize);
        }
        if self.queued_items >= 4096 {
            return Err(QueueDropReason::TooManyItems);
        }
        match item.class {
            QueueClass::OwnInteractive => {
                if self.own_bytes + item.size_bytes > self.cfg.max_own_queue_bytes {
                    return Err(QueueDropReason::OwnQueueFull);
                }
                self.own_bytes += item.size_bytes;
                self.own_interactive.push_back(item);
                self.queued_items += 1;
                self.stats.own_interactive_enqueued += 1;
                self.stats.current_own_bytes = self.own_bytes;
                Ok(())
            }
            QueueClass::OwnBulk => {
                if self.own_bytes + item.size_bytes > self.cfg.max_own_queue_bytes {
                    return Err(QueueDropReason::OwnQueueFull);
                }
                self.own_bytes += item.size_bytes;
                self.own_bulk.push_back(item);
                self.queued_items += 1;
                self.stats.own_bulk_enqueued += 1;
                self.stats.current_own_bytes = self.own_bytes;
                Ok(())
            }
            QueueClass::Control => {
                if self.control_bytes + item.size_bytes > self.cfg.max_control_queue_bytes {
                    return Err(QueueDropReason::ControlBudgetExceeded);
                }
                self.control_bytes += item.size_bytes;
                self.control.push_back(item);
                self.queued_items += 1;
                self.stats.control_enqueued += 1;
                self.stats.current_control_bytes = self.control_bytes;
                Ok(())
            }
            QueueClass::Transit => {
                if !self.transit_enabled {
                    self.stats.transit_dropped += 1;
                    return Err(QueueDropReason::TransitDisabledOrShed);
                }
                // Shed foreign transit when user's own queue is under load!
                if self.own_bytes >= self.cfg.own_pressure_shed_threshold_bytes {
                    self.stats.transit_dropped += 1;
                    self.stats.transit_shed_for_own_priority += 1;
                    return Err(QueueDropReason::TransitDisabledOrShed);
                }
                if self.transit_bytes + item.size_bytes > self.cfg.max_transit_queue_bytes {
                    self.stats.transit_dropped += 1;
                    return Err(QueueDropReason::TransitGlobalQueueFull);
                }
                let is_new = !self.transit_peers.contains_key(&item.peer_id);
                if is_new && self.transit_peers.len() >= self.cfg.max_transit_peers {
                    self.stats.transit_dropped += 1;
                    return Err(QueueDropReason::TooManyTransitPeers);
                }
                let peer_id = item.peer_id;
                let used = self.transit_peers.get(&peer_id).map_or(0, |q| q.bytes);
                if used + item.size_bytes > self.cfg.max_per_peer_transit_bytes {
                    self.stats.transit_dropped += 1;
                    return Err(QueueDropReason::TransitPeerQueueFull);
                }
                if is_new {
                    self.transit_rr_order.push_back(peer_id);
                }
                let pq = self.transit_peers.entry(peer_id).or_default();
                pq.bytes += item.size_bytes;
                self.transit_bytes += item.size_bytes;
                pq.items.push_back(item);
                self.queued_items += 1;
                self.stats.transit_enqueued += 1;
                self.stats.current_transit_bytes = self.transit_bytes;
                Ok(())
            }
        }
    }

    pub fn dequeue(&mut self) -> Option<QueuedItem<T>> {
        // 1. User's own interactive traffic ALWAYS goes first.
        if let Some(item) = self.own_interactive.pop_front() {
            self.own_bytes = self.own_bytes.saturating_sub(item.size_bytes);
            self.stats.current_own_bytes = self.own_bytes;
            self.control_streak = 0;
            self.queued_items -= 1;
            return Some(item);
        }

        // 2. Bounded control traffic (never starves bulk/data).
        if !self.control.is_empty() && self.control_streak < self.cfg.control_burst_limit {
            if let Some(item) = self.control.pop_front() {
                self.control_bytes = self.control_bytes.saturating_sub(item.size_bytes);
                self.stats.current_control_bytes = self.control_bytes;
                self.queued_items -= 1;
                self.control_streak += 1;
                return Some(item);
            }
        }

        // 3. User's own bulk traffic beats foreign transit.
        if let Some(item) = self.own_bulk.pop_front() {
            self.own_bytes = self.own_bytes.saturating_sub(item.size_bytes);
            self.stats.current_own_bytes = self.own_bytes;
            self.control_streak = 0;
            self.queued_items -= 1;
            return Some(item);
        }

        // A capped control burst yields even when the only waiting data is transit.
        if self.transit_enabled && !self.transit_rr_order.is_empty() {
            let item = self.dequeue_transit();
            self.queued_items -= 1;
            self.control_streak = 0;
            return Some(item);
        }
        let item = self.control.pop_front()?;
        self.control_bytes -= item.size_bytes;
        self.stats.current_control_bytes = self.control_bytes;
        self.queued_items -= 1;
        self.control_streak = 0;
        Some(item)
    }

    fn dequeue_transit(&mut self) -> QueuedItem<T> {
        let quantum = self.cfg.drr_quantum_bytes.max(1);
        // Skip empty rounds in one pass. Each complete round would add exactly one
        // quantum to every peer that has yet to accumulate a whole packet.
        let skip = self
            .transit_peers
            .values()
            .map(|q| {
                let missing = q.items[0].size_bytes.saturating_sub(q.deficit);
                missing.div_ceil(quantum).saturating_sub(1)
            })
            .min()
            .unwrap_or(0);
        if skip > 0 {
            for queue in self.transit_peers.values_mut() {
                queue.deficit = queue.deficit.saturating_add(skip.saturating_mul(quantum));
            }
        }
        loop {
            let id = self
                .transit_rr_order
                .pop_front()
                .expect("non-empty transit queue");
            let queue = self.transit_peers.get_mut(&id).expect("scheduled peer");
            if !queue.continuing_turn {
                queue.deficit = queue.deficit.saturating_add(quantum);
            }
            if queue.items[0].size_bytes > queue.deficit {
                queue.continuing_turn = false;
                self.transit_rr_order.push_back(id);
                continue;
            }
            let item = queue.items.pop_front().expect("non-empty peer queue");
            queue.deficit -= item.size_bytes;
            queue.bytes -= item.size_bytes;
            self.transit_bytes -= item.size_bytes;
            self.stats.current_transit_bytes = self.transit_bytes;
            if let Some(next) = queue.items.front() {
                queue.continuing_turn = next.size_bytes <= queue.deficit;
                if queue.continuing_turn {
                    self.transit_rr_order.push_front(id);
                } else {
                    self.transit_rr_order.push_back(id);
                }
            } else {
                self.transit_peers.remove(&id);
            }
            return item;
        }
    }

    pub fn stats(&self) -> &SchedulerStats {
        &self.stats
    }

    pub fn transit_len_bytes(&self) -> usize {
        self.transit_bytes
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_proto::identity::NodeIdentity;

    #[test]
    fn drr_prevents_flooding_peer_from_starving_honest_peer_and_own_wins() {
        let config = SchedulerConfig {
            drr_quantum_bytes: 1000,
            ..Default::default()
        };
        let mut sched = FairScheduler::new(config, true);
        let bully = NodeIdentity::from_seed([1; 32]).unwrap().node_id();
        let honest = NodeIdentity::from_seed([2; 32]).unwrap().node_id();
        let self_id = NodeIdentity::from_seed([3; 32]).unwrap().node_id();

        // Bully tries to flood 100 transit packets (hits per-peer cap!)
        let mut bully_accepted = 0;
        for i in 0..100 {
            if sched
                .enqueue(QueuedItem {
                    class: QueueClass::Transit,
                    peer_id: bully,
                    size_bytes: 1000,
                    payload: format!("bully-{i}"),
                })
                .is_ok()
            {
                bully_accepted += 1;
            }
        }
        assert!(
            bully_accepted <= 65,
            "per-peer transit cap must stop flood (got {bully_accepted})"
        );

        // Honest peer still gets admitted cleanly!
        for i in 0..5 {
            sched
                .enqueue(QueuedItem {
                    class: QueueClass::Transit,
                    peer_id: honest,
                    size_bytes: 1000,
                    payload: format!("honest-{i}"),
                })
                .unwrap();
        }

        // User's own interactive packet jumps ahead of EVERYTHING
        sched
            .enqueue(QueuedItem {
                class: QueueClass::OwnInteractive,
                peer_id: self_id,
                size_bytes: 200,
                payload: "own-game-ping".into(),
            })
            .unwrap();

        let first = sched.dequeue().unwrap();
        assert_eq!(first.payload, "own-game-ping");

        // Next 10 dequeues should serve honest peer fairly alongside bully (not starved!)
        let mut honest_seen = 0;
        for _ in 0..10 {
            let item = sched.dequeue().unwrap();
            if item.peer_id == honest {
                honest_seen += 1;
            }
        }
        assert_eq!(
            honest_seen, 5,
            "honest peer must receive fair share via DRR"
        );
    }

    #[test]
    fn rejected_sizes_leave_no_peer_slot_and_control_burst_yields_to_transit() {
        let config = SchedulerConfig {
            max_per_peer_transit_bytes: 32,
            max_transit_peers: 1,
            control_burst_limit: 2,
            drr_quantum_bytes: 1,
            ..Default::default()
        };
        let mut sched = FairScheduler::new(config, true);
        let item = |class, id, size_bytes| QueuedItem {
            class,
            peer_id: NodeId([id; 32]),
            size_bytes,
            payload: (),
        };
        assert_eq!(
            sched.enqueue(item(QueueClass::Transit, 1, 0)),
            Err(QueueDropReason::InvalidSize)
        );
        assert_eq!(
            sched.enqueue(item(QueueClass::Transit, 1, 33)),
            Err(QueueDropReason::TransitPeerQueueFull)
        );
        sched.enqueue(item(QueueClass::Transit, 2, 32)).unwrap();
        for _ in 0..3 {
            sched.enqueue(item(QueueClass::Control, 1, 3)).unwrap();
        }
        let classes: Vec<_> = (0..4).map(|_| sched.dequeue().unwrap().class).collect();
        assert_eq!(
            classes,
            [
                QueueClass::Control,
                QueueClass::Control,
                QueueClass::Transit,
                QueueClass::Control
            ]
        );
        assert!(sched.dequeue().is_none());
    }

    #[test]
    fn disabling_transit_purges_all_queued_foreign_packets_immediately() {
        let mut sched = FairScheduler::new(SchedulerConfig::default(), true);
        let peer = NodeIdentity::from_seed([9; 32]).unwrap().node_id();
        for i in 0..10 {
            sched
                .enqueue(QueuedItem {
                    class: QueueClass::Transit,
                    peer_id: peer,
                    size_bytes: 1000,
                    payload: i,
                })
                .unwrap();
        }
        assert_eq!(sched.transit_len_bytes(), 10_000);
        sched.set_transit_enabled(false);
        assert_eq!(sched.transit_len_bytes(), 0);
        assert!(sched.dequeue().is_none());
    }
}
