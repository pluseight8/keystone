//! Ed25519 identity-bound X.509 certificates and strict TLS 1.3 peer verification.
//!
//! Each Keystone node generates a self-signed X.509 certificate directly from its
//! Ed25519 identity seed. The TLS 1.3 handshake verifies the cryptographic signature
//! over the TLS handshake transcript using `ring::signature::ED25519` and extracts
//! the peer's `NodeId = SHA-256("keystone:node-id:v1" || ed25519_pubkey)`.
//!
//! No ambient system CAs are trusted for peer identity, no root CA is ever installed,
//! and TLS verification is NEVER skipped.

use std::sync::Arc;

use keystone_proto::identity::{NodeId, NodeIdentity};
use rcgen::{CertificateParams, KeyPair};
use ring::signature;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer, ServerName, UnixTime};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::{DigitallySignedStruct, DistinguishedName, Error as TlsError, SignatureScheme};

use crate::{Result, TransportError};

/// ALPN identifier for Keystone Network Protocol v1.
pub const KNP_ALPN: &[u8] = b"keystone-knp/1";

/// Pre-built certificate + private key material derived from a `NodeIdentity`.
#[derive(Clone)]
pub struct NodeTlsMaterial {
    pub node_id: NodeId,
    pub cert_der: CertificateDer<'static>,
    pub key_pkcs8_der: Vec<u8>,
}

impl NodeTlsMaterial {
    /// Build a self-signed Ed25519 X.509 certificate wrapping the exact Ed25519 key
    /// of `identity`.
    pub fn from_identity(identity: &NodeIdentity) -> Result<Self> {
        let pkcs8 = ed25519_seed_to_pkcs8_v1(&identity.export_seed());
        let key_pair = KeyPair::from_pkcs8_der_and_sign_algo(
            &PrivatePkcs8KeyDer::from(pkcs8.as_slice()),
            &rcgen::PKCS_ED25519,
        )
        .map_err(|e| TransportError::Tls(format!("rcgen keypair: {e}")))?;

        let mut params = CertificateParams::new(vec![format!(
            "{}.keystone.invalid",
            identity.node_id().short_hex()
        )])
        .map_err(|e| TransportError::Tls(format!("rcgen params: {e}")))?;
        params.distinguished_name.push(
            rcgen::DnType::CommonName,
            format!("keystone:{}", identity.node_id().to_hex()),
        );
        let cert = params
            .self_signed(&key_pair)
            .map_err(|e| TransportError::Tls(format!("rcgen self_signed: {e}")))?;

        Ok(Self {
            node_id: identity.node_id(),
            cert_der: cert.der().clone(),
            key_pkcs8_der: pkcs8,
        })
    }

    pub fn private_key_der(&self) -> PrivateKeyDer<'static> {
        PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(self.key_pkcs8_der.clone()))
    }
}

/// Encode a 32-byte Ed25519 seed as RFC 8410 PKCS#8 v1 PrivateKeyInfo DER (48 bytes).
fn ed25519_seed_to_pkcs8_v1(seed: &[u8; 32]) -> Vec<u8> {
    // SEQUENCE { INTEGER 0, SEQUENCE { OID 1.3.101.112 }, OCTET STRING { OCTET STRING seed } }
    const PREFIX: [u8; 16] = [
        0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04,
        0x20,
    ];
    let mut out = Vec::with_capacity(48);
    out.extend_from_slice(&PREFIX);
    out.extend_from_slice(seed);
    out
}

/// Extract the 32-byte Ed25519 public key from a DER-encoded X.509 certificate's
/// SubjectPublicKeyInfo (OID 1.3.101.112 = `06 03 2b 65 70`) and verify the
/// certificate's own Ed25519 signature over TBSCertificate.
pub fn extract_and_verify_ed25519_cert(
    cert: &CertificateDer<'_>,
) -> std::result::Result<[u8; 32], TlsError> {
    let der = cert.as_ref();
    // Minimal strict DER parsing of X.509 Certificate ::= SEQUENCE { tbsCertificate, signatureAlgorithm, signatureValue }
    let (cert_body, rest) = read_der_tlv(der, 0x30)?;
    if !rest.is_empty() {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ));
    }
    let (tbs_end, _) = read_der_tlv_with_outer(cert_body, 0x30)?;
    let tbs_raw = &cert_body[..tbs_end];
    let after_tbs = &cert_body[tbs_end..];
    let (sig_alg, after_alg) = read_der_tlv(after_tbs, 0x30)?;
    let (sig_bits, trailing) = read_der_tlv(after_alg, 0x03)?;
    if !trailing.is_empty() || sig_bits.len() != 65 || sig_bits[0] != 0x00 {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadSignature,
        ));
    }
    // Verify signatureAlgorithm OID is Ed25519 (06 03 2b 65 70)
    const ED25519_OID: &[u8] = &[0x06, 0x03, 0x2b, 0x65, 0x70];
    if sig_alg != ED25519_OID {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ));
    }
    let cert_sig = &sig_bits[1..65];

    // Locate SubjectPublicKeyInfo: SEQUENCE { SEQUENCE { OID 1.3.101.112 }, BIT STRING (0x00 || 32-byte pk) }
    const SPKI_PREFIX: &[u8] = &[
        0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
    ];
    let parsed = webpki::EndEntityCert::try_from(cert)
        .map_err(|_| TlsError::InvalidCertificate(rustls::CertificateError::BadEncoding))?;
    let spki = parsed.subject_public_key_info();
    let pubkey: [u8; 32] = spki
        .as_ref()
        .strip_prefix(SPKI_PREFIX)
        .and_then(|bytes| bytes.try_into().ok())
        .ok_or(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ))?;

    // Verify self-signature over TBSCertificate
    let verifier = signature::UnparsedPublicKey::new(&signature::ED25519, &pubkey);
    verifier
        .verify(tbs_raw, cert_sig)
        .map_err(|_| TlsError::InvalidCertificate(rustls::CertificateError::BadSignature))?;

    Ok(pubkey)
}

pub fn node_id_from_cert(cert: &CertificateDer<'_>) -> std::result::Result<NodeId, TlsError> {
    let pk = extract_and_verify_ed25519_cert(cert)?;
    Ok(NodeId::from_public_key(&pk))
}

/// The leaf is its own issuer. The expected Keystone identity is checked
/// separately. Use the same X.509 validity and purpose checks on both TLS roles.
fn verified_peer(
    cert: &CertificateDer<'_>,
    now: UnixTime,
    usage: webpki::KeyUsage,
) -> std::result::Result<NodeId, TlsError> {
    let id = node_id_from_cert(cert)?;
    let invalid = |error| {
        TlsError::InvalidCertificate(match error {
            webpki::Error::CertExpired { .. } => rustls::CertificateError::Expired,
            webpki::Error::CertNotValidYet { .. } => rustls::CertificateError::NotValidYet,
            _ => rustls::CertificateError::BadEncoding,
        })
    };
    let leaf = webpki::EndEntityCert::try_from(cert).map_err(invalid)?;
    let anchor = webpki::anchor_from_trusted_cert(cert).map_err(invalid)?;
    leaf.verify_for_usage(
        &[webpki::ring::ED25519],
        &[anchor],
        &[],
        now,
        usage,
        None,
        None,
    )
    .map_err(invalid)?;
    Ok(id)
}

fn read_der_tlv(input: &[u8], expected_tag: u8) -> std::result::Result<(&[u8], &[u8]), TlsError> {
    let (end, content_start) = read_der_tlv_with_outer(input, expected_tag)?;
    Ok((&input[content_start..end], &input[end..]))
}

fn read_der_tlv_with_outer(
    input: &[u8],
    expected_tag: u8,
) -> std::result::Result<(usize, usize), TlsError> {
    if input.len() < 2 || input[0] != expected_tag {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ));
    }
    let (len, content_start) = if input[1] & 0x80 == 0 {
        (input[1] as usize, 2usize)
    } else {
        let n = (input[1] & 0x7f) as usize;
        if n == 0 || n > 4 || input.len() < 2 + n {
            return Err(TlsError::InvalidCertificate(
                rustls::CertificateError::BadEncoding,
            ));
        }
        let mut l = 0usize;
        for &b in &input[2..2 + n] {
            l = (l << 8) | (b as usize);
        }
        (l, 2 + n)
    };
    let end = content_start
        .checked_add(len)
        .ok_or(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ))?;
    if end > input.len() {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadEncoding,
        ));
    }
    Ok((end, content_start))
}

#[derive(Debug)]
struct KeystoneServerCertVerifier {
    expected_peer: Option<NodeId>,
}

impl ServerCertVerifier for KeystoneServerCertVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        now: UnixTime,
    ) -> std::result::Result<ServerCertVerified, TlsError> {
        let actual_id = verified_peer(end_entity, now, webpki::KeyUsage::server_auth())?;
        if let Some(expected) = self.expected_peer {
            if actual_id != expected {
                return Err(TlsError::InvalidCertificate(
                    rustls::CertificateError::NotValidForName,
                ));
            }
        }
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        verify_ed25519_handshake_sig(message, cert, dss)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        verify_ed25519_handshake_sig(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
}

#[derive(Debug)]
struct KeystoneClientCertVerifier;

impl ClientCertVerifier for KeystoneClientCertVerifier {
    fn root_hint_subjects(&self) -> &[DistinguishedName] {
        &[]
    }

    fn verify_client_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        now: UnixTime,
    ) -> std::result::Result<ClientCertVerified, TlsError> {
        verified_peer(end_entity, now, webpki::KeyUsage::client_auth())?;
        Ok(ClientCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        verify_ed25519_handshake_sig(message, cert, dss)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        verify_ed25519_handshake_sig(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
}

fn verify_ed25519_handshake_sig(
    message: &[u8],
    cert: &CertificateDer<'_>,
    dss: &DigitallySignedStruct,
) -> std::result::Result<HandshakeSignatureValid, TlsError> {
    if dss.scheme != SignatureScheme::ED25519 {
        return Err(TlsError::InvalidCertificate(
            rustls::CertificateError::BadSignature,
        ));
    }
    let pk = extract_and_verify_ed25519_cert(cert)?;
    let verifier = signature::UnparsedPublicKey::new(&signature::ED25519, &pk);
    verifier
        .verify(message, dss.signature())
        .map_err(|_| TlsError::InvalidCertificate(rustls::CertificateError::BadSignature))?;
    Ok(HandshakeSignatureValid::assertion())
}

fn neighbor_provider() -> Arc<CryptoProvider> {
    let provider = rustls::crypto::ring::default_provider();
    // Prefer the standard hybrid TLS group on the two primary clients.
    // Keep the existing provider for certificate signatures and record protection.
    #[cfg(any(target_os = "linux", target_os = "android"))]
    let provider = {
        let mut provider = provider;
        provider
            .kx_groups
            .insert(0, rustls::crypto::aws_lc_rs::kx_group::X25519MLKEM768);
        provider
    };
    Arc::new(provider)
}

pub fn build_server_tls_config(material: &NodeTlsMaterial) -> Result<rustls::ServerConfig> {
    let mut cfg = rustls::ServerConfig::builder_with_provider(neighbor_provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|e| TransportError::Tls(e.to_string()))?
        .with_client_cert_verifier(Arc::new(KeystoneClientCertVerifier))
        .with_single_cert(vec![material.cert_der.clone()], material.private_key_der())
        .map_err(|e| TransportError::Tls(e.to_string()))?;
    cfg.alpn_protocols = vec![KNP_ALPN.to_vec()];
    // Every new link must present a currently valid certificate.
    cfg.send_tls13_tickets = 0;
    Ok(cfg)
}

pub fn build_client_tls_config(
    material: &NodeTlsMaterial,
    expected_peer: Option<NodeId>,
) -> Result<rustls::ClientConfig> {
    let mut cfg = rustls::ClientConfig::builder_with_provider(neighbor_provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|e| TransportError::Tls(e.to_string()))?
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(KeystoneServerCertVerifier { expected_peer }))
        .with_client_auth_cert(vec![material.cert_der.clone()], material.private_key_der())
        .map_err(|e| TransportError::Tls(e.to_string()))?;
    cfg.alpn_protocols = vec![KNP_ALPN.to_vec()];
    cfg.resumption = rustls::client::Resumption::disabled();
    Ok(cfg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(any(target_os = "linux", target_os = "android"))]
    #[test]
    fn negotiated_neighbor_group_prefers_hybrid_and_accepts_v1() {
        let a = NodeIdentity::generate().unwrap();
        let b = NodeIdentity::generate().unwrap();
        let client = NodeTlsMaterial::from_identity(&a).unwrap();
        let server = NodeTlsMaterial::from_identity(&b).unwrap();
        for legacy in [false, true] {
            let client_cfg = build_client_tls_config(&client, Some(b.node_id())).unwrap();
            let mut server_cfg = build_server_tls_config(&server).unwrap();
            if legacy {
                let v1 = rustls::ServerConfig::builder_with_provider(Arc::new(
                    rustls::crypto::ring::default_provider(),
                ))
                .with_protocol_versions(&[&rustls::version::TLS13])
                .unwrap()
                .with_client_cert_verifier(Arc::new(KeystoneClientCertVerifier))
                .with_single_cert(vec![server.cert_der.clone()], server.private_key_der())
                .unwrap();
                server_cfg = v1;
                server_cfg.alpn_protocols = vec![KNP_ALPN.to_vec()];
            }
            let mut c = rustls::ClientConnection::new(
                Arc::new(client_cfg),
                "localhost".try_into().unwrap(),
            )
            .unwrap();
            let mut s = rustls::ServerConnection::new(Arc::new(server_cfg)).unwrap();
            for _ in 0..8 {
                let mut wire = Vec::new();
                c.write_tls(&mut wire).unwrap();
                s.read_tls(&mut wire.as_slice()).unwrap();
                s.process_new_packets().unwrap();
                if !c.is_handshaking() && !s.is_handshaking() {
                    break;
                }
                wire.clear();
                s.write_tls(&mut wire).unwrap();
                c.read_tls(&mut wire.as_slice()).unwrap();
                c.process_new_packets().unwrap();
            }
            assert!(!c.is_handshaking() && !s.is_handshaking());
            let expected = if legacy {
                rustls::NamedGroup::X25519
            } else {
                rustls::NamedGroup::X25519MLKEM768
            };
            assert_eq!(c.negotiated_key_exchange_group().unwrap().name(), expected);
            assert_eq!(s.negotiated_key_exchange_group().unwrap().name(), expected);
        }
    }

    #[test]
    fn both_tls_roles_enforce_certificate_dates() {
        let id = NodeIdentity::from_seed([0x42; 32]).unwrap();
        let cert = NodeTlsMaterial::from_identity(&id).unwrap().cert_der;
        for time in [0, 1_750_000_000, 100_000_000_000] {
            let now = UnixTime::since_unix_epoch(std::time::Duration::from_secs(time));
            let client = KeystoneClientCertVerifier.verify_client_cert(&cert, &[], now);
            let server = KeystoneServerCertVerifier {
                expected_peer: Some(id.node_id()),
            }
            .verify_server_cert(
                &cert,
                &[],
                &ServerName::try_from("knp.invalid").unwrap(),
                &[],
                now,
            );
            assert_eq!(client.is_ok(), time == 1_750_000_000);
            assert_eq!(server.is_ok(), time == 1_750_000_000);
        }
    }

    #[test]
    fn cert_roundtrip_extracts_exact_node_id() {
        let id = NodeIdentity::from_seed([0x44; 32]).unwrap();
        let mat = NodeTlsMaterial::from_identity(&id).unwrap();
        let extracted = node_id_from_cert(&mat.cert_der).unwrap();
        assert_eq!(extracted, id.node_id());
    }
}
