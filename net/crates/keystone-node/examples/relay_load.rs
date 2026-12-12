//! Private relay-load fixture. The only exit destination is a local UDP echo.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::{NetworkPolicyConfig, SocketClass};
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::{ExitPolicySummary, RoleFlags};
use keystone_router::RouteRequirement;
use serde_json::{json, Value};
use std::net::{Ipv4Addr, SocketAddr};
use std::time::Duration;
use tokio::net::UdpSocket;
use tokio::task::JoinSet;
use tokio::time::{sleep_until, timeout, Instant};

const EXIT: Ipv4Addr = Ipv4Addr::new(198, 18, 25, 2);

fn fixture_input() -> Result<Vec<String>> {
    let mut line = String::new();
    std::io::stdin().read_line(&mut line)?;
    Ok(line.split_whitespace().map(str::to_owned).collect())
}

async fn serve(quic: bool) -> Result<()> {
    let echo = UdpSocket::bind("127.0.0.1:0").await?;
    let destination = echo.local_addr()?;
    let mut cfg = NodeConfig::test_participant("exit");
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    let pins = fixture_input()?;
    ensure!(matches!(pins.len(), 3 | 4));
    for pin in &pins {
        cfg.discovery_pins.push(NodeId::from_hex(pin)?);
    }
    cfg.policy.exit_policy = Some(ExitPolicySummary {
        allow_tcp: false,
        allow_udp: true,
        allow_dns: false,
        allow_ipv6: false,
        allowed_ports: vec![destination.port()],
        ..Default::default()
    });
    cfg.exit_testbed_allowlist = vec![destination];
    if quic {
        cfg.bind_quic = SocketAddr::from((EXIT, 0));
    } else {
        cfg.bind_tls_tcp = SocketAddr::from((EXIT, 0));
    }
    let node = KeystoneNode::start(NodeIdentity::generate()?, cfg).await?;
    let addr = if quic {
        node.quic_endpoint().context("no QUIC endpoint")?
    } else {
        node.tls_tcp_addr()
    };
    println!(
        "READY {} {} {}",
        node.node_id().to_hex(),
        addr.port(),
        destination.port()
    );
    let mut buffer = [0; 2048];
    loop {
        let (len, sender) = echo.recv_from(&mut buffer).await?;
        ensure!(sender.ip().is_loopback());
        echo.send_to(&buffer[..len], sender).await?;
    }
}

#[derive(Clone, Copy)]
struct Run {
    exit: NodeId,
    port: u16,
    seconds: u32,
    start: Instant,
    transit_inflight: Option<usize>,
    schedule: Option<Schedule>,
}

#[derive(Clone, Copy, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum Schedule {
    Aligned,
    Staggered,
    Paced,
}

fn dispatch_at(
    due: Instant,
    flow: u8,
    schedule: Option<Schedule>,
    half_period: Duration,
    previous: Option<Instant>,
) -> Instant {
    if flow == 0 || matches!(schedule, None | Some(Schedule::Aligned)) {
        return due;
    }
    let target = if flow == 2 { due + half_period } else { due };
    match (schedule, previous) {
        (Some(Schedule::Paced), Some(last)) => target.max(last + half_period),
        _ => target,
    }
}

fn take_transit_inflight(args: &[String]) -> Result<(&[String], Option<usize>)> {
    match args {
        [rest @ .., flag, choice] if flag == "--transit-inflight" => {
            ensure!(
                matches!(choice.as_str(), "32" | "64" | "96"),
                "expected 32, 64 or 96 outstanding requests per transit client"
            );
            Ok((rest, Some(choice.parse()?)))
        }
        _ => Ok((args, None)),
    }
}

fn inflight_limit(flow: u8, transit_inflight: Option<usize>) -> usize {
    if flow == 0 {
        96
    } else {
        transit_inflight.unwrap_or(96)
    }
}

enum Observation {
    Verified(u128, bool, bool),
    TimedOut,
    Failed,
}

async fn load(node: &KeystoneNode, run: Run, flow: u8, rate: u32) -> Result<Value> {
    let len = if flow == 0 { 96 } else { 768 };
    // This JoinSet belongs to just one origin. Keep the relay's own limit.
    let limit = inflight_limit(flow, run.transit_inflight);
    let mut peak = 0;
    let count = run.seconds * rate;
    let end = run.start + Duration::from_secs(u64::from(run.seconds));
    let mut pending = JoinSet::new();
    let mut replies = Vec::new();
    let mut attempted = 0;
    let mut late = 0;
    let mut previous = None;
    let mut short_gaps = 0;
    let mut after_end = 0;
    let half_period = Duration::from_nanos(500_000_000 / u64::from(rate.max(1)));
    for i in 0..count {
        let due = run.start + Duration::from_nanos(u64::from(i) * 1_000_000_000 / u64::from(rate));
        // Only change when synthetic clients launch. Their original due time
        // remains the basis for both latency and the 150 ms observation.
        sleep_until(dispatch_at(due, flow, run.schedule, half_period, previous)).await;
        while let Some(result) = pending.try_join_next() {
            replies.push(result?);
        }
        let now = Instant::now();
        if now >= end {
            after_end += 1;
            continue;
        }
        if pending.len() >= limit {
            continue;
        }
        if flow != 0 && run.schedule.is_some() {
            if previous.is_some_and(|last| now - last < half_period) {
                short_gaps += 1;
            }
            previous = Some(now);
        }
        late = late.max(due.elapsed().as_micros());
        attempted += 1;
        peak = peak.max(pending.len() + 1);
        let node = node.clone();
        pending.spawn(async move {
            let mut payload = vec![flow; len];
            payload[..4].copy_from_slice(&i.to_be_bytes());
            let start = Instant::now();
            let request = node.send_exit_udp(run.exit, "127.0.0.1", run.port, &payload);
            let body = match timeout(Duration::from_secs(4), request).await {
                Ok(Ok(body)) => body,
                Ok(Err(_)) => return Ok(Observation::Failed),
                Err(_) => return Ok(Observation::TimedOut),
            };
            ensure!(body == payload, "corrupt or misdirected reply");
            let verified = Instant::now();
            // Count scheduling lag against the deadline, unlike the request RTT.
            Ok::<_, anyhow::Error>(Observation::Verified(
                (verified - start).as_micros(),
                verified <= end,
                verified <= due + Duration::from_millis(150),
            ))
        });
    }
    while let Some(result) = pending.join_next().await {
        replies.push(result?);
    }
    let mut times = Vec::new();
    let mut bytes = 0;
    let mut by_deadline = 0;
    let mut timed_out = 0;
    let mut failed = 0;
    for reply in replies {
        match reply? {
            Observation::TimedOut => timed_out += 1,
            Observation::Failed => failed += 1,
            Observation::Verified(us, in_window, timely) => {
                times.push(us);
                if timely {
                    by_deadline += 1;
                }
                if in_window {
                    bytes += len;
                }
            }
        }
    }
    ensure!(times.len() + timed_out + failed == attempted as usize);
    ensure!(count == 0 || !times.is_empty(), "flow received no replies");
    times.sort_unstable();
    let q = |pc: usize| times.get((times.len() * pc).div_ceil(100).saturating_sub(1));
    let mut result = json!({"offered":count, "attempted":attempted, "verified":times.len(),
        "by_due_plus_150ms":by_deadline,
        "returned_bytes_in_window":bytes, "max_schedule_lag_us":late, "payload_bytes": len,
        "rtt_us":{"p50":q(50),"p95":q(95),"p99":q(99),"max":times.last()}});
    if flow != 0 && run.schedule.is_some() {
        result["launch_gaps_below_half_period"] = json!(short_gaps);
    }
    if run.transit_inflight.is_some() {
        result["inflight_limit"] = json!(limit);
        result["peak_inflight"] = json!(peak);
        result["timed_out"] = json!(timed_out);
        result["request_failed"] = json!(failed);
    }
    if run.transit_inflight.is_some() || (flow != 0 && run.schedule.is_some()) {
        result["skipped_after_end"] = json!(after_end);
        result["skipped_at_capacity"] = json!(count - attempted - after_end);
    }
    Ok(result)
}

async fn probe(quic: bool, args: &[String]) -> Result<()> {
    let (args, transit_inflight) = take_transit_inflight(args)?;
    let (args, schedule) = match args {
        [rest @ .., flag, choice] if flag == "--transit-schedule" => {
            let mode = match choice.as_str() {
                "aligned" => Schedule::Aligned,
                "staggered" => Schedule::Staggered,
                "paced" => Schedule::Paced,
                _ => anyhow::bail!("unknown transit schedule"),
            };
            (rest, Some(mode))
        }
        _ => (args, None),
    };
    ensure!(matches!(args.len(), 3 | 4), "run via relay_load_lab.py");
    let seconds = args[0].parse::<u32>()?;
    let transit_rate = args[1].parse::<u32>()?;
    let hops = args[2].parse::<usize>()?;
    let cap = args
        .get(3)
        .map(|v| v.parse::<u64>())
        .transpose()?
        .unwrap_or_else(|| NetworkPolicyConfig::default().max_transit_bytes_per_sec);
    ensure!(
        cap > 0,
        "the relay fixture requires a positive transit budget"
    );
    ensure!((1..=90).contains(&seconds) && transit_rate <= 500 && (1..=2).contains(&hops));
    // The runner passes only ephemeral public discovery pins over local pipes.
    let mut identities = Vec::new();
    for _ in 0..hops + 2 {
        identities.push(NodeIdentity::generate()?);
    }
    let mut pins: Vec<_> = identities.iter().map(NodeIdentity::node_id).collect();
    println!(
        "PINS {}",
        pins.iter()
            .map(|p| p.to_hex())
            .collect::<Vec<_>>()
            .join(" ")
    );
    let ready = fixture_input()?;
    ensure!(ready.len() == 3);
    let exit = NodeId::from_hex(&ready[0])?;
    let gateway = SocketAddr::from((EXIT, ready[1].parse::<u16>()?));
    let port = ready[2].parse::<u16>()?;
    pins.push(exit);
    let mut nodes = Vec::new();
    for (index, identity) in identities.into_iter().enumerate() {
        let mut cfg = NodeConfig::test_participant("relay load");
        cfg.discovery_pins = pins
            .iter()
            .copied()
            .filter(|id| *id != identity.node_id())
            .collect();
        if index < hops {
            cfg.policy.roles = RoleFlags::RELAY_NODE;
        }
        if index == 0 {
            cfg.policy.low_latency_mode = true;
            cfg.policy.max_transit_bytes_per_sec = cap;
            cfg.initial_underlay.own_app_active_load = true;
        }
        nodes.push(KeystoneNode::start(identity, cfg).await?);
    }
    let relay = &nodes[0];
    relay
        .connect_neighbor(
            Some(exit),
            quic.then_some(gateway),
            (!quic).then_some(gateway),
            SocketClass::Own,
        )
        .await?;
    let request = RouteRequirement {
        require_exit: true,
        require_udp: true,
        allow_udp_transport: quic,
        ..Default::default()
    };
    relay.prepare_exit(exit, &request).await?;
    // Local first legs always use TLS. Both clients share the shaped last leg.
    for (index, node) in nodes.iter().enumerate().skip(1) {
        let upstream = &nodes[index.min(hops) - 1];
        node.connect_neighbor(
            Some(upstream.node_id()),
            None,
            Some(upstream.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await?;
    }
    let clients = &nodes[hops..];
    for client in clients {
        let path = client.prepare_exit(exit, &request).await?;
        ensure!(path.primary.extra_hops() == hops, "unexpected route length");
    }
    let before = relay.snapshot().await;
    let effective = relay.effective_policy().await.transit.effective_rate_bps;
    ensure!((1..=cap).contains(&effective));
    ensure!(
        before.assist_allowed && before.low_latency_mode && before.underlay.own_app_active_load
    );
    ensure!(before.active_exit_first_hop == Some(exit.to_hex()));
    let run = Run {
        transit_inflight,
        exit,
        port,
        seconds,
        start: Instant::now() + Duration::from_millis(50),
        schedule,
    };
    let mut peak_queue = 0;
    let mut timer = tokio::time::interval(Duration::from_millis(50));
    let workload = async {
        tokio::try_join!(
            load(relay, run, 0, 50),
            load(&clients[0], run, 1, transit_rate),
            load(&clients[1], run, 2, transit_rate)
        )
    };
    tokio::pin!(workload);
    let (own, a, b) = loop {
        tokio::select! {
            res = &mut workload => break res?,
            _ = timer.tick() => {
                peak_queue = peak_queue.max(relay.snapshot().await.scheduler.current_transit_bytes);
            }
        }
    };
    let after = relay.snapshot().await;
    let forwarded = after.relay_packets_forwarded - before.relay_packets_forwarded;
    ensure!(transit_rate == 0 || forwarded > 0);
    let (first, last) = (&before.accounting, &after.accounting);
    ensure!(
        first.day_index == last.day_index,
        "ledger date boundary in trial"
    );
    let own_bytes = last.daily_own_app.total() - first.daily_own_app.total();
    let transit_bytes = last.daily_transit.total() - first.daily_transit.total();
    ensure!(own_bytes > 0 && (transit_rate == 0 || transit_bytes > 0));
    let mut result = json!({
        "transit_cap_Bps":cap, "transit_effective_Bps":effective,
        "own":own, "transit":[a,b], "forwarded":forwarded,
        "policy_blocked":after.relay_packets_blocked_policy-before.relay_packets_blocked_policy,
        "scheduler_transit_dropped":after.scheduler.transit_dropped-before.scheduler.transit_dropped,
        "sampled_transit_queue_max_bytes":peak_queue,
        "knp_own_bytes":own_bytes, "knp_transit_bytes":transit_bytes,
        "knp_overhead_bytes":last.daily_overhead.total()-first.daily_overhead.total(),
    });
    if let Some(schedule) = schedule {
        result["transit_schedule"] = json!(schedule);
    }
    if let Some(limit) = transit_inflight {
        result["transit_inflight"] = json!(limit);
    }
    println!("{result}");
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    ensure!(args.len() >= 2 && matches!(args[1].as_str(), "quic" | "tls"));
    let quic = args[1] == "quic";
    match (args[0].as_str(), args.len()) {
        ("serve", 2) => serve(quic).await,
        ("probe", 5..=10) => probe(quic, &args[2..]).await,
        _ => anyhow::bail!("run via relay_load_lab.py"),
    }
}

#[test]
fn transit_timing_preserves_own_and_bounds_only_paced_catchup() {
    let due = Instant::now();
    let half = Duration::from_millis(4);
    let previous = Some(due + half * 3);
    for mode in [
        None,
        Some(Schedule::Aligned),
        Some(Schedule::Staggered),
        Some(Schedule::Paced),
    ] {
        assert_eq!(dispatch_at(due, 0, mode, half, previous), due);
    }
    for mode in [None, Some(Schedule::Aligned)] {
        assert_eq!(dispatch_at(due, 2, mode, half, previous), due);
    }
    for mode in [Some(Schedule::Staggered), Some(Schedule::Paced)] {
        assert_eq!(dispatch_at(due, 1, mode, half, None), due);
        assert_eq!(dispatch_at(due, 2, mode, half, None), due + half);
    }
    assert_eq!(
        dispatch_at(due, 2, Some(Schedule::Staggered), half, previous),
        due + half
    );
    assert_eq!(
        dispatch_at(due, 2, Some(Schedule::Paced), half, previous),
        due + half * 4
    );
}

#[test]
fn transit_limit_is_per_client_and_leaves_own_window_at_96() {
    let args = [
        "16",
        "300",
        "1",
        "10485760",
        "--transit-schedule",
        "aligned",
    ]
    .map(str::to_owned);
    assert_eq!(take_transit_inflight(&args).unwrap(), (&args[..], None));
    for flow in 0..=2 {
        assert_eq!(inflight_limit(flow, None), 96);
    }
    for limit in [32, 64, 96] {
        let mut full = args.to_vec();
        full.extend(["--transit-inflight".to_owned(), limit.to_string()]);
        let (rest, selected) = take_transit_inflight(&full).unwrap();
        assert_eq!(rest, &args);
        assert_eq!(selected, Some(limit));
        assert_eq!(inflight_limit(0, selected), 96);
        assert_eq!(inflight_limit(1, selected), limit);
        assert_eq!(inflight_limit(2, selected), limit);
    }
    for invalid in ["", "0", "33", "97", "-1", "096"] {
        let invalid = ["--transit-inflight", invalid].map(str::to_owned);
        assert!(take_transit_inflight(&invalid).is_err());
    }
}
