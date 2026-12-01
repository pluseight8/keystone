//! Keystone Router:
//! - 6-stage route selection (security & policy first, quality measured E2E)
//! - Percentile RTT (p50/p95/p99), jitter, loss, and goodput tracking
//! - EWMA smoothing, hysteresis, improvement thresholds, and fast failover
//! - Bounded neighbor/announcement/dedup caches & loop prevention
//! - Fair bounded queues (DRR per peer, strict own-app priority, anti-flow-flooding)
//! - Explicit distinction between underlay change, relay route switch, and exit change

pub mod metrics;
pub mod scheduler;
pub mod table;

pub use metrics::{PathMetrics, PercentileStats};
pub use scheduler::{
    FairScheduler, QueueClass, QueueDropReason, QueuedItem, SchedulerConfig, SchedulerStats,
};
pub use table::{
    FlowChangeAction, PathCandidate, PathDecision, PathKind, RouteEvent, RouteRequirement,
    RouterConfig, RoutingEngine,
};
