//! Primary neighbor transport: QUIC (RFC 9000) with RFC 9221 QUIC DATAGRAM extension
//! powered by `quinn` + `rustls` TLS 1.3 with mutual Ed25519 `NodeId` authentication.

use std::future::IntoFuture;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use bytes::Bytes;
use keystone_policy::SocketClass;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::WireFrame;
use keystone_proto::{ProtoError, MAX_WIRE_FRAME_BYTES};
use quinn::{ClientConfig, Connection, Endpoint, ServerConfig, TransportConfig, VarInt};
use rustls::pki_types::CertificateDer;
use tokio::sync::mpsc;

use crate::cert::{
    build_client_tls_config, build_server_tls_config, node_id_from_cert, NodeTlsMaterial,
};
use crate::{FaultProfile, Result, TransportError};

fn make_transport_config() -> Arc<TransportConfig> {
    let mut tc = TransportConfig::default();
    tc.max_concurrent_uni_streams(1u8.into());
    tc.max_concurrent_bidi_streams(0u8.into());
    tc.datagram_receive_buffer_size(Some(256 * 1024));
    tc.datagram_send_buffer_size(256 * 1024);
    tc.max_idle_timeout(Some(VarInt::from_u32(30_000).into()));
    tc.keep_alive_interval(Some(Duration::from_secs(10)));
    tc.initial_mtu(1232);
    Arc::new(tc)
}

fn peer_id_from_quic_conn(conn: &Connection) -> Result<NodeId> {
    let certs = conn
        .peer_identity()
        .and_then(|any| any.downcast::<Vec<CertificateDer<'static>>>().ok())
        .ok_or_else(|| TransportError::Tls("missing peer certificate".into()))?;
    let leaf = certs
        .first()
        .ok_or_else(|| TransportError::Tls("empty peer cert chain".into()))?;
    node_id_from_cert(leaf).map_err(|e| TransportError::Tls(e.to_string()))
}

#[derive(Clone)]
pub struct QuicLink {
    conn: Connection,
    peer_id: NodeId,
    socket_class: SocketClass,
    faults: Arc<FaultProfile>,
    ordered_tx: mpsc::Sender<Vec<u8>>,
    rx: Arc<tokio::sync::Mutex<mpsc::Receiver<Result<(WireFrame, usize)>>>>,
}

impl QuicLink {
    fn from_connection(
        conn: Connection,
        peer_id: NodeId,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Self {
        let (tx, rx) = mpsc::channel(256);
        let (ordered_tx, mut ordered_rx) = mpsc::channel::<Vec<u8>>(256);

        // Task 0: single persistent ordered unidirectional stream for FIFO reliable frames
        // (avoids per-frame stream creation overhead AND prevents EOF overtaking data!)
        let conn_out = conn.clone();
        tokio::spawn(async move {
            let Ok(mut stream) = conn_out.open_uni().await else {
                return;
            };
            while let Some(framed) = ordered_rx.recv().await {
                if stream.write_all(&framed).await.is_err() {
                    break;
                }
            }
            let _ = stream.finish();
        });

        // Task 1: receive RFC 9221 QUIC DATAGRAMs (unreliable fast path, zero HoL blocking)
        let conn_dg = conn.clone();
        let tx_dg = tx.clone();
        tokio::spawn(async move {
            loop {
                let result = tokio::select! {
                    _ = tx_dg.closed() => return,
                    result = conn_dg.read_datagram() => result,
                };
                let Ok(dg) = result else { return };
                let len = dg.len();
                let res = WireFrame::decode(&dg)
                    .map(|f| (f, len))
                    .map_err(TransportError::Proto);
                if tx_dg.send(res).await.is_err() {
                    return;
                }
            }
        });

        // Task 2: finish each reliable stream in order before accepting another.
        // Apply bounded receive-channel backpressure to this one parser.
        let conn_st = conn.clone();
        let tx_st = tx;
        tokio::spawn(async move {
            let receive_ordered = async {
                while let Ok(mut recv) = conn_st.accept_uni().await {
                    loop {
                        let mut len_buf = [0u8; 4];
                        if recv.read_exact(&mut len_buf).await.is_err() {
                            break;
                        }
                        let frame_len = u32::from_be_bytes(len_buf) as usize;
                        if frame_len == 0 || frame_len > MAX_WIRE_FRAME_BYTES {
                            let _ = tx_st
                                .send(Err(TransportError::Proto(ProtoError::FrameTooLarge {
                                    size: frame_len,
                                    max: MAX_WIRE_FRAME_BYTES,
                                })))
                                .await;
                            break;
                        }
                        let mut buf = vec![0u8; frame_len];
                        if recv.read_exact(&mut buf).await.is_err() {
                            break;
                        }
                        let res = WireFrame::decode(&buf)
                            .map(|f| (f, frame_len + 4))
                            .map_err(TransportError::Proto);
                        if tx_st.send(res).await.is_err() {
                            return;
                        }
                    }
                }
                let _ = tx_st.send(Err(TransportError::Closed)).await;
            };
            tokio::select! {
                _ = tx_st.closed() => {},
                _ = receive_ordered => {},
            }
        });

        Self {
            conn,
            peer_id,
            socket_class,
            faults,
            ordered_tx,
            rx: Arc::new(tokio::sync::Mutex::new(rx)),
        }
    }

    pub async fn connect(
        identity: &NodeIdentity,
        expected_peer: Option<NodeId>,
        addr: SocketAddr,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Result<Self> {
        if faults.block_udp.load(std::sync::atomic::Ordering::Relaxed) {
            return Err(TransportError::FaultBlocked("UDP/QUIC blocked"));
        }
        let material = NodeTlsMaterial::from_identity(identity)?;
        let rustls_cfg = build_client_tls_config(&material, expected_peer)?;
        let quic_crypto = quinn::crypto::rustls::QuicClientConfig::try_from(rustls_cfg)
            .map_err(|e| TransportError::Tls(e.to_string()))?;
        let mut client_cfg = ClientConfig::new(Arc::new(quic_crypto));
        client_cfg.transport_config(make_transport_config());

        let bind_addr: SocketAddr = match addr.ip() {
            IpAddr::V4(_) => SocketAddr::new(IpAddr::V4(Ipv4Addr::UNSPECIFIED), 0),
            IpAddr::V6(_) => SocketAddr::new(IpAddr::V6(Ipv6Addr::UNSPECIFIED), 0),
        };
        let mut endpoint = Endpoint::client(bind_addr)?;
        endpoint.set_default_client_config(client_cfg);

        let sni = expected_peer
            .map(|id| format!("{}.keystone.invalid", id.short_hex()))
            .unwrap_or_else(|| "peer.keystone.invalid".into());

        let conn = endpoint
            .connect(addr, &sni)
            .map_err(|e| TransportError::Quic(e.to_string()))?
            .await
            .map_err(|e| TransportError::Quic(e.to_string()))?;

        let peer_id = peer_id_from_quic_conn(&conn)?;
        if let Some(exp) = expected_peer {
            if peer_id != exp {
                conn.close(VarInt::from_u32(1), b"identity mismatch");
                return Err(TransportError::PeerMismatch);
            }
        }
        Ok(Self::from_connection(conn, peer_id, socket_class, faults))
    }

    pub fn peer_id(&self) -> NodeId {
        self.peer_id
    }

    pub fn socket_class(&self) -> SocketClass {
        self.socket_class
    }

    pub fn remote_addr(&self) -> SocketAddr {
        self.conn.remote_address()
    }

    #[cfg(feature = "benchmark-observer")]
    pub fn connection_stats(&self) -> quinn::ConnectionStats {
        self.conn.stats()
    }

    pub async fn send_frame(&self, frame: &WireFrame, prefer_datagram: bool) -> Result<usize> {
        if self
            .faults
            .block_udp
            .load(std::sync::atomic::Ordering::Relaxed)
        {
            return Err(TransportError::FaultBlocked("UDP/QUIC blocked"));
        }
        self.faults.maybe_delay().await;
        if self.faults.should_drop() {
            // Simulate silent network drop on datagrams/packets
            return Ok(0);
        }

        let encoded = frame.encode()?;
        let max_dg = self.conn.max_datagram_size().unwrap_or(0);
        if prefer_datagram && encoded.len() <= max_dg {
            let len = encoded.len();
            self.conn
                .send_datagram(Bytes::from(encoded))
                .map_err(|e| TransportError::Quic(e.to_string()))?;
            return Ok(len);
        }

        let mut framed = Vec::with_capacity(4 + encoded.len());
        framed.extend_from_slice(&(encoded.len() as u32).to_be_bytes());
        framed.extend_from_slice(&encoded);
        let total = framed.len();
        self.ordered_tx
            .send(framed)
            .await
            .map_err(|_| TransportError::Closed)?;
        Ok(total)
    }

    pub async fn recv_frame(&self) -> Result<(WireFrame, usize)> {
        let mut guard = self.rx.lock().await;
        guard.recv().await.unwrap_or(Err(TransportError::Closed))
    }

    pub fn close(&self, reason: &str) {
        self.conn.close(VarInt::from_u32(0), reason.as_bytes());
    }
}

pub struct QuicListener {
    endpoint: Endpoint,
    local_addr: SocketAddr,
    faults: Arc<FaultProfile>,
}

impl QuicListener {
    pub fn bind(
        identity: &NodeIdentity,
        bind_addr: SocketAddr,
        faults: Arc<FaultProfile>,
    ) -> Result<Self> {
        let material = NodeTlsMaterial::from_identity(identity)?;
        let rustls_cfg = build_server_tls_config(&material)?;
        let quic_crypto = quinn::crypto::rustls::QuicServerConfig::try_from(rustls_cfg)
            .map_err(|e| TransportError::Tls(e.to_string()))?;
        let mut server_cfg = ServerConfig::with_crypto(Arc::new(quic_crypto));
        server_cfg.migration(false);
        server_cfg.max_incoming(32);
        server_cfg.incoming_buffer_size_total(256 * 1024);
        server_cfg.transport_config(make_transport_config());

        let endpoint = Endpoint::server(server_cfg, bind_addr)?;
        let local_addr = endpoint.local_addr()?;
        Ok(Self {
            endpoint,
            local_addr,
            faults,
        })
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.local_addr
    }

    pub async fn accept(&self, socket_class: SocketClass) -> Result<QuicLink> {
        self.accept_if(socket_class, |_| std::future::ready(true))
            .await
    }

    pub async fn accept_if<F>(
        &self,
        socket_class: SocketClass,
        admit: impl Fn(SocketAddr) -> F,
    ) -> Result<QuicLink>
    where
        F: std::future::Future<Output = bool>,
    {
        loop {
            let incoming = self.endpoint.accept().await.ok_or(TransportError::Closed)?;
            if self
                .faults
                .block_udp
                .load(std::sync::atomic::Ordering::Relaxed)
            {
                incoming.refuse();
                continue;
            }
            if !admit(incoming.remote_address()).await {
                // Refusing a denied Initial would generate an outbound QUIC response.
                incoming.ignore();
                return Err(TransportError::PolicyRejected);
            }
            let conn = tokio::time::timeout(Duration::from_secs(3), incoming.into_future())
                .await
                .map_err(|_| TransportError::Timeout)?
                .map_err(|e| TransportError::Quic(e.to_string()))?;
            let peer_id = peer_id_from_quic_conn(&conn)?;
            return Ok(QuicLink::from_connection(
                conn,
                peer_id,
                socket_class,
                self.faults.clone(),
            ));
        }
    }

    pub fn close(&self) {
        self.endpoint.close(VarInt::from_u32(0), b"shutdown");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn reliable_frames_stay_ordered_across_consecutive_streams() {
        let server_id = NodeIdentity::from_seed([0x61; 32]).unwrap();
        let client_id = NodeIdentity::from_seed([0x62; 32]).unwrap();
        let listener = QuicListener::bind(
            &server_id,
            "127.0.0.1:0".parse().unwrap(),
            FaultProfile::none(),
        )
        .unwrap();
        let first_stream_frames = 257;
        let frame = |seq| WireFrame::Keepalive {
            seq,
            timestamp_ms: 0,
        };

        tokio::time::timeout(Duration::from_secs(5), async {
            let (sender, receiver) = tokio::join!(
                QuicLink::connect(
                    &client_id,
                    Some(server_id.node_id()),
                    listener.local_addr(),
                    SocketClass::Own,
                    FaultProfile::none(),
                ),
                listener.accept(SocketClass::Own),
            );
            let sender = sender.unwrap();
            let receiver = receiver.unwrap();
            let write = async move {
                for seq in 0..first_stream_frames {
                    sender.send_frame(&frame(seq), false).await.unwrap();
                }
                let conn = sender.conn.clone();
                // Close the first stream after its queued frames have been written.
                drop(sender);
                let mut next = conn.open_uni().await.unwrap();
                let encoded = frame(first_stream_frames).encode().unwrap();
                next.write_all(&(encoded.len() as u32).to_be_bytes())
                    .await
                    .unwrap();
                next.write_all(&encoded).await.unwrap();
                next.finish().unwrap();
                next.stopped().await.unwrap();
            };
            let read = async {
                for seq in 0..=first_stream_frames {
                    let (received, wire_bytes) = receiver.recv_frame().await.unwrap();
                    assert_eq!(received, frame(seq));
                    assert_eq!(wire_bytes, received.encode().unwrap().len() + 4);
                }
            };
            tokio::join!(write, read);
        })
        .await
        .unwrap();
    }
}
