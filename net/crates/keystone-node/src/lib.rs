//! Keystone Node Runtime:
//! Combines identity, discovery, multi-transport neighbors (QUIC DATAGRAM + TLS/TCP),
//! 6-stage routing, blind relay forwarding, E2E sessions, voluntary Internet Exit,
//! TUN/local-proxy integration, and an authenticated local control API & dashboard.

mod admission;
mod clock;
pub mod control;
mod exit_observation;
mod introductions;
pub mod invitation;
pub use introductions::IntroductionRule;
mod initiation;
pub mod ip_link;
pub mod node;
mod route_discovery;
pub mod tun;

pub use clock::ClockStatus;
pub use control::{start_control_server, ControlServerHandle};
pub use exit_observation::{ExitConnectivity, PathEvent, ProtectionScope, Reachability};
pub use node::{
    ExitTcpStreamHandle, KeystoneNode, NodeConfig, NodeConnectionState, NodeSnapshot,
    RelayAuditSample, StaticContact,
};
pub use tun::{TunAdapter, VirtualTunAdapter};
