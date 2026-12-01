//! Cryptographic node identity built on Ed25519 (`ring`) and SHA-256.
//!
//! Every Keystone participant generates its Ed25519 secret key locally.
//! There is no central registry, activation server, or vendor master key.
//! `NodeId = SHA-256("keystone:node-id:v1" || ed25519_public_key_bytes)`.

use std::fmt;

use ring::digest;
use ring::rand::{SecureRandom, SystemRandom};
use ring::signature::{self, Ed25519KeyPair, KeyPair};
use serde::{Deserialize, Serialize};
use zeroize::Zeroize;

use crate::{ProtoError, Result};

const NODE_ID_DOMAIN: &[u8] = b"keystone:node-id:v1";

/// 32-byte global participant identifier derived from an Ed25519 public key.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct NodeId(pub [u8; 32]);

impl NodeId {
    /// Derive the canonical `NodeId` from a 32-byte Ed25519 public key.
    pub fn from_public_key(pubkey: &[u8; 32]) -> Self {
        let mut ctx = digest::Context::new(&digest::SHA256);
        ctx.update(NODE_ID_DOMAIN);
        ctx.update(pubkey);
        let d = ctx.finish();
        let mut out = [0u8; 32];
        out.copy_from_slice(d.as_ref());
        Self(out)
    }

    pub fn to_hex(self) -> String {
        hex::encode(self.0)
    }

    pub fn short_hex(self) -> String {
        hex::encode(&self.0[..6])
    }

    pub fn from_hex(s: &str) -> Result<Self> {
        let bytes =
            hex::decode(s).map_err(|_| ProtoError::Malformed("invalid node_id hex".into()))?;
        if bytes.len() != 32 {
            return Err(ProtoError::Malformed("node_id must be 32 bytes".into()));
        }
        let mut out = [0u8; 32];
        out.copy_from_slice(&bytes);
        Ok(Self(out))
    }

    pub fn as_bytes(&self) -> &[u8; 32] {
        &self.0
    }
}

impl fmt::Display for NodeId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "kn1_{}", hex::encode(&self.0[..8]))
    }
}

impl fmt::Debug for NodeId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "NodeId({})", self.short_hex())
    }
}

/// Local node cryptographic identity. Secret seed is zeroized on drop.
pub struct NodeIdentity {
    seed: [u8; 32],
    keypair: Ed25519KeyPair,
    public_key: [u8; 32],
    node_id: NodeId,
}

impl Drop for NodeIdentity {
    fn drop(&mut self) {
        self.seed.zeroize();
    }
}

impl NodeIdentity {
    /// Generate a fresh random identity using the OS CSPRNG.
    pub fn generate() -> Result<Self> {
        let rng = SystemRandom::new();
        let mut seed = [0u8; 32];
        rng.fill(&mut seed).map_err(|_| ProtoError::CryptoFailure)?;
        Self::from_seed(seed)
    }

    /// Construct an identity from a 32-byte Ed25519 seed (loaded from OS keyring
    /// or deterministic test fixture).
    pub fn from_seed(seed: [u8; 32]) -> Result<Self> {
        let keypair =
            Ed25519KeyPair::from_seed_unchecked(&seed).map_err(|_| ProtoError::CryptoFailure)?;
        let mut public_key = [0u8; 32];
        public_key.copy_from_slice(keypair.public_key().as_ref());
        let node_id = NodeId::from_public_key(&public_key);
        Ok(Self {
            seed,
            keypair,
            public_key,
            node_id,
        })
    }

    pub fn node_id(&self) -> NodeId {
        self.node_id
    }

    pub fn public_key(&self) -> [u8; 32] {
        self.public_key
    }

    /// Export raw seed strictly for secure OS keystore persistence.
    pub fn export_seed(&self) -> [u8; 32] {
        self.seed
    }

    /// Produce a domain-separated Ed25519 signature.
    pub fn sign_domain(&self, domain: &[u8], payload: &[u8]) -> [u8; 64] {
        let msg = domain_digest(domain, payload);
        let sig = self.keypair.sign(&msg);
        let mut out = [0u8; 64];
        out.copy_from_slice(sig.as_ref());
        out
    }
}

/// Verify a domain-separated Ed25519 signature against a 32-byte public key.
pub fn verify_domain(
    public_key: &[u8; 32],
    domain: &[u8],
    payload: &[u8],
    signature_bytes: &[u8; 64],
) -> Result<()> {
    let msg = domain_digest(domain, payload);
    let verifier = signature::UnparsedPublicKey::new(&signature::ED25519, public_key);
    verifier
        .verify(&msg, signature_bytes)
        .map_err(|_| ProtoError::InvalidSignature)
}

/// Verify that `public_key` hashes to `expected_id` AND that the signature is valid.
pub fn verify_for_node(
    expected_id: NodeId,
    public_key: &[u8; 32],
    domain: &[u8],
    payload: &[u8],
    signature_bytes: &[u8; 64],
) -> Result<()> {
    let derived = NodeId::from_public_key(public_key);
    if derived != expected_id {
        return Err(ProtoError::IdentityMismatch {
            expected: expected_id.to_hex(),
            actual: derived.to_hex(),
        });
    }
    verify_domain(public_key, domain, payload, signature_bytes)
}

fn domain_digest(domain: &[u8], payload: &[u8]) -> [u8; 32] {
    let mut ctx = digest::Context::new(&digest::SHA256);
    ctx.update(&(domain.len() as u32).to_be_bytes());
    ctx.update(domain);
    ctx.update(&(payload.len() as u64).to_be_bytes());
    ctx.update(payload);
    let d = ctx.finish();
    let mut out = [0u8; 32];
    out.copy_from_slice(d.as_ref());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identity_sign_verify_and_domain_separation() {
        let id = NodeIdentity::from_seed([0x11; 32]).unwrap();
        let sig = id.sign_domain(b"keystone:test:v1", b"hello");
        assert!(verify_for_node(
            id.node_id(),
            &id.public_key(),
            b"keystone:test:v1",
            b"hello",
            &sig
        )
        .is_ok());

        // Wrong domain must fail
        assert_eq!(
            verify_domain(&id.public_key(), b"keystone:other:v1", b"hello", &sig),
            Err(ProtoError::InvalidSignature)
        );
        // Wrong payload must fail
        assert_eq!(
            verify_domain(&id.public_key(), b"keystone:test:v1", b"hellO", &sig),
            Err(ProtoError::InvalidSignature)
        );
        // Wrong NodeId must fail with IdentityMismatch
        let other = NodeIdentity::from_seed([0x22; 32]).unwrap();
        assert!(matches!(
            verify_for_node(
                other.node_id(),
                &id.public_key(),
                b"keystone:test:v1",
                b"hello",
                &sig
            ),
            Err(ProtoError::IdentityMismatch { .. })
        ));
    }
}
