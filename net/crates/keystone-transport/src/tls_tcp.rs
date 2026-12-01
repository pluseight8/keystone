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
use crate::{FaultProfile, Result, TransportError};

struct TlsIo {
    stream: TcpStream,
    conn: Connection,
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
        let mut buf = [0u8; 16_384];
        let n = self.stream.read(&mut buf).await?;
        if n == 0 {
            return Err(TransportError::Closed);
        }
        let mut slice: &[u8] = &buf[..n];
        while !slice.is_empty() {
            let read = self
                .conn
                .read_tls(&mut slice)
                .map_err(|e| TransportError::Tls(e.to_string()))?;
            if read == 0 {
                break;
            }
            self.conn
                .process_new_packets()
                .map_err(|e| TransportError::Tls(e.to_string()))?;
        }
        Ok(())
    }

    async fn write_plaintext(&mut self, data: &[u8]) -> Result<()> {
        self.conn
            .writer()
            .write_all(data)
            .map_err(|e| TransportError::Tls(e.to_string()))?;
        self.flush_tls_write().await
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
    tx: mpsc::Sender<Vec<u8>>,
    rx: Arc<Mutex<mpsc::Receiver<Result<(WireFrame, usize)>>>>,
    closed: Arc<std::sync::atomic::AtomicBool>,
    io_task: tokio::task::AbortHandle,
}

impl TlsTcpLink {
    fn spawn_io(
        mut tls: TlsIo,
        peer_id: NodeId,
        remote_addr: SocketAddr,
        socket_class: SocketClass,
        faults: Arc<FaultProfile>,
    ) -> Self {
        let (out_tx, mut out_rx) = mpsc::channel::<Vec<u8>>(256);
        let (in_tx, in_rx) = mpsc::channel::<Result<(WireFrame, usize)>>(256);
        let closed = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let closed_task = closed.clone();

        let io_task = tokio::spawn(async move {
            let mut pending_read_buf = Vec::<u8>::new();
            let mut raw_buf = [0u8; 16_384];

            // Drain any application plaintext that arrived coalesced with the final TLS handshake flight!
            let _ = tls.flush_tls_write().await;
            {
                let mut pt = [0u8; 16_384];
                loop {
                    match tls.conn.reader().read(&mut pt) {
                        Ok(0) => break,
                        Ok(k) => pending_read_buf.extend_from_slice(&pt[..k]),
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                        Err(_) => break,
                    }
                }
                while pending_read_buf.len() >= 4 {
                    let len = u32::from_be_bytes([
                        pending_read_buf[0],
                        pending_read_buf[1],
                        pending_read_buf[2],
                        pending_read_buf[3],
                    ]) as usize;
                    if len == 0 || len > MAX_WIRE_FRAME_BYTES {
                        let _ = in_tx
                            .send(Err(TransportError::Proto(ProtoError::FrameTooLarge {
                                size: len,
                                max: MAX_WIRE_FRAME_BYTES,
                            })))
                            .await;
                        return;
                    }
                    if pending_read_buf.len() < 4 + len {
                        break;
                    }
                    let frame_bytes = pending_read_buf[4..4 + len].to_vec();
                    pending_read_buf.drain(..4 + len);
                    let decoded = WireFrame::decode(&frame_bytes)
                        .map(|f| (f, 4 + len))
                        .map_err(TransportError::Proto);
                    if in_tx.send(decoded).await.is_err() {
                        return;
                    }
                }
            }

            loop {
                if closed_task.load(std::sync::atomic::Ordering::Relaxed) {
                    let _ = tls.stream.shutdown().await;
                    break;
                }
                tokio::select! {
                    maybe_out = out_rx.recv() => {
                        match maybe_out {
                            Some(framed) => {
                                if tls.write_plaintext(&framed).await.is_err() {
                                    let _ = in_tx.send(Err(TransportError::Closed)).await;
                                    break;
                                }
                            }
                            None => {
                                let _ = tls.stream.shutdown().await;
                                break;
                            }
                        }
                    }
                    read_res = tls.stream.read(&mut raw_buf) => {
                        match read_res {
                            Ok(0) | Err(_) => {
                                let _ = in_tx.send(Err(TransportError::Closed)).await;
                                break;
                            }
                            Ok(n) => {
                                let mut slice: &[u8] = &raw_buf[..n];
                                let mut tls_ok = true;
                                while !slice.is_empty() {
                                    match tls.conn.read_tls(&mut slice) {
                                        Ok(0) => break,
                                        Ok(_) => {
                                            if let Err(e) = tls.conn.process_new_packets() {
                                                let _ = in_tx.send(Err(TransportError::Tls(e.to_string()))).await;
                                                tls_ok = false;
                                                break;
                                            }
                                        }
                                        Err(e) => {
                                            let _ = in_tx.send(Err(TransportError::Tls(e.to_string()))).await;
                                            tls_ok = false;
                                            break;
                                        }
                                    }
                                }
                                if !tls_ok {
                                    break;
                                }
                                // Flush any TLS key-update/alert responses
                                let _ = tls.flush_tls_write().await;

                                // Drain decrypted plaintext into pending buffer
                                let mut pt = [0u8; 16_384];
                                loop {
                                    match tls.conn.reader().read(&mut pt) {
                                        Ok(0) => break,
                                        Ok(k) => pending_read_buf.extend_from_slice(&pt[..k]),
                                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                                        Err(_) => break,
                                    }
                                }

                                // Extract complete length-prefixed WireFrames
                                while pending_read_buf.len() >= 4 {
                                    let len = u32::from_be_bytes([
                                        pending_read_buf[0],
                                        pending_read_buf[1],
                                        pending_read_buf[2],
                                        pending_read_buf[3],
                                    ]) as usize;
                                    if len == 0 || len > MAX_WIRE_FRAME_BYTES {
                                        let _ = in_tx.send(Err(TransportError::Proto(ProtoError::FrameTooLarge {
                                            size: len,
                                            max: MAX_WIRE_FRAME_BYTES,
                                        }))).await;
                                        return;
                                    }
                                    if pending_read_buf.len() < 4 + len {
                                        break;
                                    }
                                    let frame_bytes = pending_read_buf[4..4 + len].to_vec();
                                    pending_read_buf.drain(..4 + len);
                                    let decoded = WireFrame::decode(&frame_bytes)
                                        .map(|f| (f, 4 + len))
                                        .map_err(TransportError::Proto);
                                    if in_tx.send(decoded).await.is_err() {
                                        return;
                                    }
                                }
                            }
                        }
                    }
                }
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
        let stream = TcpStream::connect(addr).await?;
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
        let encoded = frame.encode()?;
        let mut framed = Vec::with_capacity(4 + encoded.len());
        framed.extend_from_slice(&(encoded.len() as u32).to_be_bytes());
        framed.extend_from_slice(&encoded);
        let total = framed.len();
        self.tx
            .send(framed)
            .await
            .map_err(|_| TransportError::Closed)?;
        Ok(total)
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
        let material = NodeTlsMaterial::from_identity(identity)?;
        let server_cfg = Arc::new(build_server_tls_config(&material)?);
        let listener = TcpListener::bind(bind_addr).await?;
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
