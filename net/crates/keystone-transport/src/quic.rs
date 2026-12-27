//! Primary neighbor transport: QUIC (RFC 9000) with RFC 9221 QUIC DATAGRAM extension
//! powered by `quinn` + `rustls` TLS 1.3 with mutual Ed25519 `NodeId` authentication.

use std::future::IntoFuture;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::Arc;
use std::time::{Duration, Instant};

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
use crate::queue::{ReliableSender, INBOUND_FRAMES};
use crate::{FaultProfile, ReceivedFrame, Result, TransportError};

// Quinn retains ordered writes until acknowledgment. Track one congestion window
// plus a small scheduling allowance, with a ceiling even on a very fast path.
fn write_window(cwnd: u64) -> u64 {
    cwnd.saturating_add(4 * 1024).clamp(16 * 1024, 512 * 1024)
}

// MAX_DATA credit cannot be withdrawn. Start conservatively and grant more
// only after sustained delivery into the bounded receive queue. A separate
// per-stream ceiling also limits previously granted credit after a slowdown.
const INITIAL_CREDIT: u32 = 32 * 1024;
const MAX_CREDIT: u32 = 512 * 1024;

struct ReceiveCredit {
    window: u32,
    delivered: u64,
    start: Instant,
}

impl ReceiveCredit {
    fn new() -> Self {
        Self {
            window: INITIAL_CREDIT,
            delivered: 0,
            start: Instant::now(),
        }
    }

    fn delivered(&mut self, conn: &Connection, bytes: usize) {
        self.delivered += bytes as u64;
        if self.delivered < u64::from(self.window) {
            return;
        }
        let span = self.start.elapsed();
        let rtt = conn.min_rtt();
        if span < Duration::from_millis(20) || span / 2 < rtt {
            return;
        }
        // Two bandwidth-delay products leave room for credit updates.
        // Minimum RTT avoids treating standing queues as propagation time.
        let target = ((self.delivered as u128 * 2 * rtt.as_micros()) / span.as_micros())
            .clamp(INITIAL_CREDIT as u128, MAX_CREDIT as u128) as u32;
        if self.window.abs_diff(target) >= self.window / 4 {
            conn.set_receive_window(VarInt::from_u32(target));
            self.window = target;
            #[cfg(feature = "benchmark-observer")]
            tracing::trace!(target: "knp_queue", receive_credit = u64::from(target));
        }
        self.delivered = 0;
        self.start = Instant::now();
    }
}

fn make_transport_config() -> Arc<TransportConfig> {
    let mut tc = TransportConfig::default();
    tc.max_concurrent_uni_streams(1u8.into());
    tc.max_concurrent_bidi_streams(0u8.into());
    tc.send_window(write_window(0));
    tc.receive_window(VarInt::from_u32(INITIAL_CREDIT));
    tc.stream_receive_window(VarInt::from_u32(MAX_CREDIT));
    tc.datagram_receive_buffer_size(Some(64 * 1024));
    tc.datagram_send_buffer_size(16 * 1024);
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
    ordered_tx: ReliableSender,
    rx: Arc<tokio::sync::Mutex<mpsc::Receiver<ReceivedFrame>>>,
}

impl QuicLink {
    fn from_connection(
        conn: Connection,
        peer_id: NodeId,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Self {
        let (tx, rx) = mpsc::channel(INBOUND_FRAMES);
        let (ordered_tx, mut ordered_rx) = ReliableSender::new();

        // Task 0: single persistent ordered unidirectional stream for FIFO reliable frames
        // (avoids per-frame stream creation overhead AND prevents EOF overtaking data!)
        let conn_out = conn.clone();
        tokio::spawn(async move {
            let Ok(mut stream) = conn_out.open_uni().await else {
                return;
            };
            let mut window = write_window(0);
            let mut since_sample = 16;
            while let Some(framed) = ordered_rx.recv().await {
                if since_sample >= 16 {
                    let target = write_window(conn_out.stats().path.cwnd);
                    if target != window {
                        conn_out.set_send_window(target);
                        window = target;
                    }
                    since_sample = 0;
                }
                since_sample += 1;
                #[cfg(feature = "benchmark-observer")]
                tracing::trace!(target: "knp_queue", writing = framed.bytes.len(), window);
                if stream.write_all(&framed.bytes).await.is_err() {
                    break;
                }
                #[cfg(feature = "benchmark-observer")]
                tracing::trace!(target: "knp_queue", submitted = framed.bytes.len());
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
                #[cfg(feature = "benchmark-observer")]
                tracing::trace!(target: "knp_queue", parsed = len);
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
                let mut credit = ReceiveCredit::new();
                #[cfg(feature = "benchmark-observer")]
                tracing::trace!(target: "knp_queue", receive_credit = u64::from(credit.window));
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
                        #[cfg(feature = "benchmark-observer")]
                        tracing::trace!(target: "knp_queue", parsed = frame_len + 4);
                        if tx_st.send(res).await.is_err() {
                            return;
                        }
                        credit.delivered(&conn_st, frame_len + 4);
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
        Self::connect_via(
            &crate::NeighborDialer::System,
            identity,
            expected_peer,
            addr,
            socket_class,
            faults,
        )
        .await
    }

    pub(crate) async fn connect_via(
        dialer: &crate::NeighborDialer,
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
        let endpoint = match dialer {
            crate::NeighborDialer::Shared(server)
                if expected_peer.is_some()
                    && server.local_addr()?.is_ipv4() == addr.is_ipv4()
                    && server.local_addr()?.ip().is_loopback() == addr.ip().is_loopback() =>
            {
                server.clone()
            }
            crate::NeighborDialer::Shared(_) => Endpoint::client(bind_addr)?,
            crate::NeighborDialer::System => Endpoint::client(bind_addr)?,
            #[cfg(target_os = "linux")]
            crate::NeighborDialer::Vpn(vpn) => Endpoint::new(
                quinn::EndpointConfig::default(),
                None,
                vpn.udp(bind_addr)?,
                Arc::new(quinn::TokioRuntime),
            )?,
        };

        let sni = expected_peer
            .map(|id| format!("{}.keystone.invalid", id.short_hex()))
            .unwrap_or_else(|| "peer.keystone.invalid".into());

        let conn = endpoint
            .connect_with(client_cfg, addr, &sni)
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

        if !prefer_datagram {
            return self.ordered_tx.encode_and_send(|| frame.encode()).await;
        }
        let encoded = frame.encode()?;
        if encoded.len() <= self.conn.max_datagram_size().unwrap_or(0) {
            let len = encoded.len();
            self.conn
                .send_datagram(Bytes::from(encoded))
                .map_err(|e| TransportError::Quic(e.to_string()))?;
            return Ok(len);
        }

        self.ordered_tx.send_fallback(frame, encoded).await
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

    pub fn peer_dialer(&self) -> crate::NeighborDialer {
        crate::NeighborDialer::Shared(self.endpoint.clone())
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
    async fn pinned_peer_dials_from_listening_port() {
        let a = NodeIdentity::from_seed([1; 32]).unwrap();
        let b = NodeIdentity::from_seed([2; 32]).unwrap();
        let bind = "127.0.0.1:0".parse().unwrap();
        let left = QuicListener::bind(&a, bind, FaultProfile::none()).unwrap();
        let right = QuicListener::bind(&b, bind, FaultProfile::none()).unwrap();
        let dialer = left.peer_dialer();
        tokio::time::timeout(Duration::from_secs(5), async {
            let (outbound, inbound) = tokio::join!(
                QuicLink::connect_via(
                    &dialer,
                    &a,
                    Some(b.node_id()),
                    right.local_addr(),
                    SocketClass::Own,
                    FaultProfile::none()
                ),
                right.accept(SocketClass::Own)
            );
            assert_eq!(outbound.unwrap().peer_id(), b.node_id());
            assert_eq!(inbound.unwrap().remote_addr(), left.local_addr());
        })
        .await
        .unwrap();
    }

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
        let frame = |seq| {
            if seq == 1 {
                // One frame larger than the initial credit must make partial
                // write/read progress without a second stream or split records.
                WireFrame::RelayPacket {
                    packet_id: [0; 12],
                    src: client_id.node_id(),
                    dst: server_id.node_id(),
                    hop_limit: 1,
                    next_hops: Vec::new(),
                    session_id: [0; 16],
                    traffic_class: keystone_proto::wire::TrafficClass::Bulk,
                    ciphertext: vec![0x43; MAX_WIRE_FRAME_BYTES - 256],
                }
            } else {
                WireFrame::Keepalive {
                    seq,
                    timestamp_ms: 0,
                }
            }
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
