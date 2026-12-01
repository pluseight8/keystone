//! Wire protocol framing, signed announcements, role descriptors, and bounded decoding.

use serde::{Deserialize, Serialize};

use crate::identity::{verify_for_node, NodeId, NodeIdentity};
use crate::{
    Capabilities, ProtoError, ProtocolVersion, Result, MAX_ANNOUNCEMENT_BYTES,
    MAX_ANNOUNCEMENT_TTL_SECS, MAX_CLOCK_SKEW_SECS, MAX_PATH_HOPS, MAX_PEX_PEERS,
    MAX_TRANSPORTS_PER_NODE, MAX_WIRE_FRAME_BYTES,
};

pub const ANNOUNCE_SIGN_DOMAIN: &[u8] = b"keystone:announce:v1";
pub const HELLO_SIGN_DOMAIN: &[u8] = b"keystone:neighbor-hello:v1";

/// Coarse scheduling class visible to relays without ever decrypting E2E payloads.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum TrafficClass {
    Control,
    Interactive,
    Bulk,
}

/// Supported neighbor transport kinds. All transports join the same Keystone network.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum TransportKind {
    QuicDatagram,
    TlsTcp,
}

/// Reachable transport endpoint advertised by a participant.
#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct TransportEndpoint {
    pub kind: TransportKind,
    /// Socket address string (`ip:port`), e.g. `127.0.0.1:4433` or `[::1]:4433`.
    pub addr: String,
    pub mtu: u16,
}

/// Explicitly separated node roles. Enabling `relay` NEVER implies `exit`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct RoleFlags {
    pub participant: bool,
    pub relay: bool,
    pub exit: bool,
}

impl RoleFlags {
    pub const PARTICIPANT_ONLY: Self = Self {
        participant: true,
        relay: false,
        exit: false,
    };
    pub const RELAY_NODE: Self = Self {
        participant: true,
        relay: true,
        exit: false,
    };
    pub const EXIT_NODE: Self = Self {
        participant: true,
        relay: false,
        exit: true,
    };
    pub const RELAY_AND_EXIT: Self = Self {
        participant: true,
        relay: true,
        exit: true,
    };
}

/// Operator-published internet exit policy.
/// Clients MUST evaluate this as a hard constraint before selecting an exit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExitPolicySummary {
    pub allow_tcp: bool,
    pub allow_udp: bool,
    pub allow_dns: bool,
    pub allow_ipv4: bool,
    pub allow_ipv6: bool,
    pub allow_nat64: bool,
    /// Empty list means all non-denied ports; non-empty restricts strictly to listed ports.
    pub allowed_ports: Vec<u16>,
    /// Explicitly denied ports (e.g. SMTP 25).
    pub denied_ports: Vec<u16>,
    pub max_concurrent_flows: u32,
    pub max_bandwidth_bps: u64,
    /// Optional human-readable region tag (e.g. "eu-central", "local-lab"). Untrusted hint.
    pub region_hint: String,
}

impl Default for ExitPolicySummary {
    fn default() -> Self {
        Self {
            allow_tcp: true,
            allow_udp: true,
            allow_dns: true,
            allow_ipv4: true,
            allow_ipv6: true,
            allow_nat64: true,
            allowed_ports: Vec::new(),
            denied_ports: vec![25, 465, 587],
            max_concurrent_flows: 256,
            max_bandwidth_bps: 100_000_000,
            region_hint: "unspecified".into(),
        }
    }
}

impl ExitPolicySummary {
    pub fn allows_port(&self, port: u16) -> bool {
        if port == 0 || self.denied_ports.contains(&port) {
            return false;
        }
        if self.allowed_ports.is_empty() {
            true
        } else {
            self.allowed_ports.contains(&port)
        }
    }
}

/// Unsigned body of a `NodeAnnouncement`.
/// Notice: signed announcements deliberately do NOT contain authoritative latency
/// claims; any throughput/latency metric MUST be measured end-to-end by the client.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeAnnouncementBody {
    pub version: ProtocolVersion,
    pub node_id: NodeId,
    pub public_key: [u8; 32],
    pub seq_no: u64,
    pub issued_at_secs: u64,
    pub expires_at_secs: u64,
    pub capabilities: Capabilities,
    pub roles: RoleFlags,
    pub transports: Vec<TransportEndpoint>,
    pub exit_policy: Option<ExitPolicySummary>,
    /// Optional untrusted operator hint (e.g. nominal capacity class); router never
    /// treats this as proven performance.
    pub advertised_capacity_hint_kbps: Option<u32>,
}

/// Signed node reachability and capability announcement.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeAnnouncement {
    pub body: NodeAnnouncementBody,
    pub signature: Vec<u8>,
}

impl NodeAnnouncement {
    pub fn sign(identity: &NodeIdentity, body: NodeAnnouncementBody) -> Result<Self> {
        if body.node_id != identity.node_id() || body.public_key != identity.public_key() {
            return Err(ProtoError::IdentityMismatch {
                expected: identity.node_id().to_hex(),
                actual: body.node_id.to_hex(),
            });
        }
        Self::validate_bounds(&body)?;
        let raw = postcard::to_allocvec(&body)
            .map_err(|e| ProtoError::Malformed(e.to_string()))?;
        if raw.len() > MAX_ANNOUNCEMENT_BYTES {
            return Err(ProtoError::FrameTooLarge {
                size: raw.len(),
                max: MAX_ANNOUNCEMENT_BYTES,
            });
        }
        let sig = identity.sign_domain(ANNOUNCE_SIGN_DOMAIN, &raw);
        Ok(Self {
            body,
            signature: sig.to_vec(),
        })
    }

    pub fn validate_bounds(body: &NodeAnnouncementBody) -> Result<()> {
        if !body.roles.participant {
            return Err(ProtoError::BoundViolated("participant role must be true"));
        }
        if body.roles.exit && body.exit_policy.is_none() {
            return Err(ProtoError::BoundViolated(
                "exit role requires explicit exit_policy",
            ));
        }
        if body.transports.len() > MAX_TRANSPORTS_PER_NODE {
            return Err(ProtoError::BoundViolated("too many transport endpoints"));
        }
        for ep in &body.transports {
            if ep.addr.is_empty() || ep.addr.len() > 128 {
                return Err(ProtoError::BoundViolated("invalid endpoint address length"));
            }
            if ep.mtu < 576 || ep.mtu > 9000 {
                return Err(ProtoError::BoundViolated("invalid endpoint MTU"));
            }
        }
        if let Some(ep) = &body.exit_policy {
            if ep.allowed_ports.len() > 64 || ep.denied_ports.len() > 64 {
                return Err(ProtoError::BoundViolated("port list too long"));
            }
            if ep.region_hint.len() > 64 {
                return Err(ProtoError::BoundViolated("region_hint too long"));
            }
        }
        if body.expires_at_secs <= body.issued_at_secs {
            return Err(ProtoError::Expired);
        }
        if body.expires_at_secs - body.issued_at_secs > MAX_ANNOUNCEMENT_TTL_SECS {
            return Err(ProtoError::BoundViolated("announcement TTL exceeds limit"));
        }
        Ok(())
    }

    /// Verify protocol compatibility, structural bounds, expiration, and Ed25519 signature.
    pub fn verify(&self, now_secs: u64) -> Result<()> {
        if !ProtocolVersion::CURRENT.is_compatible_with(self.body.version) {
            return Err(ProtoError::IncompatibleVersion {
                local: ProtocolVersion::CURRENT,
                remote: self.body.version,
            });
        }
        Self::validate_bounds(&self.body)?;
        if now_secs >= self.body.expires_at_secs {
            return Err(ProtoError::Expired);
        }
        if self.body.issued_at_secs > now_secs.saturating_add(MAX_CLOCK_SKEW_SECS) {
            return Err(ProtoError::Expired);
        }
        if self.signature.len() != 64 {
            return Err(ProtoError::InvalidSignature);
        }
        let mut sig_arr = [0u8; 64];
        sig_arr.copy_from_slice(&self.signature);
        let raw = postcard::to_allocvec(&self.body)
            .map_err(|e| ProtoError::Malformed(e.to_string()))?;
        if raw.len() > MAX_ANNOUNCEMENT_BYTES {
            return Err(ProtoError::FrameTooLarge {
                size: raw.len(),
                max: MAX_ANNOUNCEMENT_BYTES,
            });
        }
        verify_for_node(
            self.body.node_id,
            &self.body.public_key,
            ANNOUNCE_SIGN_DOMAIN,
            &raw,
            &sig_arr,
        )
    }
}

/// Neighbor-level authentication hello exchanged immediately upon opening a transport link.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NeighborHello {
    pub version: ProtocolVersion,
    pub node_id: NodeId,
    pub public_key: [u8; 32],
    pub capabilities: Capabilities,
    pub roles: RoleFlags,
    pub nonce: [u8; 16],
    pub timestamp_secs: u64,
    /// True if the peer is connecting on a Transit-class link (never allowed on metered underlay).
    pub transit_channel: bool,
    pub signature: Vec<u8>,
}

impl NeighborHello {
    pub fn sign(
        identity: &NodeIdentity,
        capabilities: Capabilities,
        roles: RoleFlags,
        nonce: [u8; 16],
        timestamp_secs: u64,
        transit_channel: bool,
    ) -> Result<Self> {
        let mut hello = Self {
            version: ProtocolVersion::CURRENT,
            node_id: identity.node_id(),
            public_key: identity.public_key(),
            capabilities,
            roles,
            nonce,
            timestamp_secs,
            transit_channel,
            signature: Vec::new(),
        };
        let bytes = hello.signing_bytes()?;
        hello.signature = identity.sign_domain(HELLO_SIGN_DOMAIN, &bytes).to_vec();
        Ok(hello)
    }

    fn signing_bytes(&self) -> Result<Vec<u8>> {
        let tuple = (
            self.version,
            self.node_id,
            self.public_key,
            self.capabilities,
            self.roles,
            self.nonce,
            self.timestamp_secs,
            self.transit_channel,
        );
        postcard::to_allocvec(&tuple).map_err(|e| ProtoError::Malformed(e.to_string()))
    }

    pub fn verify(&self, now_secs: u64) -> Result<ProtocolVersion> {
        let negotiated = ProtocolVersion::CURRENT
            .negotiated(self.version)
            .ok_or(ProtoError::IncompatibleVersion {
                local: ProtocolVersion::CURRENT,
                remote: self.version,
            })?;
        if self.timestamp_secs.abs_diff(now_secs) > MAX_CLOCK_SKEW_SECS {
            return Err(ProtoError::Expired);
        }
        if self.signature.len() != 64 {
            return Err(ProtoError::InvalidSignature);
        }
        let mut sig = [0u8; 64];
        sig.copy_from_slice(&self.signature);
        let bytes = self.signing_bytes()?;
        verify_for_node(
            self.node_id,
            &self.public_key,
            HELLO_SIGN_DOMAIN,
            &bytes,
            &sig,
        )?;
        Ok(negotiated)
    }
}

/// Compact peer contact shared during bounded Peer Exchange (PEX).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PeerContact {
    pub node_id: NodeId,
    pub roles: RoleFlags,
    pub endpoints: Vec<TransportEndpoint>,
}

/// Outer wire frame exchanged between adjacent neighbors over QUIC or TLS/TCP.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum WireFrame {
    Hello(NeighborHello),
    Announce {
        hop_limit: u8,
        announcement: NodeAnnouncement,
    },
    PeerExchangeReq {
        max_peers: u8,
    },
    PeerExchangeResp {
        peers: Vec<PeerContact>,
    },
    /// Bounded route discovery request with explicit visited set for loop prevention.
    RouteFind {
        query_id: [u8; 16],
        origin: NodeId,
        target: NodeId,
        hop_limit: u8,
        visited: Vec<NodeId>,
    },
    /// Bounded route discovery reply returning the discovered hop path.
    RouteFound {
        query_id: [u8; 16],
        origin: NodeId,
        target: NodeId,
        path: Vec<NodeId>,
        target_announcement: Option<NodeAnnouncement>,
    },
    /// Relayed end-to-end encrypted packet. Intermediate relays MUST NOT decrypt
    /// or inspect `ciphertext`; they only read routing envelope fields.
    RelayPacket {
        packet_id: [u8; 12],
        src: NodeId,
        dst: NodeId,
        hop_limit: u8,
        /// Optional source-routed remaining relay hops (excluding `src`, ending with `dst`).
        next_hops: Vec<NodeId>,
        session_id: [u8; 16],
        traffic_class: TrafficClass,
        /// E2E handshake or AEAD-protected ciphertext.
        ciphertext: Vec<u8>,
    },
    /// Link-level keepalive (rate-limited in Economy profile).
    Keepalive {
        seq: u64,
        timestamp_ms: u64,
    },
    KeepaliveAck {
        seq: u64,
        echo_timestamp_ms: u64,
    },
}

impl WireFrame {
    /// Encode frame with strict size enforcement.
    pub fn encode(&self) -> Result<Vec<u8>> {
        self.validate_bounds()?;
        let bytes =
            postcard::to_allocvec(self).map_err(|e| ProtoError::Malformed(e.to_string()))?;
        if bytes.len() > MAX_WIRE_FRAME_BYTES {
            return Err(ProtoError::FrameTooLarge {
                size: bytes.len(),
                max: MAX_WIRE_FRAME_BYTES,
            });
        }
        Ok(bytes)
    }

    /// Decode frame fail-closed with size and structural bound checks.
    pub fn decode(bytes: &[u8]) -> Result<Self> {
        if bytes.is_empty() {
            return Err(ProtoError::Malformed("empty wire frame".into()));
        }
        if bytes.len() > MAX_WIRE_FRAME_BYTES {
            return Err(ProtoError::FrameTooLarge {
                size: bytes.len(),
                max: MAX_WIRE_FRAME_BYTES,
            });
        }
        let frame: Self = crate::decode_record(bytes, MAX_WIRE_FRAME_BYTES)?;
        frame.validate_bounds()?;
        Ok(frame)
    }

    pub fn validate_bounds(&self) -> Result<()> {
        match self {
            WireFrame::Hello(_) | WireFrame::Keepalive { .. } | WireFrame::KeepaliveAck { .. } => {
                Ok(())
            }
            WireFrame::Announce {
                hop_limit,
                announcement,
            } => {
                if *hop_limit as usize > MAX_PATH_HOPS {
                    return Err(ProtoError::BoundViolated("announce hop_limit too high"));
                }
                NodeAnnouncement::validate_bounds(&announcement.body)
            }
            WireFrame::PeerExchangeReq { max_peers } => {
                if *max_peers as usize > MAX_PEX_PEERS {
                    return Err(ProtoError::BoundViolated("pex request exceeds limit"));
                }
                Ok(())
            }
            WireFrame::PeerExchangeResp { peers } => {
                if peers.len() > MAX_PEX_PEERS {
                    return Err(ProtoError::BoundViolated("pex response exceeds limit"));
                }
                for p in peers {
                    if p.endpoints.len() > MAX_TRANSPORTS_PER_NODE {
                        return Err(ProtoError::BoundViolated("pex peer has too many endpoints"));
                    }
                }
                Ok(())
            }
            WireFrame::RouteFind {
                hop_limit, visited, ..
            } => {
                if *hop_limit as usize > MAX_PATH_HOPS || visited.len() > MAX_PATH_HOPS + 1 {
                    return Err(ProtoError::BoundViolated("route_find hop bound exceeded"));
                }
                // Check for loops already in visited
                for (i, node) in visited.iter().enumerate() {
                    if visited[i + 1..].contains(node) {
                        return Err(ProtoError::BoundViolated("loop in route_find visited list"));
                    }
                }
                Ok(())
            }
            WireFrame::RouteFound { path, .. } => {
                if path.len() > MAX_PATH_HOPS + 2 {
                    return Err(ProtoError::BoundViolated("route_found path too long"));
                }
                for (i, node) in path.iter().enumerate() {
                    if path[i + 1..].contains(node) {
                        return Err(ProtoError::BoundViolated("loop in route_found path"));
                    }
                }
                Ok(())
            }
            WireFrame::RelayPacket {
                hop_limit,
                next_hops,
                ciphertext,
                ..
            } => {
                if *hop_limit as usize > MAX_PATH_HOPS + 1 {
                    return Err(ProtoError::BoundViolated("relay hop_limit too high"));
                }
                if next_hops.len() > MAX_PATH_HOPS + 1 {
                    return Err(ProtoError::BoundViolated("next_hops exceeds limit"));
                }
                if ciphertext.is_empty() || ciphertext.len() > MAX_WIRE_FRAME_BYTES - 256 {
                    return Err(ProtoError::BoundViolated("invalid ciphertext length"));
                }
                Ok(())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::DEFAULT_SAFE_MTU;

    #[test]
    fn signed_announcement_verifies_and_rejects_tampering_and_expiry() {
        let id = NodeIdentity::from_seed([7u8; 32]).unwrap();
        let body = NodeAnnouncementBody {
            version: ProtocolVersion::CURRENT,
            node_id: id.node_id(),
            public_key: id.public_key(),
            seq_no: 1,
            issued_at_secs: 1_700_000_000,
            expires_at_secs: 1_700_000_300,
            capabilities: Capabilities::new(
                Capabilities::PARTICIPANT | Capabilities::RELAY | Capabilities::QUIC_DATAGRAM,
            ),
            roles: RoleFlags::RELAY_NODE,
            transports: vec![TransportEndpoint {
                kind: TransportKind::QuicDatagram,
                addr: "127.0.0.1:9001".into(),
                mtu: DEFAULT_SAFE_MTU,
            }],
            exit_policy: None,
            advertised_capacity_hint_kbps: Some(50_000),
        };
        let mut ann = NodeAnnouncement::sign(&id, body).unwrap();
        assert!(ann.verify(1_700_000_100).is_ok());
        assert_eq!(ann.verify(1_700_000_301), Err(ProtoError::Expired));

        // Tamper role to falsely claim exit
        ann.body.roles.exit = true;
        ann.body.exit_policy = Some(ExitPolicySummary::default());
        assert_eq!(ann.verify(1_700_000_100), Err(ProtoError::InvalidSignature));
    }

    #[test]
    fn wire_frame_rejects_oversized_and_loops() {
        let n1 = NodeIdentity::from_seed([1; 32]).unwrap().node_id();
        let n2 = NodeIdentity::from_seed([2; 32]).unwrap().node_id();
        let loop_frame = WireFrame::RouteFind {
            query_id: [9; 16],
            origin: n1,
            target: n2,
            hop_limit: 2,
            visited: vec![n1, n2, n1],
        };
        assert_eq!(
            loop_frame.encode(),
            Err(ProtoError::BoundViolated("loop in route_find visited list"))
        );

        let oversized = vec![0u8; MAX_WIRE_FRAME_BYTES + 1];
        assert!(matches!(
            WireFrame::decode(&oversized),
            Err(ProtoError::FrameTooLarge { .. })
        ));
    }
}
