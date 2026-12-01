//! End-to-End (E2E) authenticated session encryption between any two Keystone participants
//! (including client <-> exit and client <-> home node).
//!
//! # Cryptographic Profile (KNP-E2E-v1)
//! - Ephemeral key agreement: X25519 (RFC 7748) via `ring::agreement`
//! - Endpoint authentication: Ed25519 (RFC 8032) via `ring::signature`
//! - Key derivation & ratchet: HKDF-SHA256 (RFC 5869) via `ring::hkdf`
//! - AEAD: ChaCha20-Poly1305 (RFC 8439) via `ring::aead`
//! - Replay protection: 64-packet sliding window per directional key epoch
//!
//! Intermediate relays forward opaque ciphertext bytes and NEVER receive E2E keys.

use std::time::{Duration, Instant};

use ring::aead::{self, Aad, LessSafeKey, Nonce, UnboundKey, CHACHA20_POLY1305};
use ring::agreement::{self, EphemeralPrivateKey, UnparsedPublicKey, X25519};
use ring::digest;
use ring::hkdf;
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use zeroize::{Zeroize, Zeroizing};

use crate::identity::{verify_for_node, NodeId, NodeIdentity};
use crate::{Capabilities, ProtoError, ProtocolVersion, Result, MAX_E2E_PAYLOAD_BYTES};

const HANDSHAKE_INIT_DOMAIN: &[u8] = b"keystone:e2e-init:v1";
const HANDSHAKE_RESP_DOMAIN: &[u8] = b"keystone:e2e-resp:v1";
const KEY_INFO_I2R: &[u8] = b"keystone:e2e-k-i2r:v1";
const KEY_INFO_R2I: &[u8] = b"keystone:e2e-k-r2i:v1";
const KEY_INFO_REKEY: &[u8] = b"keystone:e2e-rekey:v1";

/// Default packet threshold for automatic key rotation.
pub const DEFAULT_REKEY_AFTER_PACKETS: u64 = 1 << 20;
const REKEY_AFTER_AGE: Duration = Duration::from_secs(3600);
const PREVIOUS_EPOCH_GRACE: Duration = Duration::from_secs(120);

/// Outer packet type inside `WireFrame::RelayPacket::ciphertext`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum E2eEnvelope {
    HandshakeInit(E2eHandshakeInit),
    HandshakeResp(E2eHandshakeResp),
    Data {
        epoch: u32,
        counter: u64,
        flags: u8,
        ciphertext: Vec<u8>,
    },
}

impl E2eEnvelope {
    pub fn encode(&self) -> Result<Vec<u8>> {
        postcard::to_allocvec(self).map_err(|e| ProtoError::Malformed(e.to_string()))
    }

    pub fn decode(bytes: &[u8]) -> Result<Self> {
        crate::decode_record(bytes, MAX_E2E_PAYLOAD_BYTES + 64)
    }
}

/// First handshake flight: Initiator -> Responder.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct E2eHandshakeInit {
    pub session_id: [u8; 16],
    pub version: ProtocolVersion,
    pub capabilities: Capabilities,
    pub initiator_id: NodeId,
    pub initiator_pubkey: [u8; 32],
    pub target_id: NodeId,
    pub initiator_ephemeral_x25519: [u8; 32],
    pub initiator_nonce: [u8; 16],
    pub signature: Vec<u8>,
}

/// Second handshake flight: Responder -> Initiator.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct E2eHandshakeResp {
    pub session_id: [u8; 16],
    pub negotiated_version: ProtocolVersion,
    pub negotiated_capabilities: Capabilities,
    pub responder_id: NodeId,
    pub responder_pubkey: [u8; 32],
    pub responder_ephemeral_x25519: [u8; 32],
    pub responder_nonce: [u8; 16],
    pub signature: Vec<u8>,
}

/// Authenticated plaintext payloads transported inside `E2eEnvelope::Data`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum E2eInnerMessage {
    /// End-to-end probe (relays cannot forge or answer this).
    ProbeReq {
        probe_id: u64,
        sent_ms: u64,
        pad_bytes: u16,
    },
    ProbeResp {
        probe_id: u64,
        echo_sent_ms: u64,
    },
    /// Voluntary exit protocol: TCP stream open / ack / data / close.
    ExitOpenTcp {
        flow_id: u64,
        target: String,
        port: u16,
    },
    ExitOpenAck {
        flow_id: u64,
        ok: bool,
        reason: String,
    },
    ExitTcpData {
        flow_id: u64,
        seq: u64,
        data: Vec<u8>,
    },
    ExitTcpClose {
        flow_id: u64,
        reason: String,
    },
    /// Voluntary exit protocol: UDP datagram (carried over QUIC DATAGRAM when available).
    ExitUdpDatagram {
        flow_id: u64,
        target: String,
        port: u16,
        data: Vec<u8>,
    },
    /// Voluntary exit protocol: DNS query & wire response (prevents local ISP DNS leaks).
    ExitDnsQuery {
        req_id: u64,
        wire_query: Vec<u8>,
    },
    ExitDnsResponse {
        req_id: u64,
        ok: bool,
        wire_response: Vec<u8>,
        error: String,
    },
    /// Direct participant-to-participant application data (e.g. home node access).
    PeerData {
        channel_id: u32,
        data: Vec<u8>,
    },
    /// Raw Layer-3 IPv4/IPv6 packet for TUN mode.
    IpPacket {
        ip_version: u8,
        packet: Vec<u8>,
    },
    /// Explicit key rotation notification.
    RekeyNotice {
        new_epoch: u32,
    },
    /// Response only. A late datagram with no waiter is discarded.
    ExitUdpReply {
        flow_id: u64,
        data: Vec<u8>,
    },
    /// Clean end after exactly next_seq data records in this direction.
    ExitTcpFinish {
        flow_id: u64,
        next_seq: u64,
    },
    /// A client packet from its assigned inner address to an Internet destination.
    ExitIpRequest {
        ip_version: u8,
        packet: Vec<u8>,
    },
    /// A reply to an admitted request or a validated packet-too-big notification.
    ExitIpReply {
        ip_version: u8,
        packet: Vec<u8>,
    },
}

impl E2eInnerMessage {
    fn check_profile(&self, caps: Capabilities) -> Result<()> {
        if matches!(
            self,
            Self::ExitOpenTcp { .. }
                | Self::ExitOpenAck { .. }
                | Self::ExitTcpData { .. }
                | Self::ExitTcpClose { .. }
                | Self::ExitTcpFinish { .. }
                | Self::ExitUdpDatagram { .. }
                | Self::ExitUdpReply { .. }
        ) && !caps.contains(Capabilities::EXIT_FLOW_V2)
        {
            return Err(ProtoError::BoundViolated(
                "negotiated exit flow profile required",
            ));
        }
        if matches!(self, Self::ExitIpRequest { .. } | Self::ExitIpReply { .. })
            && !caps.contains(Capabilities::EXIT_IP_TUN)
        {
            return Err(ProtoError::BoundViolated(
                "negotiated IP exit profile required",
            ));
        }
        Ok(())
    }
}

/// Sliding 64-packet anti-replay window.
#[derive(Debug, Clone, Default)]
pub struct ReplayWindow {
    highest: u64,
    bitmap: u64,
    initialized: bool,
}

impl ReplayWindow {
    pub fn check_and_record(&mut self, counter: u64) -> bool {
        if !self.initialized {
            self.initialized = true;
            self.highest = counter;
            self.bitmap = 1;
            return true;
        }
        if counter > self.highest {
            let diff = counter - self.highest;
            if diff >= 64 {
                self.bitmap = 1;
            } else {
                self.bitmap = (self.bitmap << diff) | 1;
            }
            self.highest = counter;
            true
        } else {
            let diff = self.highest - counter;
            if diff >= 64 {
                return false;
            }
            let mask = 1u64 << diff;
            if (self.bitmap & mask) != 0 {
                return false;
            }
            self.bitmap |= mask;
            true
        }
    }
}

struct EpochKeys {
    send_key: LessSafeKey,
    receive: ReceiveEpoch,
}

struct ReceiveEpoch {
    epoch: u32,
    key: LessSafeKey,
    replay: ReplayWindow,
}

/// Active end-to-end encrypted session bound to the verified `remote_id`.
pub struct E2eSession {
    pub session_id: [u8; 16],
    pub local_id: NodeId,
    pub remote_id: NodeId,
    pub negotiated_version: ProtocolVersion,
    pub negotiated_capabilities: Capabilities,
    is_initiator: bool,
    current: EpochKeys,
    previous: Option<ReceiveEpoch>,
    rekey_secret: [u8; 32],
    send_counter: u64,
    rekey_after_packets: u64,
    epoch_started_at: Instant,
}

impl Drop for E2eSession {
    fn drop(&mut self) {
        self.rekey_secret.zeroize();
    }
}

/// Initiator handshake state awaiting `E2eHandshakeResp`.
pub struct E2eHandshakeInitiator {
    ephemeral: Option<EphemeralPrivateKey>,
    init_msg: E2eHandshakeInit,
    local_id: NodeId,
    expected_target: NodeId,
    local_caps: Capabilities,
}

impl E2eHandshakeInitiator {
    pub fn start(
        identity: &NodeIdentity,
        target_id: NodeId,
        capabilities: Capabilities,
    ) -> Result<(Self, E2eHandshakeInit)> {
        let rng = SystemRandom::new();
        let mut session_id = [0u8; 16];
        let mut nonce = [0u8; 16];
        rng.fill(&mut session_id)
            .map_err(|_| ProtoError::CryptoFailure)?;
        rng.fill(&mut nonce)
            .map_err(|_| ProtoError::CryptoFailure)?;

        let ephemeral =
            EphemeralPrivateKey::generate(&X25519, &rng).map_err(|_| ProtoError::CryptoFailure)?;
        let eph_pub_bytes = ephemeral
            .compute_public_key()
            .map_err(|_| ProtoError::CryptoFailure)?;
        let mut eph_pub = [0u8; 32];
        eph_pub.copy_from_slice(eph_pub_bytes.as_ref());

        let mut init_msg = E2eHandshakeInit {
            session_id,
            version: ProtocolVersion::CURRENT,
            capabilities,
            initiator_id: identity.node_id(),
            initiator_pubkey: identity.public_key(),
            target_id,
            initiator_ephemeral_x25519: eph_pub,
            initiator_nonce: nonce,
            signature: Vec::new(),
        };
        let transcript = init_transcript(&init_msg)?;
        init_msg.signature = identity
            .sign_domain(HANDSHAKE_INIT_DOMAIN, &transcript)
            .to_vec();

        Ok((
            Self {
                ephemeral: Some(ephemeral),
                init_msg: init_msg.clone(),
                local_id: identity.node_id(),
                expected_target: target_id,
                local_caps: capabilities,
            },
            init_msg,
        ))
    }

    pub fn finish(mut self, resp: &E2eHandshakeResp) -> Result<E2eSession> {
        self.try_finish(resp)
    }

    /// Keep a pending exchange usable after an unauthenticated response. The
    /// ephemeral key is consumed only once the expected peer signs the transcript.
    pub fn try_finish(&mut self, resp: &E2eHandshakeResp) -> Result<E2eSession> {
        if resp.session_id != self.init_msg.session_id {
            return Err(ProtoError::DowngradeDetected);
        }
        if resp.responder_id != self.expected_target {
            return Err(ProtoError::IdentityMismatch {
                expected: self.expected_target.to_hex(),
                actual: resp.responder_id.to_hex(),
            });
        }
        let expected_ver = ProtocolVersion::CURRENT
            .negotiated(resp.negotiated_version)
            .ok_or(ProtoError::IncompatibleVersion {
                local: ProtocolVersion::CURRENT,
                remote: resp.negotiated_version,
            })?;
        if expected_ver != resp.negotiated_version {
            return Err(ProtoError::DowngradeDetected);
        }
        // Capabilities negotiated must be a subset of what we offered.
        if (resp.negotiated_capabilities.bits() & !self.local_caps.bits()) != 0 {
            return Err(ProtoError::DowngradeDetected);
        }
        if resp.signature.len() != 64 {
            return Err(ProtoError::InvalidSignature);
        }
        let mut sig = [0u8; 64];
        sig.copy_from_slice(&resp.signature);
        let full_transcript = full_transcript_hash(&self.init_msg, resp)?;
        verify_for_node(
            self.expected_target,
            &resp.responder_pubkey,
            HANDSHAKE_RESP_DOMAIN,
            &full_transcript,
            &sig,
        )?;

        let peer_eph = UnparsedPublicKey::new(&X25519, &resp.responder_ephemeral_x25519);
        let mut salt = [0u8; 32];
        salt[..16].copy_from_slice(&self.init_msg.initiator_nonce);
        salt[16..].copy_from_slice(&resp.responder_nonce);

        let (k_i2r, k_r2i, rekey_secret) = agreement::agree_ephemeral(
            self.ephemeral.take().ok_or(ProtoError::CryptoFailure)?,
            &peer_eph,
            |shared_secret| derive_epoch_keys(shared_secret, &salt, &full_transcript, 0),
        )
        .map_err(|_| ProtoError::CryptoFailure)??;

        E2eSession::from_keys(
            self.init_msg.session_id,
            self.local_id,
            resp.responder_id,
            resp.negotiated_version,
            resp.negotiated_capabilities,
            true,
            k_i2r,
            k_r2i,
            rekey_secret,
        )
    }
}

/// Responder side of the 2-flight E2E handshake.
pub fn respond_e2e_handshake(
    identity: &NodeIdentity,
    local_capabilities: Capabilities,
    init: &E2eHandshakeInit,
) -> Result<(E2eSession, E2eHandshakeResp)> {
    if init.target_id != identity.node_id() {
        return Err(ProtoError::IdentityMismatch {
            expected: identity.node_id().to_hex(),
            actual: init.target_id.to_hex(),
        });
    }
    let negotiated_version = ProtocolVersion::CURRENT.negotiated(init.version).ok_or(
        ProtoError::IncompatibleVersion {
            local: ProtocolVersion::CURRENT,
            remote: init.version,
        },
    )?;
    if init.signature.len() != 64 {
        return Err(ProtoError::InvalidSignature);
    }
    let mut sig = [0u8; 64];
    sig.copy_from_slice(&init.signature);
    let init_bytes = init_transcript(init)?;
    verify_for_node(
        init.initiator_id,
        &init.initiator_pubkey,
        HANDSHAKE_INIT_DOMAIN,
        &init_bytes,
        &sig,
    )?;

    let rng = SystemRandom::new();
    let mut resp_nonce = [0u8; 16];
    rng.fill(&mut resp_nonce)
        .map_err(|_| ProtoError::CryptoFailure)?;
    let ephemeral =
        EphemeralPrivateKey::generate(&X25519, &rng).map_err(|_| ProtoError::CryptoFailure)?;
    let eph_pub_bytes = ephemeral
        .compute_public_key()
        .map_err(|_| ProtoError::CryptoFailure)?;
    let mut eph_pub = [0u8; 32];
    eph_pub.copy_from_slice(eph_pub_bytes.as_ref());

    let negotiated_capabilities = local_capabilities.intersect(init.capabilities);
    let mut resp = E2eHandshakeResp {
        session_id: init.session_id,
        negotiated_version,
        negotiated_capabilities,
        responder_id: identity.node_id(),
        responder_pubkey: identity.public_key(),
        responder_ephemeral_x25519: eph_pub,
        responder_nonce: resp_nonce,
        signature: Vec::new(),
    };
    let full_transcript = full_transcript_hash(init, &resp)?;
    resp.signature = identity
        .sign_domain(HANDSHAKE_RESP_DOMAIN, &full_transcript)
        .to_vec();

    let peer_eph = UnparsedPublicKey::new(&X25519, &init.initiator_ephemeral_x25519);
    let mut salt = [0u8; 32];
    salt[..16].copy_from_slice(&init.initiator_nonce);
    salt[16..].copy_from_slice(&resp.responder_nonce);

    let (k_i2r, k_r2i, rekey_secret) =
        agreement::agree_ephemeral(ephemeral, &peer_eph, |shared_secret| {
            derive_epoch_keys(shared_secret, &salt, &full_transcript, 0)
        })
        .map_err(|_| ProtoError::CryptoFailure)??;

    let session = E2eSession::from_keys(
        init.session_id,
        identity.node_id(),
        init.initiator_id,
        negotiated_version,
        negotiated_capabilities,
        false,
        k_r2i,
        k_i2r,
        rekey_secret,
    )?;

    Ok((session, resp))
}

impl E2eSession {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn from_keys(
        session_id: [u8; 16],
        local_id: NodeId,
        remote_id: NodeId,
        negotiated_version: ProtocolVersion,
        negotiated_capabilities: Capabilities,
        is_initiator: bool,
        mut send_raw: [u8; 32],
        mut recv_raw: [u8; 32],
        rekey_secret: [u8; 32],
    ) -> Result<Self> {
        let send_key = LessSafeKey::new(
            UnboundKey::new(&CHACHA20_POLY1305, &send_raw)
                .map_err(|_| ProtoError::CryptoFailure)?,
        );
        let recv_key = LessSafeKey::new(
            UnboundKey::new(&CHACHA20_POLY1305, &recv_raw)
                .map_err(|_| ProtoError::CryptoFailure)?,
        );
        send_raw.zeroize();
        recv_raw.zeroize();
        Ok(Self {
            session_id,
            local_id,
            remote_id,
            negotiated_version,
            negotiated_capabilities,
            is_initiator,
            current: EpochKeys {
                send_key,
                receive: ReceiveEpoch {
                    epoch: 0,
                    key: recv_key,
                    replay: ReplayWindow::default(),
                },
            },
            previous: None,
            rekey_secret,
            send_counter: 0,
            rekey_after_packets: DEFAULT_REKEY_AFTER_PACKETS,
            epoch_started_at: Instant::now(),
        })
    }

    pub fn set_rekey_after_packets(&mut self, packets: u64) {
        self.rekey_after_packets = packets.max(1);
    }

    pub fn epoch(&self) -> u32 {
        self.current.receive.epoch
    }

    /// Ratchet forward to `epoch + 1` using HKDF-SHA256 over the current `rekey_secret`.
    /// Keeps the previous receive key briefly for in-flight reordered packets.
    pub fn rotate_keys(&mut self) -> Result<u32> {
        let (keys, secret) = self.next_epoch_keys()?;
        self.install_epoch(keys, secret);
        Ok(self.epoch())
    }

    fn next_epoch_keys(&self) -> Result<(EpochKeys, Zeroizing<[u8; 32]>)> {
        let next_epoch = self
            .epoch()
            .checked_add(1)
            .ok_or(ProtoError::CryptoFailure)?;
        let (k_i2r, k_r2i, mut next_secret) =
            derive_epoch_keys(&self.rekey_secret, &self.session_id, &[], next_epoch)?;
        let pending_secret = Zeroizing::new(next_secret);
        next_secret.zeroize();
        let (mut send_raw, mut recv_raw) = if self.is_initiator {
            (k_i2r, k_r2i)
        } else {
            (k_r2i, k_i2r)
        };
        let next_keys = EpochKeys {
            send_key: LessSafeKey::new(
                UnboundKey::new(&CHACHA20_POLY1305, &send_raw)
                    .map_err(|_| ProtoError::CryptoFailure)?,
            ),
            receive: ReceiveEpoch {
                epoch: next_epoch,
                key: LessSafeKey::new(
                    UnboundKey::new(&CHACHA20_POLY1305, &recv_raw)
                        .map_err(|_| ProtoError::CryptoFailure)?,
                ),
                replay: ReplayWindow::default(),
            },
        };
        send_raw.zeroize();
        recv_raw.zeroize();
        Ok((next_keys, pending_secret))
    }

    fn install_epoch(&mut self, next_keys: EpochKeys, next_secret: Zeroizing<[u8; 32]>) {
        self.rekey_secret.zeroize();
        self.rekey_secret.copy_from_slice(&next_secret[..]);
        let old = std::mem::replace(&mut self.current, next_keys);
        self.previous = Some(old.receive);
        self.send_counter = 0;
        self.epoch_started_at = Instant::now();
    }

    fn discard_expired_previous_epoch(&mut self) {
        if self.previous.is_some() && self.epoch_started_at.elapsed() >= PREVIOUS_EPOCH_GRACE {
            self.previous = None;
        }
    }

    /// Encrypt and authenticate an inner message for the remote participant.
    pub fn seal(&mut self, msg: &E2eInnerMessage) -> Result<E2eEnvelope> {
        self.discard_expired_previous_epoch();
        msg.check_profile(self.negotiated_capabilities)?;
        let epoch_aged = self
            .negotiated_capabilities
            .contains(Capabilities::KEY_ROTATION)
            && self.epoch_started_at.elapsed() >= REKEY_AFTER_AGE;
        if self.send_counter >= self.rekey_after_packets || epoch_aged {
            self.rotate_keys()?;
        }
        let mut plaintext =
            postcard::to_allocvec(msg).map_err(|e| ProtoError::Malformed(e.to_string()))?;
        if plaintext.len() > MAX_E2E_PAYLOAD_BYTES {
            return Err(ProtoError::FrameTooLarge {
                size: plaintext.len(),
                max: MAX_E2E_PAYLOAD_BYTES,
            });
        }
        let epoch = self.epoch();
        let counter = self.send_counter;
        self.send_counter = self
            .send_counter
            .checked_add(1)
            .ok_or(ProtoError::CryptoFailure)?;
        let flags = 0u8;
        let nonce = make_nonce(epoch, counter);
        let aad_bytes = make_aad(&self.session_id, epoch, counter, flags);
        self.current
            .send_key
            .seal_in_place_append_tag(nonce, Aad::from(&aad_bytes), &mut plaintext)
            .map_err(|_| ProtoError::CryptoFailure)?;
        Ok(E2eEnvelope::Data {
            epoch,
            counter,
            flags,
            ciphertext: plaintext,
        })
    }

    /// Decrypt, verify authentication tag, and enforce anti-replay protection.
    pub fn open(&mut self, env: &E2eEnvelope) -> Result<E2eInnerMessage> {
        self.discard_expired_previous_epoch();
        let (epoch, counter, flags, ciphertext) = match env {
            E2eEnvelope::Data {
                epoch,
                counter,
                flags,
                ciphertext,
            } => (*epoch, *counter, *flags, ciphertext),
            _ => return Err(ProtoError::Malformed("expected E2eEnvelope::Data".into())),
        };
        if ciphertext.len() > MAX_E2E_PAYLOAD_BYTES + aead::MAX_TAG_LEN {
            return Err(ProtoError::FrameTooLarge {
                size: ciphertext.len(),
                max: MAX_E2E_PAYLOAD_BYTES + aead::MAX_TAG_LEN,
            });
        }

        let aad = make_aad(&self.session_id, epoch, counter, flags);
        let current_epoch = self.epoch();
        let mut pending = if current_epoch.checked_add(1) == Some(epoch) {
            Some(self.next_epoch_keys()?)
        } else {
            None
        };
        let keys = if epoch == current_epoch {
            &mut self.current.receive
        } else if let Some((keys, _)) = pending.as_mut() {
            &mut keys.receive
        } else if let Some(keys) = self.previous.as_mut().filter(|keys| keys.epoch == epoch) {
            keys
        } else {
            return Err(ProtoError::DecryptionFailed);
        };
        let mut buf = ciphertext.clone();
        let plaintext = keys
            .key
            .open_in_place(make_nonce(epoch, counter), Aad::from(&aad), &mut buf)
            .map_err(|_| ProtoError::DecryptionFailed)?;
        if !keys.replay.check_and_record(counter) {
            return Err(ProtoError::ReplayDetected { epoch, counter });
        }
        let message: E2eInnerMessage = crate::decode_record(plaintext, MAX_E2E_PAYLOAD_BYTES)?;
        message.check_profile(self.negotiated_capabilities)?;
        if let Some((keys, secret)) = pending {
            self.install_epoch(keys, secret);
        }
        Ok(message)
    }
}

pub(crate) fn derive_epoch_keys(
    ikm: &[u8],
    salt: &[u8],
    context: &[u8],
    epoch: u32,
) -> Result<([u8; 32], [u8; 32], [u8; 32])> {
    let salt = hkdf::Salt::new(hkdf::HKDF_SHA256, salt);
    let prk = salt.extract(ikm);
    let epoch_bytes = epoch.to_be_bytes();

    let k_i2r = expand_32(&prk, &[KEY_INFO_I2R, context, &epoch_bytes])?;
    let k_r2i = expand_32(&prk, &[KEY_INFO_R2I, context, &epoch_bytes])?;
    let rekey = expand_32(&prk, &[KEY_INFO_REKEY, context, &epoch_bytes])?;
    Ok((k_i2r, k_r2i, rekey))
}

struct Len32;
impl hkdf::KeyType for Len32 {
    fn len(&self) -> usize {
        32
    }
}

fn expand_32(prk: &hkdf::Prk, info: &[&[u8]]) -> Result<[u8; 32]> {
    let okm = prk
        .expand(info, Len32)
        .map_err(|_| ProtoError::CryptoFailure)?;
    let mut out = [0u8; 32];
    okm.fill(&mut out).map_err(|_| ProtoError::CryptoFailure)?;
    Ok(out)
}

fn make_nonce(epoch: u32, counter: u64) -> Nonce {
    let mut bytes = [0u8; 12];
    bytes[..4].copy_from_slice(&epoch.to_be_bytes());
    bytes[4..].copy_from_slice(&counter.to_be_bytes());
    Nonce::assume_unique_for_key(bytes)
}

fn make_aad(session_id: &[u8; 16], epoch: u32, counter: u64, flags: u8) -> [u8; 29] {
    let mut aad = [0u8; 29];
    aad[..16].copy_from_slice(session_id);
    aad[16..20].copy_from_slice(&epoch.to_be_bytes());
    aad[20..28].copy_from_slice(&counter.to_be_bytes());
    aad[28] = flags;
    aad
}

fn init_transcript(init: &E2eHandshakeInit) -> Result<Vec<u8>> {
    let tuple = (
        init.session_id,
        init.version,
        init.capabilities,
        init.initiator_id,
        init.initiator_pubkey,
        init.target_id,
        init.initiator_ephemeral_x25519,
        init.initiator_nonce,
    );
    postcard::to_allocvec(&tuple).map_err(|e| ProtoError::Malformed(e.to_string()))
}

fn full_transcript_hash(init: &E2eHandshakeInit, resp: &E2eHandshakeResp) -> Result<[u8; 32]> {
    let init_raw = init_transcript(init)?;
    let resp_raw = postcard::to_allocvec(&(
        resp.session_id,
        resp.negotiated_version,
        resp.negotiated_capabilities,
        resp.responder_id,
        resp.responder_pubkey,
        resp.responder_ephemeral_x25519,
        resp.responder_nonce,
    ))
    .map_err(|e| ProtoError::Malformed(e.to_string()))?;

    let mut ctx = digest::Context::new(&digest::SHA256);
    ctx.update(b"keystone:e2e-transcript:v1");
    ctx.update(&init_raw);
    ctx.update(&resp_raw);
    let d = ctx.finish();
    let mut out = [0u8; 32];
    out.copy_from_slice(d.as_ref());
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn simultaneous_rotation_accepts_reordered_records_until_grace_expires() {
        let initiator_id = NodeIdentity::from_seed([0xA1; 32]).unwrap();
        let responder_id = NodeIdentity::from_seed([0xA2; 32]).unwrap();
        let caps = Capabilities::new(Capabilities::KEY_ROTATION);
        let (handshake, init) =
            E2eHandshakeInitiator::start(&initiator_id, responder_id.node_id(), caps).unwrap();
        let (mut responder, response) = respond_e2e_handshake(&responder_id, caps, &init).unwrap();
        let mut initiator = handshake.finish(&response).unwrap();
        let message = E2eInnerMessage::PeerData {
            channel_id: 1,
            data: vec![42],
        };
        let reordered = initiator.seal(&message).unwrap();
        let expired = initiator.seal(&message).unwrap();
        let reverse_reordered = responder.seal(&message).unwrap();

        assert_eq!(initiator.rotate_keys().unwrap(), 1);
        assert_eq!(responder.rotate_keys().unwrap(), 1);
        assert_eq!(
            responder.open(&initiator.seal(&message).unwrap()).unwrap(),
            message
        );
        assert_eq!(
            initiator.open(&responder.seal(&message).unwrap()).unwrap(),
            message
        );
        assert_eq!(initiator.open(&reverse_reordered).unwrap(), message);
        assert_eq!(responder.open(&reordered).unwrap(), message);
        assert_eq!(
            responder.open(&reordered),
            Err(ProtoError::ReplayDetected {
                epoch: 0,
                counter: 0,
            })
        );

        responder.epoch_started_at -= PREVIOUS_EPOCH_GRACE;
        assert_eq!(responder.open(&expired), Err(ProtoError::DecryptionFailed));
        assert!(responder.previous.is_none());
        assert_eq!(
            responder.open(&initiator.seal(&message).unwrap()).unwrap(),
            message
        );
    }

    #[test]
    fn aged_idle_epoch_ratchets_on_application_send() {
        let local = NodeIdentity::from_seed([0xC1; 32]).unwrap();
        let other = NodeIdentity::from_seed([0xD2; 32]).unwrap();
        let caps = Capabilities::new(Capabilities::KEY_ROTATION);
        let (initiator, init) =
            E2eHandshakeInitiator::start(&local, other.node_id(), caps).unwrap();
        let (mut receiver, response) = respond_e2e_handshake(&other, caps, &init).unwrap();
        let mut sender = initiator.finish(&response).unwrap();
        sender.epoch_started_at -= REKEY_AFTER_AGE;
        let message = E2eInnerMessage::PeerData {
            channel_id: 1,
            data: vec![42],
        };
        let record = sender.seal(&message).unwrap();
        assert_eq!(sender.epoch(), 1);
        assert!(matches!(
            record,
            E2eEnvelope::Data {
                epoch: 1,
                counter: 0,
                ..
            }
        ));
        assert_eq!(receiver.open(&record).unwrap(), message);
        assert_eq!(receiver.epoch(), 1);
    }

    #[test]
    fn e2e_handshake_seal_open_replay_tamper_and_rekey() {
        let client = NodeIdentity::from_seed([0xA1; 32]).unwrap();
        let exit = NodeIdentity::from_seed([0xB2; 32]).unwrap();
        let caps = Capabilities::new(
            Capabilities::PARTICIPANT
                | Capabilities::EXIT_TCP
                | Capabilities::KEY_ROTATION
                | Capabilities::E2E_PROBE,
        );

        let (init_state, init_msg) =
            E2eHandshakeInitiator::start(&client, exit.node_id(), caps).unwrap();
        let (mut exit_sess, resp_msg) = respond_e2e_handshake(&exit, caps, &init_msg).unwrap();
        let mut client_sess = init_state.finish(&resp_msg).unwrap();

        let msg = E2eInnerMessage::ProbeReq {
            probe_id: 42,
            sent_ms: 123_456,
            pad_bytes: 0,
        };
        let env = client_sess.seal(&msg).unwrap();

        // Tampered ciphertext fails before touching replay window
        if let E2eEnvelope::Data {
            epoch,
            counter,
            flags,
            mut ciphertext,
        } = env.clone()
        {
            ciphertext[0] ^= 0xFF;
            let tampered = E2eEnvelope::Data {
                epoch,
                counter,
                flags,
                ciphertext,
            };
            assert_eq!(exit_sess.open(&tampered), Err(ProtoError::DecryptionFailed));
        }

        // A claimed next epoch cannot change either direction before authentication.
        let mut different_epoch = env.clone();
        if let E2eEnvelope::Data { epoch, .. } = &mut different_epoch {
            *epoch += 1;
        }
        assert_eq!(
            exit_sess.open(&different_epoch),
            Err(ProtoError::DecryptionFailed)
        );
        assert_eq!(exit_sess.epoch(), 0);

        // Authentic packet decrypts cleanly
        assert_eq!(exit_sess.open(&env).unwrap(), msg);

        // Exact replay is rejected
        assert_eq!(
            exit_sess.open(&env),
            Err(ProtoError::ReplayDetected {
                epoch: 0,
                counter: 0
            })
        );

        // Automatic key rotation after threshold
        client_sess.set_rekey_after_packets(2);
        let e1 = client_sess
            .seal(&E2eInnerMessage::PeerData {
                channel_id: 1,
                data: b"msg1".to_vec(),
            })
            .unwrap();
        let e2 = client_sess
            .seal(&E2eInnerMessage::PeerData {
                channel_id: 1,
                data: b"msg2".to_vec(),
            })
            .unwrap();
        assert_eq!(client_sess.epoch(), 1);
        // Deliver out-of-order: e2 (epoch 1) before e1 (epoch 0)
        assert!(exit_sess.open(&e2).is_ok());
        assert_eq!(exit_sess.epoch(), 1);
        assert!(exit_sess.open(&e1).is_ok());
    }

    #[test]
    fn exit_flow_extension_preserves_tags_and_requires_negotiation() {
        let client = NodeIdentity::from_seed([1; 32]).unwrap();
        let server = NodeIdentity::from_seed([2; 32]).unwrap();
        let legacy = Capabilities::new(Capabilities::EXIT_UDP | Capabilities::EXIT_TCP);
        let offered = Capabilities::new(legacy.bits() | Capabilities::EXIT_FLOW_V2);
        let (state, init) =
            E2eHandshakeInitiator::start(&client, server.node_id(), offered).unwrap();
        let (mut responder, reply) = respond_e2e_handshake(&server, legacy, &init).unwrap();
        let mut initiator = state.finish(&reply).unwrap();
        let request = E2eInnerMessage::ExitUdpDatagram {
            flow_id: 7,
            target: "x".into(),
            port: 1,
            data: vec![],
        };
        let reply = E2eInnerMessage::ExitUdpReply {
            flow_id: 7,
            data: vec![42],
        };
        let finish = E2eInnerMessage::ExitTcpFinish {
            flow_id: 7,
            next_seq: 2,
        };
        assert_eq!(
            postcard::to_allocvec(&request).unwrap(),
            [6, 7, 1, b'x', 1, 0]
        );
        assert_eq!(postcard::to_allocvec(&reply).unwrap(), [12, 7, 1, 42]);
        assert_eq!(postcard::to_allocvec(&finish).unwrap(), [13, 7, 2]);
        assert!(initiator.seal(&request).is_err());
        assert!(responder.seal(&reply).is_err());
        // Model a legacy sender or a nonconforming peer sending an old request.
        initiator.negotiated_capabilities = offered;
        let bytes = initiator.seal(&request).unwrap();
        assert!(responder.open(&bytes).is_err());
        let plain = E2eInnerMessage::ProbeReq {
            probe_id: 1,
            sent_ms: 2,
            pad_bytes: 0,
        };
        assert_eq!(
            responder.open(&initiator.seal(&plain).unwrap()).unwrap(),
            plain
        );
    }

    #[test]
    fn mitm_wrong_responder_identity_is_rejected() {
        let client = NodeIdentity::from_seed([0x01; 32]).unwrap();
        let intended_exit = NodeIdentity::from_seed([0x02; 32]).unwrap();
        let mitm_relay = NodeIdentity::from_seed([0x03; 32]).unwrap();
        let caps = Capabilities::new(Capabilities::PARTICIPANT | Capabilities::EXIT_TCP);

        let (init_state, mut init_msg) =
            E2eHandshakeInitiator::start(&client, intended_exit.node_id(), caps).unwrap();
        // MITM rewrites target_id to itself -> responder check fails signature
        init_msg.target_id = mitm_relay.node_id();
        assert_eq!(
            respond_e2e_handshake(&mitm_relay, caps, &init_msg).err(),
            Some(ProtoError::InvalidSignature)
        );
        // Even if MITM crafts a fake response with its own key, client rejects identity mismatch
        let fake_resp = E2eHandshakeResp {
            session_id: init_msg.session_id,
            negotiated_version: ProtocolVersion::CURRENT,
            negotiated_capabilities: caps,
            responder_id: mitm_relay.node_id(),
            responder_pubkey: mitm_relay.public_key(),
            responder_ephemeral_x25519: [0x55; 32],
            responder_nonce: [0x66; 16],
            signature: vec![0u8; 64],
        };
        assert!(matches!(
            init_state.finish(&fake_resp),
            Err(ProtoError::IdentityMismatch { .. })
        ));
    }
}
