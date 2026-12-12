//! Loopback-only KNP trial. See docs/network-protocol/relay-consent-stage-eight.md.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::{AssistPauseReason, LinkType, ResourceProfile, SocketClass, UnderlayState};
use keystone_proto::{
    identity::NodeIdentity,
    wire::{RoleFlags, TransportKind},
};
use keystone_router::PathCandidate;
use serde_json::{json, Value};
use std::time::Duration;

// The simulated adapter supplies a different opaque ID per Wi-Fi association.
// The physical interface name alone would not distinguish these two networks.
const A: &str = "radio0/a/1";
const B: &str = "radio0/b/2";
const REJOINED_B: &str = "radio0/b/3";

fn wifi(id: &str) -> UnderlayState {
    UnderlayState {
        link_type: LinkType::Wifi,
        metered: false,
        interface_id: id.into(),
        ..UnderlayState::default()
    }
}

async fn dial(from: &KeystoneNode, to: &KeystoneNode, class: SocketClass) -> Result<()> {
    from.connect_neighbor(Some(to.node_id()), None, Some(to.tls_tcp_addr()), class)
        .await?;
    // The remote can finish registration just after sending its hello.
    while !to.has_neighbor(from.node_id()).await {
        tokio::task::yield_now().await;
    }
    Ok(())
}

async fn echo(a: &KeystoneNode, b: &KeystoneNode, marker: u8) -> Result<usize> {
    let mut verified = 0;
    for (from, to) in [(a, b), (b, a)] {
        let payload = [marker; 64];
        from.send_peer_data(to.node_id(), 7, &payload).await?;
        let (source, channel, body) = to.recv_peer_data().await.context("peer inbox closed")?;
        ensure!(source == from.node_id() && channel == 7 && body == payload);
        verified += body.len();
    }
    Ok(verified)
}

struct Trial {
    relay: KeystoneNode,
    personal: KeystoneNode,
    sender: KeystoneNode,
    receiver: KeystoneNode,
}

impl Trial {
    async fn consent(&self, id: Option<&str>) {
        self.relay
            .update_policy(|policy| {
                policy.transit_allowed_interfaces = id.into_iter().map(String::from).collect();
            })
            .await;
    }

    async fn phase(&self, name: &str, id: &str, allowed: bool, marker: u8) -> Result<Value> {
        let Self {
            relay,
            personal,
            sender,
            receiver,
        } = self;
        let before = relay.snapshot().await;
        ensure!(before.underlay == wifi(id) && before.active_profile == ResourceProfile::Normal);
        ensure!(before.roles == RoleFlags::RELAY_NODE && !before.exit_allowed);
        ensure!(before.assist_allowed == allowed);
        ensure!(
            before.assist_pause_reason
                == (!allowed).then_some(AssistPauseReason::InterfaceNotPermitted)
        );
        ensure!(before.scheduler.current_transit_bytes == 0);
        ensure!(relay.has_neighbor(personal.node_id()).await);

        let path = PathCandidate::relayed(
            vec![relay.node_id()],
            receiver.node_id(),
            TransportKind::TlsTcp,
        );
        let (own, foreign) = if allowed {
            ensure!(sender.prepare_peer(receiver.node_id()).await? == path);
            let (own, foreign) = tokio::try_join!(
                echo(relay, personal, marker),
                echo(sender, receiver, marker)
            )?;
            (own, Some(foreign))
        } else {
            // Both links carried foreign frames. Revocation must retire them while
            // the existing personal session remains usable.
            ensure!(before.neighbors.len() == 1);
            ensure!(dial(relay, receiver, SocketClass::Transit).await.is_err());
            // As in e2e_verification, try forwarding over two live participant
            // links. A failed probe alone could also mean a disconnected peer.
            dial(relay, sender, SocketClass::Own).await?;
            dial(relay, receiver, SocketClass::Own).await?;
            let (own, probe) = tokio::join!(
                echo(relay, personal, marker),
                sender.probe_path(receiver.node_id(), &path)
            );
            ensure!(probe.is_err());
            (own?, None)
        };
        let after = relay.snapshot().await;
        let forwarded = after.relay_packets_forwarded - before.relay_packets_forwarded;
        let denied = after.relay_packets_blocked_policy - before.relay_packets_blocked_policy;
        let usage = &after.accounting;
        ensure!(after.neighbors.len() == 3 && after.scheduler.current_transit_bytes == 0);
        ensure!(!after.exit_allowed && after.exit_flows_opened == 0);
        ensure!(usage.day_index == before.accounting.day_index && usage.metered_transit_bytes == 0);
        ensure!(usage.daily_own_app.total() > before.accounting.daily_own_app.total());
        if allowed {
            ensure!(forwarded >= 2 && denied == 0);
            ensure!(usage.daily_transit.tx_bytes > before.accounting.daily_transit.tx_bytes);
        } else {
            ensure!(forwarded == 0 && denied > 0);
            ensure!(usage.daily_transit == before.accounting.daily_transit);
        }
        Ok(json!({
            "phase": name, "profile": after.active_profile, "pause": after.assist_pause_reason,
            "own_echo_bytes": own, "foreign_echo_bytes": foreign,
            "forwarded_frames": forwarded, "policy_denials": denied,
            "transit_tx_debited": usage.daily_transit.tx_bytes - before.accounting.daily_transit.tx_bytes,
            "exit_allowed": after.exit_allowed
        }))
    }

    async fn run(&self) -> Result<Vec<Value>> {
        dial(&self.relay, &self.personal, SocketClass::Own).await?;
        self.relay.prepare_peer(self.personal.node_id()).await?;
        ensure!(!self.relay.snapshot().await.assist_allowed);
        self.consent(Some(A)).await;
        dial(&self.relay, &self.sender, SocketClass::Own).await?;
        dial(&self.relay, &self.receiver, SocketClass::Own).await?;
        let mut rows = vec![self.phase("approve_a", A, true, 1).await?];
        self.relay.set_underlay_state(wifi(B)).await;
        rows.push(self.phase("switch_to_b", B, false, 2).await?);
        self.consent(Some(B)).await;
        rows.push(self.phase("approve_b", B, true, 3).await?);
        self.consent(None).await;
        rows.push(self.phase("revoke_b", B, false, 4).await?);
        self.consent(Some(B)).await;
        rows.push(self.phase("reapprove_b", B, true, 5).await?);
        self.relay
            .set_underlay_state(UnderlayState::unknown())
            .await;
        let offline = self.relay.snapshot().await;
        ensure!(offline.active_profile == ResourceProfile::Economy && !offline.assist_allowed);
        ensure!(offline.neighbors.len() == 1 && !offline.exit_allowed);
        self.relay.set_underlay_state(wifi(REJOINED_B)).await;
        rows.push(self.phase("rejoin_b", REJOINED_B, false, 6).await?);
        self.consent(Some(REJOINED_B)).await;
        rows.push(
            self.phase("approve_rejoined_b", REJOINED_B, true, 7)
                .await?,
        );
        Ok(rows)
    }
}

#[tokio::main(flavor = "multi_thread", worker_threads = 2)]
async fn main() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let ids = (0..4)
        .map(|_| NodeIdentity::generate())
        .collect::<Result<Vec<_>, _>>()?;
    let pins: Vec<_> = ids.iter().map(NodeIdentity::node_id).collect();
    let mut nodes = Vec::new();
    for (i, identity) in ids.into_iter().enumerate() {
        let mut cfg = NodeConfig::test_participant("consent fixture");
        cfg.discovery_pins = pins.iter().copied().filter(|pin| *pin != pins[i]).collect();
        // Only the two paired members (0,1) and (2,3) can exchange PeerData.
        cfg.policy.allowed_own_device_peers = vec![pins[i ^ 1].to_hex()];
        if i == 0 {
            cfg.policy.roles = RoleFlags::RELAY_NODE;
            cfg.policy.transit_allowed_interfaces.clear();
            cfg.initial_underlay = wifi(A);
            cfg.ledger_path = Some(dir.path().join("usage.json"));
        }
        nodes.push(KeystoneNode::start(identity, cfg).await?);
    }
    let [relay, personal, sender, receiver] = nodes.try_into().ok().unwrap();
    let trial = Trial {
        relay,
        personal,
        sender,
        receiver,
    };
    let result = tokio::time::timeout(Duration::from_secs(20), trial.run()).await;
    for node in [trial.relay, trial.personal, trial.sender, trial.receiver] {
        node.shutdown().await;
    }
    println!("{}", serde_json::to_string_pretty(&result??)?);
    Ok(())
}
