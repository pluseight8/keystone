//! Deterministic protocol test vectors for independent compatible implementations.

use serde::{Deserialize, Serialize};

use crate::identity::NodeIdentity;
use crate::session::{derive_epoch_keys, E2eInnerMessage, E2eSession};
use crate::wire::{
    NodeAnnouncement, NodeAnnouncementBody, RoleFlags, TransportEndpoint, TransportKind,
};
use crate::{Capabilities, ProtocolVersion, Result, DEFAULT_SAFE_MTU};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProtocolTestVectors {
    pub protocol_version: String,
    pub seed_hex: String,
    pub ed25519_public_key_hex: String,
    pub node_id_hex: String,
    pub announcement_postcard_hex: String,
    pub announcement_signature_hex: String,
    pub hkdf_ikm_hex: String,
    pub hkdf_salt_hex: String,
    pub hkdf_context_hex: String,
    pub hkdf_epoch_0_k_i2r_hex: String,
    pub hkdf_epoch_0_k_r2i_hex: String,
    pub hkdf_epoch_0_rekey_hex: String,
    pub probe_data_record_hex: String,
}

/// Generate canonical deterministic KNP v1 test vectors.
pub fn generate_test_vectors() -> Result<ProtocolTestVectors> {
    let seed = [
        0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e,
        0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x1b, 0x1c, 0x1d,
        0x1e, 0x1f,
    ];
    let id = NodeIdentity::from_seed(seed)?;
    let body = NodeAnnouncementBody {
        version: ProtocolVersion::CURRENT,
        node_id: id.node_id(),
        public_key: id.public_key(),
        seq_no: 1,
        issued_at_secs: 1_750_000_000,
        expires_at_secs: 1_750_000_300,
        capabilities: Capabilities::new(
            Capabilities::PARTICIPANT
                | Capabilities::RELAY
                | Capabilities::QUIC_DATAGRAM
                | Capabilities::TLS_TCP
                | Capabilities::KEY_ROTATION
                | Capabilities::E2E_PROBE,
        ),
        roles: RoleFlags::RELAY_NODE,
        transports: vec![TransportEndpoint {
            kind: TransportKind::QuicDatagram,
            addr: "198.51.100.10:4433".into(),
            mtu: DEFAULT_SAFE_MTU,
        }],
        exit_policy: None,
        advertised_capacity_hint_kbps: None,
    };
    let ann = NodeAnnouncement::sign(&id, body)?;
    ann.verify(1_750_000_100)?;
    let ann_bytes = postcard::to_allocvec(&ann).unwrap();

    let ikm = [0x42u8; 32];
    let salt = [0x24u8; 32];
    let context = b"keystone-test-vector-transcript";
    let keys = derive_epoch_keys(&ikm, &salt, context, 0)?;
    let hkdf_epoch_0_k_i2r_hex = hex::encode(&keys.initiator_to_responder[..]);
    let hkdf_epoch_0_k_r2i_hex = hex::encode(&keys.responder_to_initiator[..]);
    let hkdf_epoch_0_rekey_hex = hex::encode(&keys.rekey[..]);

    let session_id = [0x33; 16];
    let responder = NodeIdentity::from_seed([0x22; 32])?;
    let mut session = E2eSession::from_keys(
        session_id,
        id.node_id(),
        responder.node_id(),
        ProtocolVersion::CURRENT,
        Capabilities::new(Capabilities::E2E_PROBE),
        true,
        keys,
    );
    let probe = session.seal(&E2eInnerMessage::ProbeReq {
        probe_id: 7,
        sent_ms: 300,
        pad_bytes: 0,
    })?;
    Ok(ProtocolTestVectors {
        protocol_version: format!(
            "{}.{}",
            ProtocolVersion::CURRENT.major,
            ProtocolVersion::CURRENT.minor
        ),
        seed_hex: hex::encode(seed),
        ed25519_public_key_hex: hex::encode(id.public_key()),
        node_id_hex: id.node_id().to_hex(),
        announcement_postcard_hex: hex::encode(ann_bytes),
        announcement_signature_hex: hex::encode(ann.signature),
        hkdf_ikm_hex: hex::encode(ikm),
        hkdf_salt_hex: hex::encode(salt),
        hkdf_context_hex: hex::encode(context),
        hkdf_epoch_0_k_i2r_hex,
        hkdf_epoch_0_k_r2i_hex,
        hkdf_epoch_0_rekey_hex,
        probe_data_record_hex: hex::encode(probe.encode()?),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_vectors_are_deterministic_and_self_consistent() {
        let v1 = generate_test_vectors().unwrap();
        let frozen: ProtocolTestVectors =
            serde_json::from_str(include_str!("../../../conformance/v1.json")).unwrap();
        assert_eq!(v1, frozen);
        assert_eq!(v1.node_id_hex.len(), 64);
        assert_eq!(v1.ed25519_public_key_hex.len(), 64);
        assert_eq!(v1.announcement_signature_hex.len(), 128);
    }
}
