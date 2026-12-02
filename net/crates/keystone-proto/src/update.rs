//! Signed release manifest verification and bounded integrity checks of staged artifacts.

use std::io::{ErrorKind, Read};

use ring::digest::{Context, SHA256};
use serde::{Deserialize, Serialize};

use crate::identity::{verify_domain, NodeIdentity};
use crate::{ProtoError, Result};

const UPDATE_MANIFEST_DOMAIN: &[u8] = b"keystone:release-update:v1";
pub const MAX_UPDATE_MANIFEST_BYTES: usize = 128 * 1024;
const MAX_ARTIFACTS: usize = 32;
const MAX_RELEASE_KEYS: usize = 32;
const MAX_REVOKED_KEYS: usize = 128;
const STATE_TAG: &[u8; 8] = b"KNPUPD1\0";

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
    /// Signing key labels excluded when verifying this manifest.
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

impl UpdateTrustPolicy {
    /// Validate pinned labels, keys, revocations and threshold during provisioning.
    pub fn validate(&self) -> Result<()> {
        validate_policy(self)
    }
}

/// A version floor for one locally trusted release channel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UpdateRollbackState(u64);

impl UpdateRollbackState {
    /// Initialize from the version counter of an independently verified installation.
    pub fn from_installed_version(version: u64) -> Self {
        Self(version)
    }

    /// Decode the fixed record from storage owned by the platform updater.
    pub fn decode(bytes: &[u8]) -> Result<Self> {
        let version = bytes
            .strip_prefix(STATE_TAG)
            .and_then(|value| value.try_into().ok())
            .ok_or_else(|| verification_failed("invalid rollback state record"))?;
        Ok(Self(u64::from_be_bytes(version)))
    }

    pub fn encode(self) -> [u8; 16] {
        let mut bytes = [0; 16];
        bytes[..8].copy_from_slice(STATE_TAG);
        bytes[8..].copy_from_slice(&self.0.to_be_bytes());
        bytes
    }

    pub fn version_floor(self) -> u64 {
        self.0
    }

    /// Call with the version independently read back after committing the installation.
    /// Platform code serializes installation and writes the encoded state durably.
    pub fn record_installation(
        &mut self,
        download: VerifiedUpdateDownload,
        installed_version: u64,
    ) -> Result<()> {
        if installed_version != download.version_code {
            return Err(verification_failed(
                "installed version differs from verified release",
            ));
        }
        self.require_newer(download.version_code)?;
        self.0 = download.version_code;
        Ok(())
    }

    fn require_newer(self, version: u64) -> Result<()> {
        if version <= self.0 {
            return Err(verification_failed(format!(
                "rollback rejected: manifest {version} <= known {}",
                self.0
            )));
        }
        Ok(())
    }
}

/// The uniquely selected target in a threshold-authenticated release manifest.
#[derive(Debug)]
pub struct VerifiedUpdateArtifact<'a> {
    artifact: &'a UpdateArtifact,
    version_code: u64,
    sha256: [u8; 32],
}

/// Evidence that the complete input matched the authenticated target's size and digest.
#[derive(Debug)]
pub struct VerifiedUpdateDownload {
    version_code: u64,
}

impl VerifiedUpdateArtifact<'_> {
    pub fn metadata(&self) -> &UpdateArtifact {
        self.artifact
    }

    pub fn version_code(&self) -> u64 {
        self.version_code
    }

    /// Read at most the signed size plus one byte. Network timeouts and access
    /// to the exact staged bytes until installation belong to the caller.
    pub fn verify_download(
        &self,
        mut source: impl Read,
        max_bytes: u64,
    ) -> Result<VerifiedUpdateDownload> {
        if self.artifact.size_bytes > max_bytes {
            return Err(verification_failed(
                "artifact exceeds the local download limit",
            ));
        }
        let mut hasher = Context::new(&SHA256);
        let mut remaining = self.artifact.size_bytes;
        let mut buffer = [0; 8192];
        while remaining != 0 {
            let count = remaining.min(buffer.len() as u64) as usize;
            let chunk = &mut buffer[..count];
            source
                .read_exact(chunk)
                .map_err(|error| match error.kind() {
                    ErrorKind::UnexpectedEof => {
                        verification_failed("artifact shorter than signed size")
                    }
                    kind => verification_failed(format!("artifact read failed ({kind:?})")),
                })?;
            hasher.update(chunk);
            remaining -= count as u64;
        }
        match source.read_exact(&mut [0]) {
            Ok(()) => return Err(verification_failed("artifact longer than signed size")),
            Err(error) if error.kind() == ErrorKind::UnexpectedEof => {}
            Err(error) => {
                return Err(verification_failed(format!(
                    "artifact EOF check failed ({:?})",
                    error.kind()
                )));
            }
        }
        if hasher.finish().as_ref() != self.sha256 {
            return Err(verification_failed("artifact SHA-256 mismatch"));
        }
        Ok(VerifiedUpdateDownload {
            version_code: self.version_code,
        })
    }
}

impl SignedUpdateManifest {
    pub fn sign_with(body: UpdateManifestBody, signers: &[(&str, &NodeIdentity)]) -> Result<Self> {
        validate_body(&body)?;
        if signers.len() > MAX_RELEASE_KEYS || signers.iter().any(|(label, _)| !valid_label(label))
        {
            return Err(verification_failed("invalid release signer list"));
        }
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

    /// Decode one whole Postcard manifest within the input size limit.
    pub fn decode(bytes: &[u8]) -> Result<Self> {
        let manifest: Self = crate::decode_record(bytes, MAX_UPDATE_MANIFEST_BYTES)?;
        manifest.validate_shape()?;
        Ok(manifest)
    }

    pub fn verify(&self, policy: &UpdateTrustPolicy, now_secs: u64) -> Result<()> {
        self.verify_against(
            policy,
            now_secs,
            UpdateRollbackState::from_installed_version(policy.current_version_code),
        )
    }

    pub fn verify_target<'a>(
        &'a self,
        policy: &UpdateTrustPolicy,
        rollback: UpdateRollbackState,
        now_secs: u64,
        platform: &str,
    ) -> Result<VerifiedUpdateArtifact<'a>> {
        self.verify_against(
            policy,
            now_secs,
            UpdateRollbackState(rollback.0.max(policy.current_version_code)),
        )?;
        let artifact = self
            .body
            .artifacts
            .iter()
            .find(|artifact| artifact.platform == platform)
            .ok_or_else(|| verification_failed("manifest has no artifact for this platform"))?;
        let mut sha256 = [0; 32];
        hex::decode_to_slice(&artifact.sha256_hex, &mut sha256)
            .map_err(|_| verification_failed("invalid artifact SHA-256"))?;
        Ok(VerifiedUpdateArtifact {
            artifact,
            version_code: self.body.version_code,
            sha256,
        })
    }

    fn validate_shape(&self) -> Result<()> {
        validate_body(&self.body)?;
        if self.signatures.len() > MAX_RELEASE_KEYS
            || self
                .signatures
                .iter()
                .any(|sig| !valid_label(&sig.key_id) || sig.signature.len() != 64)
        {
            return Err(verification_failed("invalid release signature list"));
        }
        Ok(())
    }

    fn verify_against(
        &self,
        policy: &UpdateTrustPolicy,
        now_secs: u64,
        floor: UpdateRollbackState,
    ) -> Result<()> {
        self.validate_shape()?;
        validate_policy(policy)?;
        if self.body.issued_at_secs > now_secs {
            return Err(ProtoError::UpdateVerificationFailed(
                "manifest not yet valid".into(),
            ));
        }
        floor.require_newer(self.body.version_code)?;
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

fn validate_body(body: &UpdateManifestBody) -> Result<()> {
    if !valid_label(&body.version_semver)
        || !valid_revocations(&body.revoked_key_ids)
        || body.artifacts.is_empty()
        || body.artifacts.len() > MAX_ARTIFACTS
    {
        return Err(verification_failed("invalid manifest body"));
    }
    for (index, artifact) in body.artifacts.iter().enumerate() {
        if !valid_label(&artifact.platform)
            || artifact.size_bytes == 0
            || artifact.sha256_hex.len() != 64
            || !artifact
                .sha256_hex
                .bytes()
                .all(|byte| byte.is_ascii_hexdigit())
            || artifact.url.is_empty()
            || artifact.url.len() > 2048
            || artifact.url.chars().any(char::is_control)
            || body.artifacts[..index]
                .iter()
                .any(|prior| prior.platform == artifact.platform)
        {
            return Err(verification_failed(
                "invalid or duplicate artifact metadata",
            ));
        }
    }
    Ok(())
}

fn validate_policy(policy: &UpdateTrustPolicy) -> Result<()> {
    if policy.min_signatures == 0
        || policy.min_signatures > policy.trusted_keys.len()
        || policy.trusted_keys.len() > MAX_RELEASE_KEYS
        || !valid_revocations(&policy.revoked_key_ids)
    {
        return Err(verification_failed("invalid release trust policy"));
    }
    for (index, (label, public_key)) in policy.trusted_keys.iter().enumerate() {
        if !valid_label(label)
            || policy.trusted_keys[..index]
                .iter()
                .any(|(prior_label, prior_key)| prior_label == label || prior_key == public_key)
        {
            return Err(verification_failed("ambiguous release trust key"));
        }
    }
    Ok(())
}

fn valid_revocations(labels: &[String]) -> bool {
    labels.len() <= MAX_REVOKED_KEYS && labels.iter().all(|label| valid_label(label))
}

fn valid_label(label: &str) -> bool {
    !label.is_empty()
        && label.len() <= 64
        && label
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'+'))
}

fn verification_failed(reason: impl Into<String>) -> ProtoError {
    ProtoError::UpdateVerificationFailed(reason.into())
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use super::*;

    fn release(bytes: &[u8]) -> (SignedUpdateManifest, UpdateTrustPolicy) {
        let signer = NodeIdentity::from_seed([0x41; 32]).unwrap();
        let policy = UpdateTrustPolicy {
            trusted_keys: vec![("lab-release".into(), signer.public_key())],
            revoked_key_ids: vec![],
            min_signatures: 1,
            current_version_code: 10,
        };
        let body = UpdateManifestBody {
            version_code: 11,
            version_semver: "0.2.0+lab.1".into(),
            issued_at_secs: 1000,
            expires_at_secs: 5000,
            revoked_key_ids: vec![],
            artifacts: vec![UpdateArtifact {
                platform: "linux-x86_64".into(),
                sha256_hex: hex::encode(ring::digest::digest(&SHA256, bytes)),
                size_bytes: bytes.len() as u64,
                url: "https://example.invalid/fixture".into(),
            }],
        };
        let manifest = SignedUpdateManifest::sign_with(body, &[("lab-release", &signer)]).unwrap();
        (manifest, policy)
    }

    #[test]
    fn download_checks_exact_bytes_and_does_not_read_past_one_extra_byte() {
        let bytes = vec![0x42; 8192 * 2 + 11];
        let size = bytes.len() as u64;
        let (manifest, policy) = release(&bytes);
        let target = manifest
            .verify_target(
                &policy,
                UpdateRollbackState::from_installed_version(10),
                2000,
                "linux-x86_64",
            )
            .unwrap();
        assert_eq!(target.metadata().size_bytes, size);

        let mut capped = Cursor::new(&bytes);
        assert_eq!(
            target.verify_download(&mut capped, size - 1).unwrap_err(),
            verification_failed("artifact exceeds the local download limit")
        );
        assert_eq!(capped.position(), 0);
        assert_eq!(
            target
                .verify_download(&bytes[..bytes.len() - 1], size)
                .unwrap_err(),
            verification_failed("artifact shorter than signed size")
        );

        let mut wrong = bytes.clone();
        wrong[8192] ^= 0x01;
        assert_eq!(
            target.verify_download(wrong.as_slice(), size).unwrap_err(),
            verification_failed("artifact SHA-256 mismatch")
        );

        let mut longer = Cursor::new([bytes.as_slice(), b"extra"].concat());
        assert_eq!(
            target.verify_download(&mut longer, size).unwrap_err(),
            verification_failed("artifact longer than signed size")
        );
        assert_eq!(longer.position(), size + 1);
        assert!(target.verify_download(bytes.as_slice(), size).is_ok());
    }

    #[test]
    fn rollback_floor_survives_reload_and_cannot_accept_stale_download_evidence() {
        let bytes = b"release fixture";
        let (manifest, policy) = release(bytes);
        let mut state = UpdateRollbackState::from_installed_version(10);
        let target = manifest
            .verify_target(&policy, state, 2000, "linux-x86_64")
            .unwrap();
        assert_eq!(target.version_code(), 11);
        let failed_installation = target.verify_download(bytes.as_slice(), 100).unwrap();
        assert!(state.record_installation(failed_installation, 10).is_err());
        assert_eq!(state.version_floor(), 10);
        let stale = target.verify_download(bytes.as_slice(), 100).unwrap();
        let verified = target.verify_download(bytes.as_slice(), 100).unwrap();
        state.record_installation(verified, 11).unwrap();
        let persisted = state.encode();
        let mut resumed = UpdateRollbackState::decode(&persisted).unwrap();
        assert_eq!(resumed.version_floor(), 11);
        assert!(resumed.record_installation(stale, 11).is_err());
        assert!(manifest
            .verify_target(&policy, resumed, 2000, "linux-x86_64")
            .is_err());
        assert!(UpdateRollbackState::decode(&persisted[..15]).is_err());
        assert!(UpdateRollbackState::decode(&[0; 16]).is_err());

        let already_installed = UpdateTrustPolicy {
            current_version_code: 11,
            ..policy
        };
        assert!(manifest
            .verify_target(
                &already_installed,
                UpdateRollbackState::from_installed_version(10),
                2000,
                "linux-x86_64"
            )
            .is_err());
    }

    #[test]
    fn platform_selection_requires_bounded_authentic_manifest() {
        let (manifest, policy) = release(b"release fixture");
        let floor = UpdateRollbackState::from_installed_version(10);
        let mut encoded = postcard::to_allocvec(&manifest).unwrap();
        let decoded = SignedUpdateManifest::decode(&encoded).unwrap();
        assert!(decoded
            .verify_target(&policy, floor, 2000, "linux-x86_64")
            .is_ok());
        assert!(decoded
            .verify_target(&policy, floor, 2000, "windows-x86_64")
            .is_err());
        assert!(decoded
            .verify_target(&policy, floor, 999, "linux-x86_64")
            .is_err());
        assert!(decoded
            .verify_target(&policy, floor, 5000, "linux-x86_64")
            .is_err());
        encoded.push(0);
        assert!(SignedUpdateManifest::decode(&encoded).is_err());
        assert!(SignedUpdateManifest::decode(&vec![0; MAX_UPDATE_MANIFEST_BYTES + 1]).is_err());

        let mut edited = manifest.clone();
        edited.body.artifacts[0].size_bytes += 1;
        assert!(edited
            .verify_target(&policy, floor, 2000, "linux-x86_64")
            .is_err());

        let mut duplicate_target = manifest;
        duplicate_target
            .body
            .artifacts
            .push(duplicate_target.body.artifacts[0].clone());
        assert!(
            SignedUpdateManifest::decode(&postcard::to_allocvec(&duplicate_target).unwrap())
                .is_err()
        );
    }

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
