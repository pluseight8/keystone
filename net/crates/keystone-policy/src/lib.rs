//! Keystone policy engine:
//! - Role separation (`Participant`, `Relay`, `Exit`)
//! - Underlay link classification (metered, roaming, hotspot, battery, thermal)
//! - Resource profiles (`Economy`, `Normal`, `MaxAssist`)
//! - Transit migration firewall (transit NEVER migrates onto metered/cellular links)
//! - Persistent 3-bucket traffic accounting (`own_app`, `transit`, `overhead`)
//! - Exit egress isolation (loopback/LAN/ULA/metadata/NAT64-private denylist)
//! - Contradictory settings validator

pub mod accounting;
pub mod egress;
pub mod profile;
pub mod service_budget;

pub use accounting::{AccountingSnapshot, ServiceEvent, TrafficBucket, TrafficLedger};
pub use egress::{EgressDecision, EgressGuard, EgressProtocol};
pub use profile::{
    AssistPauseReason, ConflictSeverity, EffectivePolicy, LinkType, NetworkPolicyConfig,
    ResourceProfile, SettingConflict, SocketClass, ThermalState, TransitDecision, UnderlayState,
    validate_settings,
};

pub use service_budget::{ServiceAdmission, ServiceBudget};
