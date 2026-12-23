//! `keystone-net` CLI binary: keygen, test-vectors, standalone node, and isolated E2E demo testbed.

mod cli_invite;
#[cfg(target_os = "linux")]
mod cli_ip;
#[cfg(target_os = "linux")]
mod cli_join;
mod cli_state;
#[cfg(target_os = "linux")]
mod cli_update;

use std::{net::SocketAddr, path::PathBuf};

use anyhow::{ensure, Context, Result};
use clap::{Parser, Subcommand};
use keystone_node::{
    start_control_server, IntroductionRule, KeystoneNode, NodeConfig, StaticContact,
};
use keystone_policy::UnderlayState;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::vectors::generate_test_vectors;
use keystone_proto::wire::{ExitPolicySummary, RoleFlags};
use keystone_router::{PathCandidate, RouteRequirement};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

#[derive(Parser)]
#[command(
    name = "keystone-net",
    about = "Keystone Network Protocol (KNP v1) node & testbed CLI"
)]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Participate as a host on the local network or join a supplied pinned contact.
    #[cfg(target_os = "linux")]
    Join {
        /// Use a fresh in-memory identity for this LAN discovery session.
        #[arg(long, conflicts_with_all = ["contact", "link_peer", "vpn_interface"])]
        ephemeral: bool,
        /// Run a peer host exclusively on this multicast-capable VPN.
        #[arg(long, requires = "ephemeral", value_name = "NAME@INDEX")]
        vpn_discovery: Option<keystone_transport::VpnInterface>,
        #[arg(long)]
        state_dir: PathBuf,
        #[arg(long, value_parser = contact)]
        contact: Option<StaticContact>,
        /// Also join one mutually pinned participant across private routed LANs (ID@IPv4:45718).
        #[arg(long, conflicts_with = "contact")]
        link_peer: Option<keystone_node::node::nearby::LinkPeer>,
        /// Require this existing VPN device for every connection to the pinned contact.
        #[arg(
            long,
            value_name = "NAME@INDEX",
            requires = "contact",
            conflicts_with = "link_peer"
        )]
        vpn_interface: Option<keystone_transport::VpnInterface>,
    },
    /// Manage one owner-provisioned portable Linux release channel.
    #[cfg(target_os = "linux")]
    Update {
        #[command(subcommand)]
        command: cli_update::Command,
    },
    /// Generate a fresh Ed25519 identity and print its public NodeId (secret seed stays local).
    Keygen {
        /// Owner-only local profile. Re-open the existing identity on later runs.
        #[arg(long)]
        state_dir: Option<PathBuf>,
    },
    /// Print only the public NodeId of an existing device. Never provision a key.
    #[cfg(target_os = "linux")]
    DeviceId {
        #[arg(long)]
        state_dir: PathBuf,
    },
    /// Sign a five-minute invitation for an operator-supplied (possibly NAT-mapped) TLS address.
    Invite {
        #[arg(long)]
        state_dir: PathBuf,
        #[arg(long)]
        tls_endpoint: SocketAddr,
        #[arg(long)]
        output: PathBuf,
    },
    /// Serve one assigned personal IP link on a preconfigured, nonblocking Linux TUN descriptor (stdin).
    #[cfg(target_os = "linux")]
    Peer {
        #[arg(long)]
        state_dir: PathBuf,
        #[arg(long)]
        peer_id: String,
        /// LOCAL_IP,REMOTE_IP (repeat for dual stack).
        #[arg(long, required = true)]
        pair: Vec<String>,
        #[arg(long, default_value = "127.0.0.1:0")]
        bind_quic: SocketAddr,
        #[arg(long, default_value = "127.0.0.1:0")]
        bind_tls_tcp: SocketAddr,
    },
    /// Carry system TCP/UDP to a pinned internet exit. Provide a nonblocking TUN on stdin.
    #[cfg(target_os = "linux")]
    IpClient(cli_ip::Client),
    /// Offer an internet exit to one assigned participant. Provide a firewalled TUN on stdin.
    #[cfg(target_os = "linux")]
    IpGateway(cli_ip::Gateway),
    /// Accept one local TCP client and carry its bytes through a pinned exit.
    Forward {
        /// Known neighbor in FULL_NODE_ID@QUIC_ADDR,TLS_ADDR form. Use - for an absent transport.
        #[arg(long, value_parser = contact, required_unless_present = "invite")]
        contact: Vec<StaticContact>,
        /// Read a fresh signed peer invitation. Use an independently verified FULL_NODE_ID@FILE pin.
        #[arg(long, value_parser = cli_invite::load)]
        invite: Vec<StaticContact>,
        /// Explicit operator pin for controlled multi-relay discovery. Repeat for each participant.
        #[arg(long, value_parser = discovery_pin, value_name = "FULL_NODE_ID")]
        discovery_pin: Vec<NodeId>,
        /// Allow a signed endpoint from a named introducer within a narrow numeric address and port scope.
        #[arg(
            long,
            value_name = "direct|relay,INTRODUCER_ID,SUBJECT_ID,PREFIX,TLS_PORT"
        )]
        introduction: Vec<IntroductionRule>,
        #[arg(long)]
        exit_id: String,
        #[arg(long)]
        destination: SocketAddr,
        #[arg(long, default_value_t = 0)]
        local_port: u16,
        #[arg(long)]
        state_dir: Option<PathBuf>,
    },
    /// Print deterministic KNP v1 interoperability test vectors as JSON.
    TestVectors,
    /// Run a local isolated E2E testbed: client -> relay-1 -> exit -> test-service, plus relay-2 failover!
    DemoTestbed,
    /// Start a standalone Keystone node with authenticated loopback control API.
    Start {
        #[arg(long, default_value = "node")]
        name: String,
        #[arg(long, default_value = "127.0.0.1:0")]
        bind_quic: SocketAddr,
        #[arg(long, default_value = "127.0.0.1:0")]
        bind_tls_tcp: SocketAddr,
        #[arg(long, default_value_t = 0)]
        control_port: u16,
        #[arg(long, default_value_t = false)]
        relay: bool,
        #[arg(long)]
        state_dir: Option<PathBuf>,
        #[arg(long, value_parser = contact)]
        contact: Vec<StaticContact>,
        /// Read a fresh signed peer invitation. Use an independently verified FULL_NODE_ID@FILE pin.
        #[arg(long, value_parser = cli_invite::load)]
        invite: Vec<StaticContact>,
        /// Explicit operator pin for controlled multi-relay discovery. Repeat for each participant.
        #[arg(long, value_parser = discovery_pin, value_name = "FULL_NODE_ID")]
        discovery_pin: Vec<NodeId>,
        /// Allow a signed endpoint from a named introducer within a narrow numeric address and port scope.
        #[arg(
            long,
            value_name = "direct|relay,INTRODUCER_ID,SUBJECT_ID,PREFIX,TLS_PORT"
        )]
        introduction: Vec<IntroductionRule>,
        /// JSON ExitPolicySummary prepared by the operator.
        #[arg(long)]
        exit_policy: Option<PathBuf>,
        /// Write a five-minute signed invitation to a new file with the actual listener endpoints.
        #[arg(long)]
        write_invite: Option<PathBuf>,
        /// Locally routed subnet or site-specific translation prefix to exclude from all exit access.
        #[arg(long)]
        deny_prefix: Vec<ipnet::IpNet>,
        /// The operator's numeric upstream for explicit tunneled DNS queries.
        #[arg(long)]
        dns_upstream: Option<SocketAddr>,
        #[arg(long, default_value_t = false)]
        exit: bool,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.cmd {
        #[cfg(target_os = "linux")]
        Cmd::Join {
            ephemeral,
            vpn_discovery,
            state_dir,
            contact,
            link_peer,
            vpn_interface,
        } => {
            cli_join::run(
                &state_dir,
                contact,
                link_peer,
                vpn_interface,
                ephemeral,
                vpn_discovery,
            )
            .await?
        }
        #[cfg(target_os = "linux")]
        Cmd::Update { command } => cli_update::run(command)?,
        Cmd::Keygen { state_dir } => {
            let id = local_identity(state_dir.as_ref())?;
            println!(
                "{}",
                serde_json::to_string_pretty(&serde_json::json!({
                    "node_id": id.node_id().to_hex(),
                    "public_key_hex": hex::encode(id.public_key()),
                    "note": "Private seed was generated locally via OS CSPRNG and intentionally omitted from stdout."
                }))?
            );
        }
        #[cfg(target_os = "linux")]
        Cmd::DeviceId { state_dir } => {
            let id = cli_state::existing_identity(&state_dir)?;
            println!(
                "{}",
                serde_json::json!({ "node_id": id.node_id().to_hex() })
            );
        }
        Cmd::Invite {
            state_dir,
            tls_endpoint,
            output,
        } => {
            let identity = local_identity(Some(&state_dir))?;
            cli_invite::issue(&identity, tls_endpoint, &output)?;
            println!("{}", identity.node_id().to_hex());
        }
        Cmd::TestVectors => {
            let v = generate_test_vectors()?;
            println!("{}", serde_json::to_string_pretty(&v)?);
        }
        #[cfg(target_os = "linux")]
        Cmd::Peer {
            state_dir,
            peer_id,
            pair,
            bind_quic,
            bind_tls_tcp,
        } => {
            use keystone_node::ip_link::{drive_linux_tun, IpLink, IpPair};
            use std::{fs::File, os::fd::AsFd};
            let fd = File::from(std::io::stdin().as_fd().try_clone_to_owned()?);
            ensure!(
                rustix::fs::fcntl_getfl(&fd)?.contains(rustix::fs::OFlags::NONBLOCK),
                "stdin must be a nonblocking Linux TUN file descriptor"
            );
            let pairs = pair
                .into_iter()
                .map(|p| {
                    let (local, remote) =
                        p.split_once(',').context("expected LOCAL_IP,REMOTE_IP")?;
                    Ok(IpPair {
                        local: local.parse()?,
                        remote: remote.parse()?,
                    })
                })
                .collect::<Result<Vec<_>>>()?;
            let (link, rx) = IpLink::new(NodeId::from_hex(&peer_id)?, pairs)?;
            let id = cli_state::identity(&state_dir)?;
            let mut cfg = NodeConfig::test_participant("assigned-peer");
            cfg.bind_quic = bind_quic;
            cfg.bind_tls_tcp = bind_tls_tcp;
            cfg.initial_underlay = UnderlayState::unknown();
            cfg.ip_link = Some(link);
            let node = KeystoneNode::start(id, cfg).await?;
            println!(
                "{}",
                serde_json::json!({"node_id": node.node_id().to_hex(), "quic": node.quic_endpoint(), "tls": node.tls_tcp_addr()})
            );
            let result = tokio::select! {
                result = drive_linux_tun(node.clone(), fd, rx) => result,
                signal = tokio::signal::ctrl_c() => Ok(signal?),
            };
            node.shutdown().await;
            result?;
        }
        #[cfg(target_os = "linux")]
        Cmd::IpClient(args) => cli_ip::client(args).await?,
        #[cfg(target_os = "linux")]
        Cmd::IpGateway(args) => cli_ip::gateway(args).await?,
        Cmd::Forward {
            mut contact,
            invite,
            discovery_pin,
            introduction,
            exit_id,
            destination,
            local_port,
            state_dir,
        } => {
            contact.extend(invite);
            run_forward(
                contact,
                discovery_pin,
                introduction,
                NodeId::from_hex(&exit_id)?,
                destination,
                local_port,
                state_dir,
            )
            .await?;
        }
        Cmd::DemoTestbed => {
            run_demo_testbed().await?;
        }
        Cmd::Start {
            name,
            bind_quic,
            bind_tls_tcp,
            control_port,
            relay,
            exit,
            mut contact,
            invite,
            discovery_pin,
            introduction,
            write_invite,
            deny_prefix,
            state_dir,
            exit_policy,
            dns_upstream,
        } => {
            let id = local_identity(state_dir.as_ref())?;
            let mut cfg = NodeConfig::test_participant(name);
            cfg.initial_underlay = UnderlayState::unknown();
            cfg.ledger_path = state_dir.as_ref().map(|dir| dir.join("usage.json"));
            contact.extend(invite);
            ensure!(
                contact.len() <= 8,
                "at most eight pinned bootstrap contacts"
            );
            cfg.static_contacts = contact;
            cfg.discovery_pins = discovery_pin;
            cfg.introductions = introduction;
            cfg.exit_dns_upstream = dns_upstream;
            cfg.exit_denied_prefixes = deny_prefix;
            ensure!(
                !relay && !exit || state_dir.is_some(),
                "assistance requires --state-dir for persistent usage limits"
            );
            if let Some(path) = exit_policy {
                cfg.policy.exit_policy = Some(serde_json::from_slice(&std::fs::read(path)?)?);
            }
            cfg.bind_quic = bind_quic;
            cfg.bind_tls_tcp = bind_tls_tcp;
            cfg.policy.roles = RoleFlags {
                participant: true,
                relay,
                exit,
            };
            ensure!(
                !exit || cfg.policy.exit_policy.is_some(),
                "--exit requires an explicit --exit-policy"
            );
            let node = KeystoneNode::start(id, cfg).await?;
            if let Some(path) = write_invite {
                cli_invite::save(&path, &node.build_signed_announcement().await?)?;
            }
            let ctrl = start_control_server(node.clone(), control_port).await?;
            println!(
                "{}",
                serde_json::to_string_pretty(&serde_json::json!({
                    "node_id": node.node_id().to_hex(),
                    "quic_addr": node.quic_endpoint(),
                    "tls_tcp_addr": node.tls_tcp_addr().to_string(),
                    "control_url": format!("http://{}/", ctrl.addr),
                    "bearer_token": ctrl.bearer_token,
                }))?
            );
            tokio::signal::ctrl_c().await?;
            ctrl.shutdown();
            node.shutdown().await;
        }
    }
    Ok(())
}

fn local_identity(dir: Option<&PathBuf>) -> Result<NodeIdentity> {
    match dir {
        Some(dir) => cli_state::identity(dir),
        None => Ok(NodeIdentity::generate()?),
    }
}

fn discovery_pin(value: &str) -> Result<NodeId> {
    Ok(NodeId::from_hex(value)?)
}

#[cfg(target_os = "linux")]
async fn start_client(
    identity: NodeIdentity,
    cfg: NodeConfig,
    vpn: Option<keystone_transport::VpnInterface>,
) -> Result<KeystoneNode> {
    match vpn {
        Some(interface) => {
            // A late kernel-generated reply to an old session has no bound
            // socket. Check routing separately from pinning the new sockets.
            let addresses: std::collections::BTreeSet<_> = cfg
                .static_contacts
                .iter()
                .flat_map(|peer| [peer.quic_addr, peer.tls_tcp_addr])
                .flatten()
                .map(|addr| addr.ip())
                .collect();
            for addr in addresses {
                let route = tokio::time::timeout(
                    std::time::Duration::from_secs(2),
                    tokio::process::Command::new("ip")
                        .args(["-j", "route", "get", &addr.to_string()])
                        .stdin(std::process::Stdio::null())
                        .kill_on_drop(true)
                        .output(),
                )
                .await??;
                ensure!(route.status.success(), "VPN route lookup failed");
                let rows: Vec<serde_json::Value> = serde_json::from_slice(&route.stdout)?;
                ensure!(
                    rows.len() == 1 && rows[0]["dev"] == interface.name(),
                    "the system route to this contact is outside the selected VPN"
                );
            }
            KeystoneNode::start_on_vpn(identity, cfg, interface).await
        }
        None => KeystoneNode::start(identity, cfg).await,
    }
}

fn contact(value: &str) -> Result<StaticContact> {
    let (id, addresses) = value.split_once('@').context("expected ID@QUIC,TLS")?;
    let (quic, tls) = addresses
        .split_once(',')
        .context("expected both address slots")?;
    let parse = |s: &str| -> Result<Option<SocketAddr>> {
        if s == "-" {
            return Ok(None);
        }
        let addr: SocketAddr = s.parse()?;
        ensure!(
            addr.port() != 0 && !addr.ip().is_unspecified() && !addr.ip().is_multicast(),
            "invalid dial address"
        );
        Ok(Some(addr))
    };
    let (quic_addr, tls_tcp_addr) = (parse(quic)?, parse(tls)?);
    ensure!(
        quic_addr.is_some() || tls_tcp_addr.is_some(),
        "missing contact address"
    );
    Ok(StaticContact {
        node_id: Some(NodeId::from_hex(id)?),
        quic_addr,
        tls_tcp_addr,
        label: String::new(),
    })
}

async fn run_forward(
    contacts: Vec<StaticContact>,
    discovery_pins: Vec<NodeId>,
    introductions: Vec<IntroductionRule>,
    exit: NodeId,
    destination: SocketAddr,
    local_port: u16,
    dir: Option<PathBuf>,
) -> Result<()> {
    ensure!(
        contacts.len() <= 8,
        "at most eight pinned bootstrap contacts"
    );
    let mut cfg = NodeConfig::test_participant("tcp-forward");
    cfg.initial_underlay = UnderlayState::unknown();
    cfg.discovery_pins = discovery_pins;
    cfg.introductions = introductions;
    let node = KeystoneNode::start(local_identity(dir.as_ref())?, cfg).await?;
    let transfer = async {
        let mut connected = false;
        for c in contacts {
            connected |= node
                .connect_neighbor(
                    c.node_id,
                    c.quic_addr,
                    c.tls_tcp_addr,
                    keystone_policy::SocketClass::Own,
                )
                .await
                .is_ok();
        }
        ensure!(connected, "no authenticated bootstrap contact");
        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            require_ipv6: destination.is_ipv6(),
            target_port: Some(destination.port()),
            allow_udp_transport: true,
            ..Default::default()
        };
        node.prepare_exit(exit, &req).await?;
        let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, local_port)).await?;
        println!("{}", listener.local_addr()?);
        let (mut local, _) = listener.accept().await?;
        drop(listener);
        let mut remote = node
            .open_exit_tcp(exit, &destination.ip().to_string(), destination.port())
            .await?;
        let mut buf = [0; 4096];
        loop {
            tokio::select! {
                input = local.read(&mut buf) => {
                    let len = input?;
                    if len == 0 { break; }
                    remote.write(&buf[..len]).await?;
                }
                output = remote.read() => match output? {
                    Some(bytes) => local.write_all(&bytes).await?,
                    None => break,
                }
            }
        }
        remote.close().await
    };
    let result = tokio::select! {
        result = transfer => result,
        result = tokio::signal::ctrl_c() => Ok(result?),
    };
    node.shutdown().await;
    result
}

async fn run_demo_testbed() -> Result<()> {
    // 1. Start an isolated controlled HTTP/echo test service on loopback
    let svc = TcpListener::bind("127.0.0.1:0").await?;
    let svc_addr = svc.local_addr()?;
    tokio::spawn(async move {
        loop {
            let Ok((mut s, _)) = svc.accept().await else {
                break;
            };
            tokio::spawn(async move {
                let mut buf = [0u8; 1024];
                if let Ok(n) = s.read(&mut buf).await {
                    let req = String::from_utf8_lossy(&buf[..n]);
                    let resp = format!("KEYSTONE-TEST-SERVICE-OK: {req}");
                    let _ = s.write_all(resp.as_bytes()).await;
                }
            });
        }
    });

    // 2. Start Exit node (only allows controlled test service in isolated testbed!)
    let mut exit_cfg = NodeConfig::test_participant("exit-1");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = vec![svc_addr];
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE1; 32])?, exit_cfg).await?;

    // 3. Start Relay-1 and Relay-2 (Relay ONLY — exit explicitly disabled!)
    let mut r1_cfg = NodeConfig::test_participant("relay-1");
    r1_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay1 = KeystoneNode::start(NodeIdentity::from_seed([0xA1; 32])?, r1_cfg).await?;

    let mut r2_cfg = NodeConfig::test_participant("relay-2");
    r2_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay2 = KeystoneNode::start(NodeIdentity::from_seed([0xA2; 32])?, r2_cfg).await?;
    // Give relay-2 slightly higher latency so relay-1 is deterministically selected first.
    relay2
        .faults()
        .added_latency_ms
        .store(15, std::sync::atomic::Ordering::Relaxed);

    // 4. Start Client (Participant ONLY — relay & exit disabled)
    let client_cfg = NodeConfig::test_participant("client-1");
    let client = KeystoneNode::start(NodeIdentity::from_seed([0xC1; 32])?, client_cfg).await?;

    // Wire isolated topology: Client <-> Relay-1 <-> Exit AND Client <-> Relay-2 <-> Exit
    // Client has NO direct connection to Exit or Test Service!
    relay1
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            keystone_policy::SocketClass::Own,
        )
        .await?;
    relay2
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            keystone_policy::SocketClass::Own,
        )
        .await?;
    let (_, transport1) = client
        .connect_neighbor(
            Some(relay1.node_id()),
            relay1.quic_endpoint(),
            Some(relay1.tls_tcp_addr()),
            keystone_policy::SocketClass::Own,
        )
        .await?;
    let (_, transport2) = client
        .connect_neighbor(
            Some(relay2.node_id()),
            relay2.quic_endpoint(),
            Some(relay2.tls_tcp_addr()),
            keystone_policy::SocketClass::Own,
        )
        .await?;

    // Ingest verified announcements
    client
        .ingest_announcement(relay1.build_signed_announcement().await?)
        .await?;
    client
        .ingest_announcement(relay2.build_signed_announcement().await?)
        .await?;
    client
        .ingest_announcement(exit_node.build_signed_announcement().await?)
        .await?;

    let path1 = PathCandidate::relayed(vec![relay1.node_id()], exit_node.node_id(), transport1);
    let path2 = PathCandidate::relayed(vec![relay2.node_id()], exit_node.node_id(), transport2);
    client.add_path_candidate(path1.clone()).await;
    client.add_path_candidate(path2.clone()).await;

    // E2E handshake through Relay-1 to Exit
    client
        .establish_e2e_session(exit_node.node_id(), &path1)
        .await?;
    let rtt1 = client.probe_path(exit_node.node_id(), &path1).await?;
    let rtt2 = client.probe_path(exit_node.node_id(), &path2).await?;
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    let decision1 = client
        .select_and_activate_exit(exit_node.node_id(), &req)
        .await?;

    // Send real TCP payload via Relay-1 -> Exit -> Test Service
    let mut stream1 = client
        .open_exit_tcp(
            exit_node.node_id(),
            &svc_addr.ip().to_string(),
            svc_addr.port(),
        )
        .await?;
    stream1.write(b"hello-via-relay-1").await?;
    let reply1 = String::from_utf8_lossy(&stream1.read().await?.unwrap_or_default()).to_string();
    stream1.close().await?;

    // Kill Relay-1 and verify failover to Relay-2!
    relay1.shutdown().await;
    let _ = client.probe_path(exit_node.node_id(), &path1).await;
    let _ = client.probe_path(exit_node.node_id(), &path1).await;
    let decision2 = client
        .select_and_activate_exit(exit_node.node_id(), &req)
        .await?;

    let mut stream2 = client
        .open_exit_tcp(
            exit_node.node_id(),
            &svc_addr.ip().to_string(),
            svc_addr.port(),
        )
        .await?;
    stream2.write(b"hello-after-failover-to-relay-2").await?;
    let reply2 = String::from_utf8_lossy(&stream2.read().await?.unwrap_or_default()).to_string();
    stream2.close().await?;

    // Test metered switch on Relay-2: verify transit shuts off immediately!
    relay2
        .set_underlay_state(UnderlayState::cellular_metered())
        .await;
    let snap_r2 = relay2.snapshot().await;

    println!(
        "{}",
        serde_json::to_string_pretty(&serde_json::json!({
            "initial_transport": decision1.primary.transport,
            "failover_transport": decision2.primary.transport,
            "initial_probe_ms": { "relay1": rtt1, "relay2": rtt2 },
            "initial_primary_hops": decision1.primary.hops.iter().map(|n| n.short_hex()).collect::<Vec<_>>(),
            "reply_via_relay1": reply1,
            "failover_primary_hops": decision2.primary.hops.iter().map(|n| n.short_hex()).collect::<Vec<_>>(),
            "failover_reason": decision2.switch_reason,
            "reply_after_failover": reply2,
            "relay2_after_cellular_switch": {
                "active_profile": snap_r2.active_profile,
                "assist_allowed": snap_r2.assist_allowed,
                "assist_pause_reason": snap_r2.assist_pause_reason,
                "metered_transit_bytes": snap_r2.accounting.metered_transit_bytes,
            }
        }))?
    );

    client.shutdown().await;
    relay2.shutdown().await;
    exit_node.shutdown().await;
    Ok(())
}

#[cfg(all(test, target_os = "linux"))]
mod vpn_cli_tests {
    use super::*;

    #[test]
    fn vpn_requires_a_pinned_join_or_application_scope() {
        let pin = "ab".repeat(32);
        let peer = format!("{pin}@10.2.0.2:45718");
        let contact = format!("{pin}@10.2.0.2:4001,10.2.0.2:4002");
        let join = ["node", "join", "--state-dir", "unused"];
        let ip = [
            "node",
            "ip-client",
            "--state-dir",
            "unused",
            "--exit-id",
            &pin,
            "--assigned",
            "10.1.0.2",
            "--contact",
            &contact,
        ];
        let vpn = ["--vpn-interface", "tun0@42"];
        let valid = |cmd: &[&str], extra: &[&str]| {
            Cli::try_parse_from(cmd.iter().chain(vpn.iter()).chain(extra)).is_ok()
        };
        assert!(valid(&join, &["--contact", &contact]));
        assert!(!valid(&join, &[]));
        assert!(!valid(&join, &["--link-peer", &peer]));
        assert!(!valid(
            &join,
            &["--contact", &contact, "--link-peer", &peer]
        ));
        assert!(valid(&ip, &["--scope-application", "browser"]));
        assert!(!valid(&ip, &[]));
        assert!(!valid(&ip, &["--linux-system-scope"]));
        assert!(!valid(
            &ip,
            &["--scope-application", "browser", "--linux-system-scope"]
        ));
        assert!(Cli::try_parse_from(join).is_ok());
        assert!(Cli::try_parse_from(ip).is_ok());
    }
}
