//! Keystone Neighbor Transports:
//! - Primary: QUIC (`quinn` + `rustls` TLS 1.3) with RFC 9221 QUIC DATAGRAM for low-latency
//!   datagram forwarding and streams for control frames.
//! - Fallback: TLS 1.3 over TCP (`rustls` + length-prefixed frames) when UDP is blocked.
//!
//! # Security invariants
//! - Every transport authenticates peer Ed25519 `NodeId` inside TLS 1.3 handshake.
//! - Transport fallback NEVER disables encryption or certificate/signature verification.
//! - `Own` and `Transit` connections are tracked separately so transit sockets can be
//!   immediately severed on underlay changes (Wi-Fi -> Cellular) without leaking transit.

pub mod cert;
mod queue;
pub mod quic;
pub mod tls_tcp;
#[cfg(any(target_os = "linux", target_os = "android"))]
mod vpn;
#[cfg(any(target_os = "linux", target_os = "android"))]
pub use vpn::VpnInterface;

use std::net::SocketAddr;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use keystone_policy::SocketClass;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::{TransportKind, WireFrame};
use keystone_proto::ProtoError;
use thiserror::Error;

pub use cert::{build_client_tls_config, build_server_tls_config, NodeTlsMaterial};
pub use quic::{QuicLink, QuicListener};
pub use tls_tcp::{TlsTcpLink, TlsTcpListener};

#[derive(Debug, Error)]
pub enum TransportError {
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("TLS error: {0}")]
    Tls(String),
    #[error("QUIC error: {0}")]
    Quic(String),
    #[error("protocol error: {0}")]
    Proto(#[from] ProtoError),
    #[error("connection closed")]
    Closed,
    #[error("operation timed out")]
    Timeout,
    #[error("fault injection blocked transport: {0}")]
    FaultBlocked(&'static str),
    #[error("passive transport denied before handshake")]
    PolicyRejected,
    #[error("peer identity mismatch")]
    PeerMismatch,
}

pub type Result<T> = std::result::Result<T, TransportError>;
type ReceivedFrame = Result<(WireFrame, usize)>;

/// Configurable fault-injection hooks for reproducible testbed verification.
/// All faults default to disabled (`false` / `0`).
#[derive(Debug, Default)]
pub struct FaultProfile {
    /// Simulate ISP/firewall dropping all UDP/QUIC packets.
    pub block_udp: AtomicBool,
    /// Simulate added one-way latency in milliseconds.
    pub added_latency_ms: AtomicU64,
    /// Simulate deterministic drop of every N-th outbound packet (0 = disabled).
    pub drop_every_n: AtomicU32,
    /// Counter used by `drop_every_n`.
    packet_counter: AtomicU64,
    /// Simulate total link blackout.
    pub blackout: AtomicBool,
}

impl FaultProfile {
    pub fn none() -> Arc<Self> {
        Arc::new(Self::default())
    }

    pub fn should_drop(&self) -> bool {
        if self.blackout.load(Ordering::Relaxed) {
            return true;
        }
        let n = self.drop_every_n.load(Ordering::Relaxed);
        if n == 0 {
            return false;
        }
        let c = self.packet_counter.fetch_add(1, Ordering::Relaxed) + 1;
        c.is_multiple_of(n as u64)
    }

    pub async fn maybe_delay(&self) {
        let ms = self.added_latency_ms.load(Ordering::Relaxed);
        if ms > 0 {
            tokio::time::sleep(Duration::from_millis(ms)).await;
        }
    }
}

/// Unified neighbor link over either QUIC DATAGRAM or TLS/TCP.
#[derive(Clone)]
pub enum NeighborLink {
    Quic(QuicLink),
    TlsTcp(TlsTcpLink),
}

impl NeighborLink {
    pub fn kind(&self) -> TransportKind {
        match self {
            NeighborLink::Quic(_) => TransportKind::QuicDatagram,
            NeighborLink::TlsTcp(_) => TransportKind::TlsTcp,
        }
    }

    pub fn peer_id(&self) -> NodeId {
        match self {
            NeighborLink::Quic(q) => q.peer_id(),
            NeighborLink::TlsTcp(t) => t.peer_id(),
        }
    }

    pub fn socket_class(&self) -> SocketClass {
        match self {
            NeighborLink::Quic(q) => q.socket_class(),
            NeighborLink::TlsTcp(t) => t.socket_class(),
        }
    }

    pub fn remote_addr(&self) -> SocketAddr {
        match self {
            NeighborLink::Quic(q) => q.remote_addr(),
            NeighborLink::TlsTcp(t) => t.remote_addr(),
        }
    }

    /// Send a `WireFrame`. Uses QUIC DATAGRAM when available and frame fits MTU;
    /// otherwise uses reliable multiplexed QUIC stream or TLS/TCP framing.
    /// Returns wire bytes transmitted (for accurate overhead/traffic accounting).
    pub async fn send_frame(&self, frame: &WireFrame, prefer_datagram: bool) -> Result<usize> {
        match self {
            NeighborLink::Quic(q) => q.send_frame(frame, prefer_datagram).await,
            NeighborLink::TlsTcp(t) => t.send_frame(frame).await,
        }
    }

    /// Receive the next `WireFrame` along with its encoded wire byte length.
    pub async fn recv_frame(&self) -> Result<(WireFrame, usize)> {
        match self {
            NeighborLink::Quic(q) => q.recv_frame().await,
            NeighborLink::TlsTcp(t) => t.recv_frame().await,
        }
    }

    pub fn close(&self, reason: &str) {
        match self {
            NeighborLink::Quic(q) => q.close(reason),
            NeighborLink::TlsTcp(t) => t.close(),
        }
    }
}

/// Dial a neighbor trying QUIC DATAGRAM first, falling back to TLS/TCP if UDP is blocked
/// or QUIC handshake times out. Both paths enforce strict Ed25519 peer authentication.
pub async fn dial_with_fallback(
    identity: &NodeIdentity,
    expected_peer: Option<NodeId>,
    quic_addr: Option<SocketAddr>,
    tls_tcp_addr: Option<SocketAddr>,
    socket_class: SocketClass,
    faults: Arc<FaultProfile>,
    quic_timeout: Duration,
) -> Result<NeighborLink> {
    NeighborDialer::System
        .dial(
            identity,
            expected_peer,
            (quic_addr, tls_tcp_addr),
            socket_class,
            faults,
            quic_timeout,
        )
        .await
}

/// A node retains this choice across all contact attempts and transport fallback.
#[derive(Debug, Default)]
pub enum NeighborDialer {
    #[default]
    System,
    /// Reuse a listening UDP socket for authenticated outbound peer connections.
    Shared(quinn::Endpoint),
    #[cfg(target_os = "linux")]
    Vpn(VpnInterface),
}

impl NeighborDialer {
    pub fn is_bound(&self) -> bool {
        !matches!(self, Self::System | Self::Shared(_))
    }

    pub async fn dial(
        &self,
        identity: &NodeIdentity,
        expected_peer: Option<NodeId>,
        (quic_addr, tls_tcp_addr): (Option<SocketAddr>, Option<SocketAddr>),
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
        quic_timeout: Duration,
    ) -> Result<NeighborLink> {
        if let Some(qaddr) = quic_addr {
            if !faults.block_udp.load(Ordering::Relaxed) {
                match tokio::time::timeout(
                    quic_timeout,
                    QuicLink::connect_via(
                        self,
                        identity,
                        expected_peer,
                        qaddr,
                        socket_class,
                        faults.clone(),
                    ),
                )
                .await
                {
                    Ok(Ok(link)) => return Ok(NeighborLink::Quic(link)),
                    Ok(Err(_)) | Err(_) => {
                        // Fall through to TLS/TCP fallback if available.
                    }
                }
            }
        }

        if let Some(taddr) = tls_tcp_addr {
            let link = tokio::time::timeout(
                Duration::from_secs(4),
                TlsTcpLink::connect_via(self, identity, expected_peer, taddr, socket_class, faults),
            )
            .await
            .map_err(|_| TransportError::Timeout)??;
            return Ok(NeighborLink::TlsTcp(link));
        }

        if faults.block_udp.load(Ordering::Relaxed) {
            Err(TransportError::FaultBlocked(
                "UDP blocked and no TLS/TCP fallback endpoint",
            ))
        } else {
            Err(TransportError::Timeout)
        }
    }
}
