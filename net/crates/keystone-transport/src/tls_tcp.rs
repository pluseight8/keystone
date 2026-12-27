//! Fallback neighbor transport: TLS 1.3 over TCP (`rustls` + `tokio::net::TcpStream`)
//! with mutual Ed25519 `NodeId` authentication and strict length-prefixed framing.
//!
//! Used automatically when UDP/QUIC is blocked or degraded by network filtering.
//! Never falls back to plaintext TCP and never disables certificate/signature verification.

use std::io::{Read, Write};
use std::net::SocketAddr;
use std::sync::Arc;

use keystone_policy::SocketClass;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::WireFrame;
use keystone_proto::{ProtoError, MAX_WIRE_FRAME_BYTES};
use rustls::pki_types::ServerName;
use rustls::{ClientConnection, Connection, ServerConnection};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{mpsc, Mutex};

use crate::cert::{
    build_client_tls_config, build_server_tls_config, node_id_from_cert, NodeTlsMaterial,
};
use crate::queue::{Pending, ReliableSender, INBOUND_FRAMES};
use crate::{FaultProfile, ReceivedFrame, Result, TransportError};

const SOCKET_READ_BYTES: usize = 16_384;

struct TlsIo {
    stream: TcpStream,
    conn: Connection,
    plaintext: Vec<u8>,
}

impl TlsIo {
    async fn drive_handshake(&mut self) -> Result<()> {
        while self.conn.is_handshaking() {
            self.flush_tls_write().await?;
            if self.conn.wants_read() {
                self.pump_tls_read().await?;
            }
        }
        self.flush_tls_write().await?;
        Ok(())
    }

    async fn flush_tls_write(&mut self) -> Result<()> {
        let mut out = Vec::new();
        while self.conn.wants_write() {
            self.conn
                .write_tls(&mut out)
                .map_err(|e| TransportError::Tls(e.to_string()))?;
        }
        if !out.is_empty() {
            self.stream.write_all(&out).await?;
        }
        Ok(())
    }

    async fn pump_tls_read(&mut self) -> Result<()> {
        let mut buf = [0u8; SOCKET_READ_BYTES];
        let n = self.stream.read(&mut buf).await?;
        if n == 0 {
            return Err(TransportError::Closed);
        }
        self.ingest_tls(&buf[..n])
    }

    fn ingest_tls(&mut self, mut input: &[u8]) -> Result<()> {
        while !input.is_empty() {
            if self
                .conn
                .read_tls(&mut input)
                .map_err(|e| TransportError::Tls(e.to_string()))?
                == 0
            {
                break;
            }
            let ready = self
                .conn
                .process_new_packets()
                .map_err(|e| TransportError::Tls(e.to_string()))?
                .plaintext_bytes_to_read();
            // rustls can stop accepting encrypted input while decrypted records are
            // pending. Drain after *each* process step, including the final handshake flight.
            // One unfinished frame plus one socket read and one partial TLS record can coexist.
            let start = self.plaintext.len();
            let end = start + ready;
            let max = 4 + MAX_WIRE_FRAME_BYTES + 2 * SOCKET_READ_BYTES;
            if end > max {
                return Err(TransportError::Proto(ProtoError::FrameTooLarge {
                    size: end,
                    max,
                }));
            }
            self.plaintext.resize(end, 0);
            self.conn
                .reader()
                .read_exact(&mut self.plaintext[start..])?;
        }
        Ok(())
    }

    /// Returns false when the receiver is full. Keep the remaining plaintext
    /// until its consumer makes room, while still permitting outgoing writes.
    fn deliver_frames(&mut self, tx: &mpsc::Sender<ReceivedFrame>) -> Result<bool> {
        let mut consumed = 0;
        while self.plaintext.len() - consumed >= 4 {
            let frame = &self.plaintext[consumed..];
            let length =
                u32::from_be_bytes(frame[..4].try_into().expect("four-byte prefix")) as usize;
            if length == 0 || length > MAX_WIRE_FRAME_BYTES {
                return Err(TransportError::Proto(ProtoError::FrameTooLarge {
                    size: length,
                    max: MAX_WIRE_FRAME_BYTES,
                }));
            }
            if frame.len() < 4 + length {
                break;
            }
            let slot = match tx.try_reserve() {
                Ok(slot) => slot,
                Err(mpsc::error::TrySendError::Full(_)) => {
                    self.plaintext.drain(..consumed);
                    return Ok(false);
                }
                Err(mpsc::error::TrySendError::Closed(_)) => return Err(TransportError::Closed),
            };
            let message = WireFrame::decode(&frame[4..4 + length])?;
            #[cfg(feature = "benchmark-observer")]
            tracing::trace!(target: "knp_queue", parsed = 4 + length);
            slot.send(Ok((message, 4 + length)));
            consumed += 4 + length;
        }
        self.plaintext.drain(..consumed);
        Ok(true)
    }

    async fn run(
        mut self,
        mut outgoing: mpsc::Receiver<Pending>,
        incoming: &mpsc::Sender<ReceivedFrame>,
        closed: &std::sync::atomic::AtomicBool,
    ) -> Result<()> {
        let mut raw = [0u8; SOCKET_READ_BYTES];
        let mut records = Vec::new();
        let mut offset = 0;
        let mut current: Option<Pending> = None;
        // Include room for the framing prefix and TLS record overhead.
        self.conn
            .set_buffer_limit(Some(MAX_WIRE_FRAME_BYTES + SOCKET_READ_BYTES));
        while !closed.load(std::sync::atomic::Ordering::Relaxed) {
            if offset == records.len() {
                records.clear();
                offset = 0;
                while self.conn.wants_write() {
                    self.conn.write_tls(&mut records)?;
                }
            }
            let receiving = self.deliver_frames(incoming)?;
            // Neither a full socket send buffer nor a full application receive
            // queue may stop the other direction. Keep exactly one incomplete
            // TLS write with its permit and never restart it from byte zero.
            tokio::select! {
                slot = incoming.reserve(), if !receiving => {
                    drop(slot.map_err(|_| TransportError::Closed)?);
                }
                frame = outgoing.recv(), if records.is_empty() => {
                    let Some(frame) = frame else { break; };
                    #[cfg(feature = "benchmark-observer")]
                    tracing::trace!(target: "knp_queue", writing = frame.bytes.len());
                    self.conn.writer().write_all(&frame.bytes)?;
                    current = Some(frame);
                }
                ready = self.stream.writable(), if !records.is_empty() => {
                    ready?;
                    match self.stream.try_write(&records[offset..]) {
                        Ok(0) => return Err(TransportError::Closed),
                        Ok(n) => offset += n,
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue,
                        Err(e) => return Err(e.into()),
                    }
                    if offset == records.len() {
                        #[cfg(feature = "benchmark-observer")]
                        if let Some(frame) = &current {
                            tracing::trace!(target: "knp_queue", submitted = frame.bytes.len());
                        }
                        drop(current.take());
                    }
                }
                ready = self.stream.readable(), if receiving && !self.conn.wants_write() => {
                    ready?;
                    match self.stream.try_read(&mut raw) {
                        Ok(0) => return Err(TransportError::Closed),
                        Ok(n) => self.ingest_tls(&raw[..n])?,
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue,
                        Err(e) => return Err(e.into()),
                    }
                }
            }
        }
        self.stream.shutdown().await?;
        Ok(())
    }

    fn peer_node_id(&self) -> Result<NodeId> {
        let certs = self
            .conn
            .peer_certificates()
            .ok_or_else(|| TransportError::Tls("missing peer certificate".into()))?;
        let leaf = certs
            .first()
            .ok_or_else(|| TransportError::Tls("empty peer cert chain".into()))?;
        node_id_from_cert(leaf).map_err(|e| TransportError::Tls(e.to_string()))
    }
}

#[derive(Clone)]
pub struct TlsTcpLink {
    peer_id: NodeId,
    remote_addr: SocketAddr,
    socket_class: SocketClass,
    faults: Arc<FaultProfile>,
    tx: ReliableSender,
    rx: Arc<Mutex<mpsc::Receiver<ReceivedFrame>>>,
    closed: Arc<std::sync::atomic::AtomicBool>,
    io_task: tokio::task::AbortHandle,
}

impl TlsTcpLink {
    fn spawn_io(
        tls: TlsIo,
        peer_id: NodeId,
        remote_addr: SocketAddr,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Self {
        // Limit unsent data while leaving room for unacknowledged bytes in
        // flight. This setting is per socket and optional on older kernels.
        #[cfg(any(target_os = "linux", target_os = "android"))]
        let _ = socket2::SockRef::from(&tls.stream).set_tcp_notsent_lowat(16 * 1024);
        let (out_tx, out_rx) = ReliableSender::new();
        let (in_tx, in_rx) = mpsc::channel::<ReceivedFrame>(INBOUND_FRAMES);
        let closed = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let closed_task = closed.clone();

        let io_task = tokio::spawn(async move {
            if let Err(error) = tls.run(out_rx, &in_tx, &closed_task).await {
                let _ = in_tx.send(Err(error)).await;
            }
        });

        Self {
            peer_id,
            remote_addr,
            socket_class,
            faults,
            tx: out_tx,
            rx: Arc::new(Mutex::new(in_rx)),
            closed,
            io_task: io_task.abort_handle(),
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
        let stream = match dialer {
            crate::NeighborDialer::System | crate::NeighborDialer::Shared(_) => {
                TcpStream::connect(addr).await?
            }
            #[cfg(target_os = "linux")]
            crate::NeighborDialer::Vpn(vpn) => vpn.tcp(addr)?.connect(addr).await?,
        };
        Self::from_connected_stream(identity, expected_peer, stream, addr, socket_class, faults)
            .await
    }

    /// The caller configured and connected this socket, for example to bind
    /// Android's protected transport to a physical network before dialing.
    pub async fn from_connected_stream(
        identity: &NodeIdentity,
        expected_peer: Option<NodeId>,
        stream: TcpStream,
        addr: SocketAddr,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Result<Self> {
        if stream.peer_addr()? != addr {
            return Err(TransportError::PeerMismatch);
        }
        let material = NodeTlsMaterial::from_identity(identity)?;
        let cfg = Arc::new(build_client_tls_config(&material, expected_peer)?);
        let sni_str = expected_peer
            .map(|id| format!("{}.keystone.invalid", id.short_hex()))
            .unwrap_or_else(|| "peer.keystone.invalid".into());
        let server_name =
            ServerName::try_from(sni_str).map_err(|e| TransportError::Tls(e.to_string()))?;

        let _ = stream.set_nodelay(true);
        let conn = ClientConnection::new(cfg, server_name)
            .map_err(|e| TransportError::Tls(e.to_string()))?;
        let mut tls = TlsIo {
            stream,
            conn: Connection::Client(conn),
            plaintext: Vec::new(),
        };
        tokio::time::timeout(std::time::Duration::from_secs(3), tls.drive_handshake())
            .await
            .map_err(|_| TransportError::Timeout)??;
        let peer_id = tls.peer_node_id()?;
        if let Some(exp) = expected_peer {
            if peer_id != exp {
                return Err(TransportError::PeerMismatch);
            }
        }
        Ok(Self::spawn_io(tls, peer_id, addr, socket_class, faults))
    }

    pub fn peer_id(&self) -> NodeId {
        self.peer_id
    }

    pub fn socket_class(&self) -> SocketClass {
        self.socket_class
    }

    pub fn remote_addr(&self) -> SocketAddr {
        self.remote_addr
    }

    pub async fn send_frame(&self, frame: &WireFrame) -> Result<usize> {
        if self.closed.load(std::sync::atomic::Ordering::Relaxed) {
            return Err(TransportError::Closed);
        }
        self.faults.maybe_delay().await;
        if self.faults.should_drop() {
            return Ok(0);
        }
        self.tx.encode_and_send(|| frame.encode()).await
    }

    pub async fn recv_frame(&self) -> Result<(WireFrame, usize)> {
        let mut guard = self.rx.lock().await;
        guard.recv().await.unwrap_or(Err(TransportError::Closed))
    }

    pub fn close(&self) {
        self.closed
            .store(true, std::sync::atomic::Ordering::Relaxed);
        self.io_task.abort();
    }
}

pub struct TlsTcpListener {
    listener: TcpListener,
    server_cfg: Arc<rustls::ServerConfig>,
    local_addr: SocketAddr,
    faults: Arc<FaultProfile>,
}

impl TlsTcpListener {
    pub async fn bind(
        identity: &NodeIdentity,
        bind_addr: SocketAddr,
        faults: Arc<FaultProfile>,
    ) -> Result<Self> {
        Self::from_listener(identity, TcpListener::bind(bind_addr).await?, faults)
    }

    pub fn from_listener(
        identity: &NodeIdentity,
        listener: TcpListener,
        faults: Arc<FaultProfile>,
    ) -> Result<Self> {
        let material = NodeTlsMaterial::from_identity(identity)?;
        let server_cfg = Arc::new(build_server_tls_config(&material)?);
        let local_addr = listener.local_addr()?;
        Ok(Self {
            listener,
            server_cfg,
            local_addr,
            faults,
        })
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.local_addr
    }

    pub async fn accept(&self, socket_class: SocketClass) -> Result<TlsTcpLink> {
        self.accept_if(socket_class, |_| std::future::ready(true))
            .await
    }

    pub async fn accept_if<F>(
        &self,
        socket_class: SocketClass,
        admit: impl FnOnce(SocketAddr) -> F,
    ) -> Result<TlsTcpLink>
    where
        F: std::future::Future<Output = bool>,
    {
        let (stream, remote_addr) = self.listener.accept().await?;
        if !admit(remote_addr).await {
            return Err(TransportError::PolicyRejected);
        }
        let _ = stream.set_nodelay(true);
        let conn = ServerConnection::new(self.server_cfg.clone())
            .map_err(|e| TransportError::Tls(e.to_string()))?;
        let mut tls = TlsIo {
            stream,
            conn: Connection::Server(conn),
            plaintext: Vec::new(),
        };
        tokio::time::timeout(std::time::Duration::from_secs(3), tls.drive_handshake())
            .await
            .map_err(|_| TransportError::Timeout)??;
        let peer_id = tls.peer_node_id()?;
        Ok(TlsTcpLink::spawn_io(
            tls,
            peer_id,
            remote_addr,
            socket_class,
            self.faults.clone(),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{dial_with_fallback, QuicListener};
    use keystone_proto::wire::TransportKind;
    use std::time::Duration;

    #[tokio::test]
    async fn coalesced_tls_records_deliver_each_large_frame_in_order() {
        use keystone_proto::wire::TrafficClass;
        let server_id = NodeIdentity::generate().unwrap();
        let server_material = NodeTlsMaterial::from_identity(&server_id).unwrap();
        let client_material =
            NodeTlsMaterial::from_identity(&NodeIdentity::generate().unwrap()).unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let (client_socket, server_socket) = tokio::join!(
            TcpStream::connect(listener.local_addr().unwrap()),
            listener.accept()
        );
        let client_config =
            build_client_tls_config(&client_material, Some(server_id.node_id())).unwrap();
        let server_config = build_server_tls_config(&server_material).unwrap();
        let mut client = TlsIo {
            stream: client_socket.unwrap(),
            conn: Connection::Client(
                ClientConnection::new(
                    Arc::new(client_config),
                    ServerName::try_from("peer.keystone.invalid").unwrap(),
                )
                .unwrap(),
            ),
            plaintext: Vec::new(),
        };
        let mut server = TlsIo {
            stream: server_socket.unwrap().0,
            conn: Connection::Server(ServerConnection::new(Arc::new(server_config)).unwrap()),
            plaintext: Vec::new(),
        };
        let (a, b) = tokio::join!(client.drive_handshake(), server.drive_handshake());
        a.unwrap();
        b.unwrap();

        let mut wire = Vec::new();
        let mut expected = Vec::new();
        let sizes = [64, 511, 1199, 4096, 8191, 12000, 16300];
        let mut mixed_start = 0;
        for seq in 0u8..48 {
            if seq == 24 {
                mixed_start = wire.len();
            }
            let size = if seq < 24 {
                8192
            } else {
                sizes[usize::from(seq - 24) % sizes.len()]
            };
            let frame = WireFrame::RelayPacket {
                packet_id: [seq; 12],
                src: NodeId([1; 32]),
                dst: server_id.node_id(),
                hop_limit: 1,
                next_hops: Vec::new(),
                session_id: [2; 16],
                traffic_class: TrafficClass::Bulk,
                ciphertext: vec![seq; size],
            };
            let encoded = frame.encode().unwrap();
            let mut plain = (encoded.len() as u32).to_be_bytes().to_vec();
            plain.extend_from_slice(&encoded);
            client.conn.writer().write_all(&plain).unwrap();
            while client.conn.wants_write() {
                client.conn.write_tls(&mut wire).unwrap();
            }
            expected.push((frame, plain.len()));
        }
        let (tx, mut rx) = mpsc::channel(expected.len());
        // TCP segmentation is arbitrary. One read here ends inside one TLS record
        // and the next contains its tail plus one complete application record.
        for chunk in wire[..mixed_start].chunks(SOCKET_READ_BYTES) {
            server.ingest_tls(chunk).unwrap();
            assert!(server.deliver_frames(&tx).unwrap());
        }
        let mut tail = &wire[mixed_start..];
        for fragment in [1, 3, 73, 1399, 8192, SOCKET_READ_BYTES]
            .into_iter()
            .cycle()
        {
            if tail.is_empty() {
                break;
            }
            let (part, rest) = tail.split_at(fragment.min(tail.len()));
            server.ingest_tls(part).unwrap();
            assert!(server.deliver_frames(&tx).unwrap());
            tail = rest;
        }
        assert!(server.plaintext.is_empty());
        for packet in expected {
            assert_eq!(rx.try_recv().unwrap().unwrap(), packet);
        }
    }

    #[tokio::test]
    async fn full_receive_queue_still_allows_reverse_tls_writes() {
        let server_id = NodeIdentity::from_seed([0x71; 32]).unwrap();
        let client_id = NodeIdentity::from_seed([0x72; 32]).unwrap();
        let listener = TlsTcpListener::bind(
            &server_id,
            "127.0.0.1:0".parse().unwrap(),
            FaultProfile::none(),
        )
        .await
        .unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let (client, server) = tokio::join!(
                TlsTcpLink::connect(
                    &client_id,
                    Some(server_id.node_id()),
                    listener.local_addr(),
                    SocketClass::Own,
                    FaultProfile::none(),
                ),
                listener.accept(SocketClass::Own)
            );
            let (client, server) = (client.unwrap(), server.unwrap());
            let marker = |seq| WireFrame::Keepalive {
                seq,
                timestamp_ms: 0,
            };
            let count = INBOUND_FRAMES as u64 * 4;
            for seq in 0..count {
                client.send_frame(&marker(seq)).await.unwrap();
            }
            while server.rx.lock().await.len() < INBOUND_FRAMES {
                tokio::task::yield_now().await;
            }
            // Regresses a pump that awaits receive-channel capacity without
            // servicing its socket writes. Drain only after the reverse reply.
            server.send_frame(&marker(count)).await.unwrap();
            assert_eq!(client.recv_frame().await.unwrap().0, marker(count));
            for seq in 0..count {
                assert_eq!(server.recv_frame().await.unwrap().0, marker(seq));
            }
        })
        .await
        .expect("full inbound queue stalled duplex TLS");
    }

    #[tokio::test]
    async fn quic_datagram_primary_and_tls_tcp_fallback_when_udp_blocked() {
        let server_id = NodeIdentity::from_seed([0x10; 32]).unwrap();
        let client_id = NodeIdentity::from_seed([0x20; 32]).unwrap();
        let server_faults = FaultProfile::none();

        let q_listener = QuicListener::bind(
            &server_id,
            "127.0.0.1:0".parse().unwrap(),
            server_faults.clone(),
        )
        .unwrap();
        let t_listener = TlsTcpListener::bind(
            &server_id,
            "127.0.0.1:0".parse().unwrap(),
            server_faults.clone(),
        )
        .await
        .unwrap();
        let q_addr = q_listener.local_addr();
        let t_addr = t_listener.local_addr();

        let q_task = tokio::spawn(async move {
            let link = q_listener.accept(SocketClass::Own).await.unwrap();
            let (frame, _) = link.recv_frame().await.unwrap();
            link.send_frame(&frame, true).await.unwrap();
        });
        let t_task = tokio::spawn(async move {
            let link = t_listener.accept(SocketClass::Own).await.unwrap();
            let (frame, _) = link.recv_frame().await.unwrap();
            link.send_frame(&frame).await.unwrap();
        });

        // 1. Normal network -> picks QUIC DATAGRAM
        let c1 = dial_with_fallback(
            &client_id,
            Some(server_id.node_id()),
            Some(q_addr),
            Some(t_addr),
            SocketClass::Own,
            FaultProfile::none(),
            Duration::from_secs(2),
        )
        .await
        .unwrap();
        assert_eq!(c1.kind(), TransportKind::QuicDatagram);
        assert_eq!(c1.peer_id(), server_id.node_id());
        let ping = WireFrame::Keepalive {
            seq: 1,
            timestamp_ms: 99,
        };
        c1.send_frame(&ping, true).await.unwrap();
        let (echo, _) = c1.recv_frame().await.unwrap();
        assert_eq!(echo, ping);
        q_task.await.unwrap();

        // 2. UDP blocked -> automatically falls back to TLS 1.3 over TCP!
        let blocked_udp = FaultProfile::none();
        blocked_udp
            .block_udp
            .store(true, std::sync::atomic::Ordering::Relaxed);
        let c2 = dial_with_fallback(
            &client_id,
            Some(server_id.node_id()),
            Some(q_addr),
            Some(t_addr),
            SocketClass::Own,
            blocked_udp,
            Duration::from_millis(400),
        )
        .await
        .unwrap();
        assert_eq!(c2.kind(), TransportKind::TlsTcp);
        assert_eq!(c2.peer_id(), server_id.node_id());
        c2.send_frame(&ping, false).await.unwrap();
        let (echo2, _) = c2.recv_frame().await.unwrap();
        assert_eq!(echo2, ping);
        t_task.await.unwrap();
    }

    #[tokio::test]
    async fn tls_handshake_rejects_wrong_expected_peer_identity() {
        let server_id = NodeIdentity::from_seed([0x31; 32]).unwrap();
        let wrong_expected = NodeIdentity::from_seed([0x32; 32]).unwrap();
        let client_id = NodeIdentity::from_seed([0x33; 32]).unwrap();

        let t_listener = TlsTcpListener::bind(
            &server_id,
            "127.0.0.1:0".parse().unwrap(),
            FaultProfile::none(),
        )
        .await
        .unwrap();
        let t_addr = t_listener.local_addr();
        tokio::spawn(async move {
            let _ = t_listener.accept(SocketClass::Own).await;
        });

        let res = TlsTcpLink::connect(
            &client_id,
            Some(wrong_expected.node_id()),
            t_addr,
            SocketClass::Own,
            FaultProfile::none(),
        )
        .await;
        assert!(
            res.is_err(),
            "wrong peer identity must be rejected in TLS handshake"
        );
    }
}
