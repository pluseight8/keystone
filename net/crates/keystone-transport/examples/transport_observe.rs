//! Link echo workload for the isolated transport_lab.py fixture.
mod observe;
use keystone_policy::SocketClass;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::{TrafficClass, WireFrame};
use keystone_transport::{
    FaultProfile, NeighborLink, QuicLink, QuicListener, TlsTcpLink, TlsTcpListener,
};
use std::cell::Cell;
use std::error::Error;
use std::io::{self, Write};
use std::net::SocketAddr;
use std::time::Duration;
use tokio::time::{sleep, sleep_until, timeout_at, Instant};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn ready(addr: SocketAddr, identity: &NodeIdentity) -> Result<()> {
    println!("READY {addr} {}", identity.node_id().to_hex());
    io::stdout().flush()?;
    Ok(())
}

async fn server(
    addr: SocketAddr,
    mode: &str,
    pause_us: u64,
    observer: Option<observe::Observer>,
) -> Result<()> {
    let identity = NodeIdentity::generate()?;
    if mode == "tls" {
        let listener = TlsTcpListener::bind(&identity, addr, FaultProfile::none()).await?;
        ready(listener.local_addr(), &identity)?;
        echo(
            NeighborLink::TlsTcp(listener.accept(SocketClass::Own).await?),
            mode,
            pause_us,
            observer,
        )
        .await
    } else {
        let listener = QuicListener::bind(&identity, addr, FaultProfile::none())?;
        ready(listener.local_addr(), &identity)?;
        echo(
            NeighborLink::Quic(listener.accept(SocketClass::Own).await?),
            mode,
            pause_us,
            observer,
        )
        .await
    }
}

async fn sample_scheduler(link: &NeighborLink) {
    let mut timer = tokio::time::interval(Duration::from_millis(20));
    timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        let lag = timer.tick().await.elapsed().as_micros() as u64;
        tracing::trace!(target: "knp_queue", lag_us = lag);
        if let NeighborLink::Quic(q) = link {
            tracing::trace!(target: "knp_queue", cwnd = q.connection_stats().path.cwnd);
        }
    }
}

async fn echo(
    link: NeighborLink,
    mode: &str,
    pause_us: u64,
    observer: Option<observe::Observer>,
) -> Result<()> {
    let run = async {
        while let Ok((frame, bytes)) = link.recv_frame().await {
            tracing::trace!(target: "knp_queue", delivered = bytes);
            let now = Instant::now();
            if pause_us > 0 {
                sleep(Duration::from_micros(pause_us)).await;
            }
            link.send_frame(&frame, mode == "datagram").await?;
            tracing::trace!(target: "knp_queue", echo_us = now.elapsed().as_micros() as u64);
        }
        Ok(())
    };
    if let Some(observer) = observer {
        counters(&link, "start");
        let result = tokio::select! {
            res = run => res,
            _ = sample_scheduler(&link) => unreachable!(),
            _ = tokio::signal::ctrl_c() => Ok(()),
        };
        counters(&link, "end");
        observer.report();
        result
    } else {
        run.await
    }
}

fn payload_len(seq: usize, bulk: usize) -> usize {
    if seq.is_multiple_of(20) {
        64
    } else {
        bulk
    }
}

fn frame(seq: usize, size: usize, timestamp: u64, src: NodeId, dst: NodeId) -> WireFrame {
    let mut packet_id = [0; 12];
    packet_id[..8].copy_from_slice(&(seq as u64).to_be_bytes());
    let mut ciphertext = vec![seq as u8; size];
    ciphertext[..8].copy_from_slice(&timestamp.to_be_bytes());
    WireFrame::RelayPacket {
        packet_id,
        src,
        dst,
        hop_limit: 1,
        next_hops: Vec::new(),
        session_id: [0; 16],
        traffic_class: TrafficClass::Bulk,
        ciphertext,
    }
}

fn distribution(name: &str, mut values: Vec<u64>) {
    values.sort_unstable();
    if values.is_empty() {
        println!("DISTR {name} 0 0 0 0 0");
    } else {
        let q = |percent: usize| values[(values.len() * percent).div_ceil(100) - 1];
        println!(
            "DISTR {name} {} {} {} {} {}",
            values.len(),
            q(50usize),
            q(95),
            q(99),
            values[values.len() - 1]
        );
    }
}

fn counters(link: &NeighborLink, phase: &str) {
    if let NeighborLink::Quic(link) = link {
        let s = link.connection_stats();
        println!(
            "QUINN {phase} {} {} {} {} {} {} {} {} {} {} {} {}",
            s.path.sent_packets,
            s.path.lost_packets,
            s.path.lost_bytes,
            s.path.congestion_events,
            s.frame_tx.datagram,
            s.frame_rx.datagram,
            s.frame_tx.stream,
            s.frame_rx.stream,
            s.udp_tx.bytes,
            s.udp_rx.bytes,
            s.path.cwnd,
            s.path.rtt.as_micros()
        );
    }
}

struct Plan {
    seconds: usize,
    rate: usize,
    bulk: usize,
    max_build_lag_ms: u64,
}

impl Plan {
    fn due(&self, start: Instant, seq: usize) -> Instant {
        start + Duration::from_nanos(seq as u64 * 1_000_000_000 / self.rate as u64)
    }

    fn expired(&self, lag: Duration) -> bool {
        self.max_build_lag_ms != 0 && lag > Duration::from_millis(self.max_build_lag_ms)
    }
}

// Keep the original offered sequence for the fixed payload mix. A hole in it
// is legal only for offers that never entered the transport. Every admitted
// reliable frame must still echo in order, and any duplicate is an error.
fn verify_submission(
    slots: &[Cell<u32>],
    seq: usize,
    ordered: bool,
    received: usize,
) -> Result<()> {
    let slot = slots.get(seq).ok_or("unknown offer")?;
    let ordinal = slot.take();
    if ordinal == 0 || (ordered && ordinal as usize != received + 1) {
        return Err("unsubmitted, duplicate or out-of-order echo".into());
    }
    Ok(())
}

async fn probe(
    link: NeighborLink,
    own: NodeId,
    peer: NodeId,
    mode: &str,
    plan: Plan,
    observer: Option<observe::Observer>,
) -> Result<()> {
    let count = plan.seconds * plan.rate;
    // At most 600 s * 4,000/s. Zero denotes unsubmitted or already verified.
    let submitted = vec![Cell::new(0u32); count];
    let start = Instant::now();
    let stop = start + Duration::from_secs(plan.seconds as u64);
    let (done, mut completed) = tokio::sync::oneshot::channel();
    counters(&link, "start");
    let send = async {
        let mut queued = Vec::with_capacity(count);
        let mut lateness = Vec::with_capacity(count);
        let mut expired = 0;
        for (seq, slot) in submitted.iter().enumerate() {
            let due = plan.due(start, seq);
            sleep_until(due).await;
            let now = Instant::now();
            if now >= stop {
                break;
            }
            if plan.expired(now - due) {
                expired += 1;
                continue;
            }
            let payload = frame(
                seq,
                payload_len(seq, plan.bulk),
                (now - start).as_nanos() as u64,
                own,
                peer,
            );
            let before = Instant::now();
            match timeout_at(stop, link.send_frame(&payload, mode == "datagram")).await {
                Ok(result) => {
                    result?;
                }
                Err(_) => break,
            }
            queued.push(before.elapsed().as_micros() as u64);
            slot.set(queued.len() as u32);
            lateness.push((now - due).as_micros() as u64);
        }
        let sent = queued.len();
        let _ = done.send(sent);
        Ok::<_, Box<dyn Error>>((sent, queued, lateness, expired))
    };
    let receive = async {
        let mut remaining = None;
        let deadline = stop + Duration::from_secs(3);
        let mut latencies = Vec::with_capacity(count);
        let mut controls = Vec::new();
        let mut scheduled_controls = Vec::new();
        let mut jitter = Vec::new();
        let mut previous = None::<u64>;
        let mut high_seq = 0;
        let mut reordered = 0;
        let mut bytes_in_window = 0;
        let mut last_arrival = start;
        let mut max_gap_us = 0;
        loop {
            if remaining == Some(latencies.len()) {
                break;
            }
            tokio::select! {
                _ = sleep_until(deadline) => break,
                sent = &mut completed, if remaining.is_none() => { remaining = Some(sent?); }
                result = link.recv_frame() => {
                    let (received, bytes) = result?;
                    tracing::trace!(target: "knp_queue", delivered = bytes);
                    let now = Instant::now();
                    let WireFrame::RelayPacket { packet_id, ciphertext, src, dst, .. } = received else {
                        return Err("unexpected echo frame".into());
                    };
                    let seq = usize::try_from(u64::from_be_bytes(packet_id[..8].try_into()?))?;
                    verify_submission(&submitted, seq, mode != "datagram", latencies.len())?;
                    if src != own || dst != peer ||
                       ciphertext.len() != payload_len(seq, plan.bulk) ||
                       ciphertext[8..].iter().any(|b| *b != seq as u8) {
                        return Err("invalid echo".into());
                    }
                    if seq < high_seq { reordered += 1; }
                    high_seq = high_seq.max(seq);
                    let stamp = u64::from_be_bytes(ciphertext[..8].try_into()?);
                    let rtt = ((now - start).as_nanos() as u64).checked_sub(stamp).ok_or("invalid timestamp")? / 1000;
                    latencies.push(rtt);
                    if seq.is_multiple_of(20) {
                        controls.push(rtt);
                        scheduled_controls.push((now - plan.due(start, seq)).as_micros() as u64);
                    }
                    if let Some(prior) = previous { jitter.push(prior.abs_diff(rtt)); }
                    previous = Some(rtt);
                    max_gap_us = max_gap_us.max((now - last_arrival).as_micros() as u64);
                    last_arrival = now;
                    if now <= stop { bytes_in_window += ciphertext.len(); }
                }
            }
        }
        Ok::<_, Box<dyn Error>>((
            latencies,
            controls,
            scheduled_controls,
            jitter,
            bytes_in_window,
            reordered,
            max_gap_us,
        ))
    };
    let run = async { tokio::try_join!(send, receive) };
    let (
        (sent, enqueue, late, expired),
        (rtt, controls, scheduled_controls, jitter, bytes, reordered, gap),
    ) = if let Some(observer) = observer {
        let result = tokio::select! {
            result = run => result?,
            _ = sample_scheduler(&link) => unreachable!(),
        };
        observer.report();
        result
    } else {
        run.await?
    };
    counters(&link, "end");
    println!(
        "TOTAL {count} {sent} {} {bytes} {reordered} {gap}",
        rtt.len()
    );
    println!("PRODUCER {} {expired}", plan.max_build_lag_ms);
    distribution("rtt_us", rtt);
    distribution("small_rtt_us", controls);
    distribution("small_from_due_us", scheduled_controls);
    distribution("abs_rtt_change_us", jitter);
    distribution("send_call_us", enqueue);
    distribution("schedule_lag_us", late);
    link.close("fixture complete");
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let a: Vec<_> = std::env::args().skip(1).collect();
    if a.len() < 4 || !matches!(a[1].as_str(), "tls" | "stream" | "datagram") {
        return Err(
            "expected serve MODE ADDR PAUSE_US or probe MODE ADDR PIN SECONDS RATE BULK [MAX_BUILD_LAG_MS]".into(),
        );
    }
    // A peer may send STREAM frames alongside its final handshake flight.
    let observer = observe::Observer::install();
    let mode = a[1].as_str();
    let addr: SocketAddr = a[2].parse()?;
    match (a[0].as_str(), a.len()) {
        ("serve", 4) => server(addr, mode, a[3].parse()?, observer).await,
        ("probe", 7 | 8) => {
            let peer = NodeId::from_hex(&a[3])?;
            let identity = NodeIdentity::generate()?;
            let plan = Plan {
                seconds: a[4].parse()?,
                rate: a[5].parse()?,
                bulk: a[6].parse()?,
                max_build_lag_ms: a.get(7).map(|v| v.parse()).transpose()?.unwrap_or(0),
            };
            if !(1..=600).contains(&plan.seconds)
                || !(1..=4000).contains(&plan.rate)
                || !(64..=16384).contains(&plan.bulk)
                || plan.max_build_lag_ms > 60_000
            {
                return Err("workload outside fixture bounds".into());
            }
            let link = if mode == "tls" {
                NeighborLink::TlsTcp(
                    TlsTcpLink::connect(
                        &identity,
                        Some(peer),
                        addr,
                        SocketClass::Own,
                        FaultProfile::none(),
                    )
                    .await?,
                )
            } else {
                NeighborLink::Quic(
                    QuicLink::connect(
                        &identity,
                        Some(peer),
                        addr,
                        SocketClass::Own,
                        FaultProfile::none(),
                    )
                    .await?,
                )
            };
            probe(link, identity.node_id(), peer, mode, plan, observer).await
        }
        _ => Err("invalid fixture arguments".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expiration_is_opt_in_and_checked_before_construction() {
        let mut plan = Plan {
            seconds: 1,
            rate: 100,
            bulk: 900,
            max_build_lag_ms: 0,
        };
        let start = Instant::now();
        let lag = plan.due(start, 3) - start;
        assert!(!plan.expired(lag));
        plan.max_build_lag_ms = 30;
        assert!(!plan.expired(lag));
        assert!(plan.expired(lag + Duration::from_nanos(1)));
    }

    #[test]
    fn skipped_offers_never_mask_missing_or_duplicate_echoes() {
        let slots = [Cell::new(1), Cell::new(0), Cell::new(2)];
        assert!(verify_submission(&slots, 1, false, 0).is_err());
        assert!(verify_submission(&slots, 3, true, 0).is_err());
        assert!(verify_submission(&slots, 2, true, 0).is_err());
        slots[2].set(2);
        verify_submission(&slots, 0, true, 0).unwrap();
        verify_submission(&slots, 2, true, 1).unwrap();
        assert!(verify_submission(&slots, 2, false, 2).is_err());
    }
}
