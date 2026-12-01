//! Signed release manifest verification with multi-key threshold, key revocation,
//! and strict monotonic anti-rollback protection.

use serde::{Deserialize, Serialize};

use crate::identity::{verify_domain, NodeIdentity};
use crate::{ProtoError, Result};

const UPDATE_MANIFEST_DOMAIN: &[u8] = b"keystone:release-update:v1";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UpdateArtifact {
    pub platform: String,
    pub sha256_hex: String,
    pub size_bytes: u64,
    pub url: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UpdateManifestBody {
    /// Strictly increasing release counter (anti-rollback).
    pub version_code: u64,
    pub version_semver: String,
    pub issued_at_secs: u64,
    pub expires_at_secs: u64,
    /// Revoked release signing key IDs (first 8 bytes of pubkey hex) to execute key compromise rotation.
    pub revoked_key_ids: Vec<String>,
    pub artifacts: Vec<UpdateArtifact>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReleaseSignature {
    pub key_id: String,
    pub signature: Vec<u8>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SignedUpdateManifest {
    pub body: UpdateManifestBody,
    pub signatures: Vec<ReleaseSignature>,
}

/// Trust root pinned inside the client binary (e.g. 2-of-3 offline release maintainers).
#[derive(Debug, Clone)]
pub struct UpdateTrustPolicy {
    pub trusted_keys: Vec<(String, [u8; 32])>,
    pub revoked_key_ids: Vec<String>,
    pub min_signatures: usize,
    pub current_version_code: u64,
}

impl SignedUpdateManifest {
    pub fn sign_with(body: UpdateManifestBody, signers: &[(&str, &NodeIdentity)]) -> Result<Self> {
        let raw = postcard::to_allocvec(&body).map_err(|e| ProtoError::Malformed(e.to_string()))?;
        let signatures = signers
            .iter()
            .map(|(key_id, id)| ReleaseSignature {
                key_id: (*key_id).to_string(),
                signature: id.sign_domain(UPDATE_MANIFEST_DOMAIN, &raw).to_vec(),
            })
            .collect();
        Ok(Self { body, signatures })
    }

    pub fn verify(&self, policy: &UpdateTrustPolicy, now_secs: u64) -> Result<()> {
        if policy.min_signatures == 0 || policy.min_signatures > policy.trusted_keys.len() {
            return Err(ProtoError::UpdateVerificationFailed(
                "invalid signature threshold".into(),
            ));
        }
        if self.body.issued_at_secs > now_secs {
            return Err(ProtoError::UpdateVerificationFailed(
                "manifest not yet valid".into(),
            ));
        }
        if self.body.version_code <= policy.current_version_code {
            return Err(ProtoError::UpdateVerificationFailed(format!(
                "rollback rejected: manifest {} <= installed {}",
                self.body.version_code, policy.current_version_code
            )));
        }
        if now_secs >= self.body.expires_at_secs
            || self.body.expires_at_secs <= self.body.issued_at_secs
        {
            return Err(ProtoError::UpdateVerificationFailed(
                "update manifest expired".into(),
            ));
        }
        let raw =
            postcard::to_allocvec(&self.body).map_err(|e| ProtoError::Malformed(e.to_string()))?;

        let mut valid_signers = Vec::new();
        for sig in &self.signatures {
            if policy.revoked_key_ids.contains(&sig.key_id)
                || self.body.revoked_key_ids.contains(&sig.key_id)
            {
                continue;
            }
            if sig.signature.len() != 64 {
                continue;
            }
            let Some((_, pubkey)) = policy.trusted_keys.iter().find(|(k, _)| k == &sig.key_id)
            else {
                continue;
            };
            if valid_signers.contains(pubkey) {
                continue;
            }
            let mut sig_arr = [0u8; 64];
            sig_arr.copy_from_slice(&sig.signature);
            if verify_domain(pubkey, UPDATE_MANIFEST_DOMAIN, &raw, &sig_arr).is_ok() {
                valid_signers.push(*pubkey);
            }
        }

        if valid_signers.len() < policy.min_signatures {
            return Err(ProtoError::UpdateVerificationFailed(format!(
                "insufficient valid signatures: {} < {}",
                valid_signers.len(),
                policy.min_signatures
            )));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn threshold_signature_anti_rollback_and_key_revocation() {
        let k1 = NodeIdentity::from_seed([1; 32]).unwrap();
        let k2 = NodeIdentity::from_seed([2; 32]).unwrap();
        let k3 = NodeIdentity::from_seed([3; 32]).unwrap();

        let policy = UpdateTrustPolicy {
            trusted_keys: vec![
                ("rel-1".into(), k1.public_key()),
                ("rel-2".into(), k2.public_key()),
                ("rel-3".into(), k3.public_key()),
            ],
            revoked_key_ids: vec!["rel-3".into()],
            min_signatures: 2,
            current_version_code: 10,
        };

        let body = UpdateManifestBody {
            version_code: 11,
            version_semver: "0.2.0".into(),
            issued_at_secs: 1000,
            expires_at_secs: 5000,
            revoked_key_ids: vec![],
            artifacts: vec![UpdateArtifact {
                platform: "linux-x86_64".into(),
                sha256_hex: "00".repeat(32),
                size_bytes: 1024,
                url: "https://example.invalid/keystone-0.2.0".into(),
            }],
        };

        // 2 valid non-revoked keys pass
        let m_ok = SignedUpdateManifest::sign_with(body.clone(), &[("rel-1", &k1), ("rel-2", &k2)])
            .unwrap();
        assert!(m_ok.verify(&policy, 2000).is_ok());

        // 1 valid + 1 revoked key fails threshold
        let m_revoked =
            SignedUpdateManifest::sign_with(body.clone(), &[("rel-1", &k1), ("rel-3", &k3)])
                .unwrap();
        assert!(m_revoked.verify(&policy, 2000).is_err());

        let mut empty_threshold = policy.clone();
        empty_threshold.min_signatures = 0;
        assert!(m_ok.verify(&empty_threshold, 2000).is_err());
        let mut aliased = policy.clone();
        aliased.trusted_keys[1].1 = k1.public_key();
        let duplicate =
            SignedUpdateManifest::sign_with(body.clone(), &[("rel-1", &k1), ("rel-2", &k1)])
                .unwrap();
        assert!(duplicate.verify(&aliased, 2000).is_err());

        // Rollback version_code <= 10 fails even with valid signatures
        let mut old_body = body;
        old_body.version_code = 10;
        let m_old =
            SignedUpdateManifest::sign_with(old_body, &[("rel-1", &k1), ("rel-2", &k2)]).unwrap();
        assert!(m_old.verify(&policy, 2000).is_err());
    }
}
