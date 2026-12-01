//! Keystone Network Protocol (KNP v1) wire format, cryptographic identity,
//! authenticated end-to-end sessions, signed announcements, and release update verification.
//!
//! # Security invariants
//! - No custom cryptographic primitives: Ed25519, X25519, HKDF-SHA256, SHA-256,
//!   and ChaCha20-Poly1305 are provided by `ring`.
//! - Every wire object enforces strict size and count bounds before allocation/processing.
//! - Transport layers cannot forge, decrypt, or alter E2E session traffic.
//! - Protocol version and capability negotiation are cryptographically bound into
//!   the handshake transcript to prevent downgrade attacks.

pub mod identity;
pub mod session;
pub mod update;
pub mod vectors;
pub mod wire;

use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Current Keystone Network Protocol version.
pub const KNP_MAJOR: u16 = 1;
pub const KNP_MINOR: u16 = 0;

/// Hard upper bounds on wire structures to prevent memory/CPU exhaustion.
pub const MAX_WIRE_FRAME_BYTES: usize = 65_536;
pub const MAX_ANNOUNCEMENT_BYTES: usize = 4_096;
pub const MAX_E2E_PAYLOAD_BYTES: usize = 16_384;
pub const MAX_TRANSPORTS_PER_NODE: usize = 8;
pub const MAX_PATH_HOPS: usize = 4;
pub const MAX_PEX_PEERS: usize = 16;
pub const MAX_ANNOUNCEMENT_TTL_SECS: u64 = 600;
pub const MAX_CLOCK_SKEW_SECS: u64 = 120;
pub const DEFAULT_SAFE_MTU: u16 = 1232;

/// Protocol version carried in handshakes and announcements.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct ProtocolVersion {
    pub major: u16,
    pub minor: u16,
}

impl ProtocolVersion {
    pub const CURRENT: Self = Self {
        major: KNP_MAJOR,
        minor: KNP_MINOR,
    };

    /// Compatible if major versions match. Incompatible major changes require
    /// an explicit migration plan and dual-stack negotiation.
    pub fn is_compatible_with(self, other: Self) -> bool {
        self.major == other.major
    }

    pub fn negotiated(self, other: Self) -> Option<Self> {
        if self.major != other.major {
            return None;
        }
        Some(Self {
            major: self.major,
            minor: self.minor.min(other.minor),
        })
    }
}

/// Bitmask of negotiated node and session capabilities.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Serialize, Deserialize)]
pub struct Capabilities(pub u32);

impl Capabilities {
    pub const PARTICIPANT: u32 = 1 << 0;
    pub const RELAY: u32 = 1 << 1;
    pub const EXIT_TCP: u32 = 1 << 2;
    pub const EXIT_UDP: u32 = 1 << 3;
    pub const EXIT_DNS: u32 = 1 << 4;
    pub const QUIC_DATAGRAM: u32 = 1 << 5;
    pub const TLS_TCP: u32 = 1 << 6;
    pub const IPV6: u32 = 1 << 7;
    pub const NAT64: u32 = 1 << 8;
    pub const KEY_ROTATION: u32 = 1 << 9;
    pub const E2E_PROBE: u32 = 1 << 10;
    pub const RAW_IP_TUN: u32 = 1 << 11;
    /// Directional UDP replies, partitioned flow IDs and sequenced TCP completion.
    pub const EXIT_FLOW_V2: u32 = 1 << 12;
    /// Address-bound IP packets to and from an explicitly selected Internet exit.
    pub const EXIT_IP_TUN: u32 = 1 << 13;

    pub const fn new(bits: u32) -> Self {
        Self(bits)
    }

    pub const fn contains(self, flag: u32) -> bool {
        (self.0 & flag) == flag
    }

    pub const fn intersect(self, other: Self) -> Self {
        Self(self.0 & other.0)
    }

    pub const fn bits(self) -> u32 {
        self.0
    }
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum ProtoError {
    #[error("frame exceeds maximum size ({size} > {max})")]
    FrameTooLarge { size: usize, max: usize },
    #[error("malformed wire encoding: {0}")]
    Malformed(String),
    #[error("incompatible protocol version: local {local:?}, remote {remote:?}")]
    IncompatibleVersion {
        local: ProtocolVersion,
        remote: ProtocolVersion,
    },
    #[error("invalid cryptographic signature")]
    InvalidSignature,
    #[error("identity mismatch: expected {expected}, got {actual}")]
    IdentityMismatch { expected: String, actual: String },
    #[error("announcement expired or outside clock skew window")]
    Expired,
    #[error("stale sequence number: {got} <= {known}")]
    StaleSequence { got: u64, known: u64 },
    #[error("replay detected for epoch {epoch} counter {counter}")]
    ReplayDetected { epoch: u32, counter: u64 },
    #[error("aead decryption failed")]
    DecryptionFailed,
    #[error("key derivation or random generation failed")]
    CryptoFailure,
    #[error("bound violated: {0}")]
    BoundViolated(&'static str),
    #[error("downgrade or transcript mismatch detected")]
    DowngradeDetected,
    #[error("update verification failed: {0}")]
    UpdateVerificationFailed(String),
}

pub type Result<T> = std::result::Result<T, ProtoError>;

/// Decode one complete Postcard value within the enclosing protocol's byte budget.
pub(crate) fn decode_record<'a, T: Deserialize<'a>>(bytes: &'a [u8], max: usize) -> Result<T> {
    if bytes.len() > max {
        return Err(ProtoError::FrameTooLarge {
            size: bytes.len(),
            max,
        });
    }
    let (value, rest) =
        postcard::take_from_bytes(bytes).map_err(|e| ProtoError::Malformed(e.to_string()))?;
    if !rest.is_empty() {
        return Err(ProtoError::Malformed("trailing bytes in record".into()));
    }
    Ok(value)
}
