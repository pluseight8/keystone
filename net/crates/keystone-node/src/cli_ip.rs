use std::fs::File;
use std::net::{IpAddr, SocketAddr};
use std::os::fd::AsFd;
use std::path::PathBuf;
use std::time::Duration;

use anyhow::{ensure, Context, Result};
use clap::Args;
use keystone_node::ip_link::{drive_linux_tun, IpLink};
use keystone_node::{
    start_control_server, IntroductionRule, KeystoneNode, NodeConfig, StaticContact,
};
use keystone_policy::{LinkType, UnderlayState};
use keystone_proto::identity::NodeId;
use keystone_proto::wire::{ExitPolicySummary, RoleFlags};

#[derive(Args)]
pub struct Client {
    #[arg(long)]
    state_dir: PathBuf,
    #[arg(long)]
    exit_id: String,
    /// IPv4 and IPv6 addresses assigned by this exit. Repeat for dual stack.
    #[arg(long, required = true)]
    assigned: Vec<IpAddr>,
    /// Trusted first hop in FULL_NODE_ID@QUIC_ADDR,TLS_ADDR form.
    #[arg(long, value_parser = super::contact, required_unless_present = "invite")]
    contact: Vec<StaticContact>,
    /// Signed introduction with independently verified FULL_NODE_ID@FILE.
    #[arg(long, value_parser = super::cli_invite::load)]
    invite: Vec<StaticContact>,
    /// Explicit operator pin for controlled multi-relay discovery. Repeat for each participant.
    #[arg(long, value_parser = super::discovery_pin, value_name = "FULL_NODE_ID")]
    discovery_pin: Vec<NodeId>,
    /// Optional scoped permission for introduced peers during route preparation.
    #[arg(
        long,
        value_name = "direct|relay,INTRODUCER_ID,SUBJECT_ID,PREFIX,TLS_PORT"
    )]
    introduction: Vec<IntroductionRule>,
    #[arg(long, conflicts_with = "linux_system_scope", hide = true)]
    scope_application: Option<String>,
    #[arg(long, hide = true)]
    linux_system_scope: bool,
    /// Require this existing VPN device for every application-scoped KNP connection.
    #[arg(
        long,
        value_name = "NAME@INDEX",
        requires = "scope_application",
        conflicts_with = "linux_system_scope"
    )]
    vpn_interface: Option<keystone_transport::VpnInterface>,
    /// Enable the local authenticated dashboard on this loopback port (0 selects a free port).
    #[arg(long)]
    control_port: Option<u16>,
}

#[derive(Args)]
pub struct Gateway {
    #[arg(long)]
    state_dir: PathBuf,
    #[arg(long)]
    client_id: String,
    /// Explicit operator pin for controlled multi-relay discovery. Repeat for each participant.
    #[arg(long, value_parser = super::discovery_pin, value_name = "FULL_NODE_ID")]
    discovery_pin: Vec<NodeId>,
    /// Optional scoped permission for introduced peers during route preparation.
    #[arg(
        long,
        value_name = "direct|relay,INTRODUCER_ID,SUBJECT_ID,PREFIX,TLS_PORT"
    )]
    introduction: Vec<IntroductionRule>,
    /// The pinned client's assigned source addresses. Repeat for dual stack.
    #[arg(long, required = true)]
    assigned: Vec<IpAddr>,
    #[arg(long, default_value = "127.0.0.1:0")]
    bind_quic: SocketAddr,
    #[arg(long, default_value = "127.0.0.1:0")]
    bind_tls_tcp: SocketAddr,
    #[arg(long)]
    exit_policy: PathBuf,
    /// The isolated egress interface provisioned with the gateway firewall.
    #[arg(long)]
    underlay_interface: String,
    /// Explicit consent to offer internet exit service on this fixed, unmetered gateway.
    #[arg(long, required = true)]
    confirm_unmetered: bool,
    #[arg(long)]
    deny_prefix: Vec<ipnet::IpNet>,
    #[arg(long)]
    control_port: Option<u16>,
}

fn tunnel_descriptor() -> Result<File> {
    let fd = File::from(std::io::stdin().as_fd().try_clone_to_owned()?);
    ensure!(
        rustix::fs::fcntl_getfl(&fd)?.contains(rustix::fs::OFlags::NONBLOCK),
        "stdin must be a nonblocking Linux TUN descriptor"
    );
    Ok(fd)
}

pub async fn client(args: Client) -> Result<()> {
    let fd = tunnel_descriptor()?;
    let pin = NodeId::from_hex(&args.exit_id)?;
    let (link, rx) = IpLink::internet_client(pin, args.assigned)?;
    let id = crate::cli_state::existing_identity(&args.state_dir)?;
    let mut cfg = NodeConfig::test_participant("internet-client");
    cfg.initial_underlay = UnderlayState::unknown();
    cfg.ip_link = Some(link);
    if args.linux_system_scope {
        cfg.protection_scope = keystone_node::ProtectionScope::LinuxSystem;
    } else if let Some(command) = args.scope_application {
        ensure!(
            command.chars().count() <= 64 && !command.chars().any(char::is_control),
            "invalid application scope label"
        );
        cfg.protection_scope = keystone_node::ProtectionScope::LinuxApplication { command };
    }
    cfg.static_contacts = args.contact;
    cfg.static_contacts.extend(args.invite);
    cfg.discovery_pins = args.discovery_pin;
    cfg.introductions = args.introduction;
    ensure!(
        cfg.static_contacts.len() <= 8,
        "at most eight pinned bootstrap contacts"
    );
    let node = super::start_client(id, cfg, args.vpn_interface).await?;
    let connect = node.clone();
    let setup = tokio::spawn(async move {
        // The supervisor retries after a temporary absence of eligible routes.
        // Kick a first discovery as soon as the static-contact loop makes progress.
        for _ in 0..10 {
            if connect.prepare_ip_exit().await.is_ok() {
                return;
            }
            tokio::time::sleep(Duration::from_secs(1)).await;
        }
    });
    let result = run(node, fd, rx, args.control_port).await;
    setup.abort();
    result
}

pub async fn gateway(args: Gateway) -> Result<()> {
    let fd = tunnel_descriptor()?;
    ensure!(
        args.confirm_unmetered,
        "operator unmetered consent required"
    );
    ensure!(
        !args.underlay_interface.is_empty()
            && args.underlay_interface.len() < 16
            && args
                .underlay_interface
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b".-_".contains(&c)),
        "invalid gateway egress interface name"
    );
    ensure!(
        std::fs::read_to_string("/proc/net/dev")?
            .lines()
            .skip(2)
            .any(|line| {
                line.split_once(':')
                    .is_some_and(|(interface, _)| interface.trim() == args.underlay_interface)
            }),
        "egress interface not present"
    );
    let (link, rx) = IpLink::internet_gateway(NodeId::from_hex(&args.client_id)?, args.assigned)?;
    let mut cfg = NodeConfig::test_participant("internet-gateway");
    cfg.discovery_pins = args.discovery_pin;
    cfg.introductions = args.introduction;
    cfg.bind_quic = args.bind_quic;
    cfg.bind_tls_tcp = args.bind_tls_tcp;
    cfg.ip_link = Some(link);
    cfg.ledger_path = Some(args.state_dir.join("usage.json"));
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    cfg.policy.transit_allowed_interfaces = vec![args.underlay_interface.clone()];
    cfg.policy.exit_policy = Some(serde_json::from_slice::<ExitPolicySummary>(
        &std::fs::read(&args.exit_policy).context("read explicit exit policy")?,
    )?);
    cfg.exit_denied_prefixes = args.deny_prefix;
    cfg.initial_underlay = UnderlayState {
        link_type: LinkType::Ethernet,
        interface_id: args.underlay_interface,
        ..UnderlayState::default()
    };
    let id = crate::cli_state::identity(&args.state_dir)?;
    let node = KeystoneNode::start(id, cfg).await?;
    run(node, fd, rx, args.control_port).await
}

async fn run(
    node: KeystoneNode,
    fd: File,
    packets: tokio::sync::mpsc::Receiver<Vec<u8>>,
    control_port: Option<u16>,
) -> Result<()> {
    let control = match control_port {
        Some(port) => Some(start_control_server(node.clone(), port).await?),
        None => None,
    };
    println!(
        "{}",
        serde_json::json!({
            "node_id": node.node_id().to_hex(), "quic_addr": node.quic_endpoint(),
            "tls_tcp_addr": node.tls_tcp_addr(), "control_url": control.as_ref().map(|c| format!("http://{}/", c.addr)),
            "bearer_token": control.as_ref().map(|c| &c.bearer_token)
        })
    );
    let result = tokio::select! {
        result = drive_linux_tun(node.clone(), fd, packets) => result,
        signal = tokio::signal::ctrl_c() => Ok(signal?),
    };
    if let Some(control) = control {
        control.shutdown();
    }
    node.shutdown().await;
    result
}
