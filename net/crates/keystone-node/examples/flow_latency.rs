//! Linux loopback test of a KNP path probe queued alongside a CLI TCP upload.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_proto::{
    identity::{NodeId, NodeIdentity},
    wire::{ExitPolicySummary, RoleFlags, TransportKind},
};
use keystone_router::PathCandidate;
use serde_json::{json, Value};
use std::{net::SocketAddr, path::Path, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
    process::Command,
    time::{timeout, Instant},
};

const SIZE: usize = 1024 * 1024;
const MARK: usize = SIZE / 4;

async fn receive(service: &mut TcpStream, data: &mut [u8]) -> (usize, Instant) {
    let mut count = 0;
    while count < data.len() {
        match service.read(&mut data[count..]).await {
            Ok(0) | Err(_) => break,
            Ok(n) => count += n,
        }
    }
    (count, Instant::now())
}

async fn trial(worker: &Path, mode: &str) -> Result<Value> {
    let directory = tempfile::tempdir()?;
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let target = listener.local_addr()?;
    let mut cfg = NodeConfig::test_participant("flow-latency");
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    cfg.policy.exit_policy = Some(ExitPolicySummary {
        allow_udp: false,
        allow_dns: false,
        allow_ipv6: false,
        allow_nat64: false,
        allowed_ports: vec![target.port()],
        ..Default::default()
    });
    cfg.exit_testbed_allowlist = vec![target];
    cfg.ledger_path = Some(directory.path().join("usage.json"));
    let exit = KeystoneNode::start(NodeIdentity::generate()?, cfg).await?;
    let (endpoint, kind) = match mode {
        "tls" => (format!("-,{}", exit.tls_tcp_addr()), TransportKind::TlsTcp),
        "quic" => (
            format!("{},-", exit.quic_endpoint().context("QUIC unavailable")?),
            TransportKind::QuicDatagram,
        ),
        _ => anyhow::bail!("choose tls or quic"),
    };
    let pin = exit.node_id().to_hex();
    let mut child = Command::new(worker)
        .args([
            "forward",
            "--contact",
            &format!("{pin}@{endpoint}"),
            "--exit-id",
            &pin,
            "--destination",
            &target.to_string(),
        ])
        .env("TOKIO_WORKER_THREADS", "2")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()?;
    let mut line = String::new();
    BufReader::new(child.stdout.take().context("forward stdout")?)
        .read_line(&mut line)
        .await?;
    let address: SocketAddr = line
        .trim()
        .parse()
        .context("forward listener unavailable")?;
    ensure!(address.ip().is_loopback());
    let mut app = TcpStream::connect(address).await?;
    let (mut service, source) = listener.accept().await?;
    ensure!(source.ip().is_loopback());
    let neighbors = exit.snapshot().await.neighbors;
    ensure!(neighbors.len() == 1);
    let peer = NodeId::from_hex(&neighbors[0])?;
    let path = PathCandidate::direct(peer, kind);
    let probe = || async {
        let started = Instant::now();
        exit.probe_path(peer, &path).await.ok()?;
        Some(started.elapsed().as_micros())
    };
    let idle = probe().await.context("idle probe failed")?;
    let payload: Vec<u8> = (0..SIZE).map(|i| (i ^ (i >> 12)) as u8).collect();
    let mut data = vec![0; SIZE];
    let started = Instant::now();
    // At 256 KiB a CLI stream has emitted at least 64 data records. Keep
    // reading immediately while a single probe runs over this same link.
    let upload = async {
        let (first, ended) = receive(&mut service, &mut data[..MARK]).await;
        if first < MARK {
            return (first, ended, None, None);
        }
        let issued = started.elapsed().as_micros();
        let (during, (tail, ended)) =
            tokio::join!(biased; probe(), receive(&mut service, &mut data[MARK..]));
        (MARK + tail, ended, Some(issued), during)
    };
    let (sent, (count, ended, issued, during)) = tokio::join!(app.write_all(&payload), upload);
    ensure!(data[..count] == payload[..count], "TCP payload mismatch");
    let complete = sent.is_ok() && count == SIZE;
    let after = probe().await;
    let ack = if complete {
        service.write_all(b"ok").await?;
        let mut reply = [0; 2];
        app.read_exact(&mut reply).await?;
        ensure!(reply == *b"ok");
        true
    } else {
        false
    };
    drop(service);
    drop(app);
    let success = child.wait().await?.success();
    exit.shutdown().await;
    Ok(json!({
        "mode":mode, "expected_bytes":SIZE, "verified_bytes":count,
        "ack_verified":ack, "forward_success":success,
        "idle_us":idle, "probe_start_us":issued, "probe_threshold_bytes":MARK,
        "during_us":during, "upload_end_us":(ended-started).as_micros(), "after_us":after,
    }))
}

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<()> {
    let interfaces = std::fs::read_to_string("/proc/net/dev")?;
    ensure!(
        interfaces
            .lines()
            .filter_map(|line| line.split_once(':'))
            .map(|(name, _)| name.trim())
            .eq(["lo"]),
        "use an isolated network namespace with only loopback"
    );
    let args: Vec<_> = std::env::args().skip(1).collect();
    ensure!(args.len() == 2, "usage: flow_latency WORKER tls|quic");
    let row = timeout(
        Duration::from_secs(12),
        trial(Path::new(&args[0]), &args[1]),
    )
    .await??;
    println!("{row}");
    Ok(())
}
