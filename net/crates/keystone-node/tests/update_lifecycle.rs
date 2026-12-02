#![cfg(all(
    target_os = "linux",
    any(target_arch = "aarch64", target_arch = "x86_64")
))]
use keystone_proto::identity::NodeIdentity;
use keystone_proto::update::{SignedUpdateManifest, UpdateArtifact, UpdateManifestBody};
use ring::digest::{digest, SHA256};
use std::fs::{self, Permissions};
use std::os::unix::fs::{symlink, PermissionsExt};
use std::os::unix::process::ExitStatusExt;
use std::path::Path;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

fn cli(store: &Path, operation: &str) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_keystone-node"));
    command
        .env("TOKIO_WORKER_THREADS", "1")
        .args(["update", operation, "--store"])
        .arg(store);
    command
}

fn sign(version: u64, bytes: &[u8], signers: &[(&str, &NodeIdentity)]) -> Vec<u8> {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let body = UpdateManifestBody {
        version_code: version,
        version_semver: format!("0.1.{version}"),
        issued_at_secs: now - 60,
        expires_at_secs: now + 3600,
        revoked_key_ids: vec![],
        artifacts: vec![UpdateArtifact {
            platform: format!("linux-{}-portable-keystone-node", std::env::consts::ARCH),
            sha256_hex: hex::encode(digest(&SHA256, bytes)),
            size_bytes: bytes.len() as u64,
            url: "https://example.invalid/offline-fixture".into(),
        }],
    };
    postcard::to_allocvec(&SignedUpdateManifest::sign_with(body, signers).unwrap()).unwrap()
}

fn select(store: &Path, name: &str) {
    symlink(name, store.join("test-selector")).unwrap();
    fs::rename(store.join("test-selector"), store.join("current")).unwrap();
}

fn write_private(path: &Path, bytes: &[u8]) {
    fs::write(path, bytes).unwrap();
    fs::set_permissions(path, Permissions::from_mode(0o600)).unwrap();
}

fn status(store: &Path) -> serde_json::Value {
    let output = cli(store, "status").output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

// Reconstruct the two possible post-crash directory images from checkpoints
// actually emitted by the CLI. Reopen each with a fresh process.
fn check_commit_windows(store: &Path, old: &[u8]) {
    let committed = store.join("selection.json");
    let prepared = store.join("selection.prepared");
    let new = fs::read(&committed).unwrap();

    select(store, "./slot-a");
    write_private(&committed, old);
    write_private(&prepared, &new);
    assert_eq!(status(store)["version_floor"], 5);
    assert!(!prepared.exists());

    write_private(&prepared, &new);
    select(store, "./slot-b");
    assert!(!cli(store, "recover").output().unwrap().status.success());
    assert_eq!(status(store)["version_floor"], 6);
    assert_eq!(fs::read(&committed).unwrap(), new);
    assert!(!prepared.exists());

    write_private(&committed, old);
    assert!(!cli(store, "recover").output().unwrap().status.success());
    fs::remove_file(&committed).unwrap();
    assert!(!cli(store, "status").output().unwrap().status.success());
    write_private(&committed, &new);
}

#[test]
fn private_portable_install_survives_interruption_and_rejects_replay() {
    // The public installer deliberately refuses a privileged execution context.
    if rustix::process::geteuid().is_root() {
        return;
    }
    let dir = tempfile::Builder::new()
        .permissions(Permissions::from_mode(0o700))
        .tempdir()
        .unwrap();
    let store = dir.path().join("store");
    let keys = [
        NodeIdentity::generate().unwrap(),
        NodeIdentity::generate().unwrap(),
        NodeIdentity::generate().unwrap(),
    ];
    let policy = serde_json::to_vec(&serde_json::json!({
        "policy_version":1, "initial_floor": 5, "threshold": 2, "revoked": [],
        "keys": [["one", hex::encode(keys[0].public_key())],["two", hex::encode(keys[1].public_key())]]
    })).unwrap();
    let policy_file = dir.path().join("policy.json");
    fs::write(&policy_file, &policy).unwrap();
    let init = |pin: &str| {
        cli(&store, "init")
            .arg("--policy")
            .arg(&policy_file)
            .arg("--policy-sha256")
            .arg(pin)
            .output()
            .unwrap()
            .status
            .success()
    };
    assert!(!init(&"00".repeat(32)));
    assert!(!store.exists());
    let pin = hex::encode(digest(&SHA256, &policy));
    assert!(init(&pin));
    assert!(!init(&pin));

    // A dangling directory entry in the bootstrap slot is still an artifact.
    let dangling = store.join("current/manifest");
    symlink("missing-file", &dangling).unwrap();
    assert!(!cli(&store, "status").output().unwrap().status.success());
    fs::remove_file(dangling).unwrap();

    let committed = store.join("selection.json");
    let bootstrap = fs::read(&committed).unwrap();
    fs::remove_file(&committed).unwrap();
    select(&store, "slot-a"); // Stage-five on-disk fixture.
    assert_eq!(status(&store)["selection_checkpointed"], false);
    assert_eq!(status(&store)["policy_sha256"], pin);
    let manifest = dir.path().join("release.postcard");
    let artifact = dir.path().join("candidate");
    let mut payload = fs::read("/usr/bin/true").unwrap();
    let signed = |version, bytes: &[u8], which: &[usize]| {
        let labels = ["one", "two", "three"];
        let signers: Vec<_> = which.iter().map(|&i| (labels[i], &keys[i])).collect();
        fs::write(&manifest, sign(version, bytes, &signers)).unwrap();
    };
    let install = || {
        let mut cmd = cli(&store, "install");
        cmd.arg("--manifest")
            .arg(&manifest)
            .arg("--artifact")
            .arg(&artifact);
        cmd
    };
    let floor = || status(&store)["version_floor"].as_u64().unwrap();

    fs::write(&artifact, &payload).unwrap();
    signed(6, &payload, &[0]);
    assert!(!install().output().unwrap().status.success());
    assert_eq!(floor(), 5);
    signed(6, &payload, &[0, 1]);
    assert!(install().output().unwrap().status.success());
    assert_eq!(floor(), 6);
    assert!(Command::new(store.join("current/keystone-node"))
        .status()
        .unwrap()
        .success());
    assert!(!install().output().unwrap().status.success());

    // Both slot-a and slot-b are individually consistent at this point.
    // Repointing the selector alone must not lower a committed version.
    select(&store, "./slot-a");
    assert!(!cli(&store, "status").output().unwrap().status.success());
    assert!(!install().output().unwrap().status.success());
    assert!(cli(&store, "recover").output().unwrap().status.success());
    assert_eq!(floor(), 6);
    assert_eq!(status(&store)["selection_checkpointed"], true);
    check_commit_windows(&store, &bootstrap);

    // A parseable, structurally valid policy can differ from the committed pin.
    let active_policy = store.join("current/channel.json");
    let mut changed: serde_json::Value = serde_json::from_slice(&policy).unwrap();
    changed["policy_version"] = 2.into();
    fs::write(&active_policy, serde_json::to_vec(&changed).unwrap()).unwrap();
    assert!(!cli(&store, "status").output().unwrap().status.success());
    assert!(!install().output().unwrap().status.success());
    assert!(!cli(&store, "recover").output().unwrap().status.success());
    fs::write(active_policy, &policy).unwrap();
    assert_eq!(floor(), 6);

    // A stage-five store with an installed release also verifies and migrates.
    fs::remove_file(&committed).unwrap();
    select(&store, "slot-b");
    assert_eq!(floor(), 6);
    assert_eq!(status(&store)["selection_checkpointed"], false);

    // Even correctly signed bytes can be a truncated release publication.
    for truncated in [
        &payload[..20],
        &payload[..64],
        &payload[..payload.len() / 2],
    ] {
        signed(7, truncated, &[0, 1]);
        fs::write(&artifact, truncated).unwrap();
        assert!(!install().output().unwrap().status.success());
        assert_eq!(floor(), 6);
    }

    // A changed source of exactly the signed length never changes activation.
    signed(7, &payload, &[0, 1]);
    payload[0] ^= 1;
    fs::write(&artifact, &payload).unwrap();
    assert!(!install().output().unwrap().status.success());
    assert_eq!(floor(), 6);
    payload[0] ^= 1;

    // A real kernel file-size limit terminates the child mid-copy. The input
    // has no I/O hooks, and this needs neither privileges nor a timing race.
    let candidate = store.join("slot-a/keystone-node");
    payload.resize(4 * 1024 * 1024, 0);
    fs::write(&artifact, &payload).unwrap();
    signed(7, &payload, &[0, 1]);
    let installer = install();
    let interrupted = Command::new("/bin/sh")
        .args([
            "-c",
            r#"ulimit -c 0; ulimit -f 1024 || exit 99; exec "$@""#,
            "fixture",
        ])
        .arg(installer.get_program())
        .args(installer.get_args())
        .env("TOKIO_WORKER_THREADS", "1")
        .output()
        .unwrap();
    assert_eq!(interrupted.status.signal(), Some(25)); // Linux SIGXFSZ
    let partial = fs::metadata(candidate).unwrap().len();
    assert!(partial > 0 && partial < payload.len() as u64);
    assert_eq!(floor(), 6);
    // Also cover an orphaned next-pointer from interruption just before rename.
    symlink("slot-a", store.join("current.next")).unwrap();
    let attempts = std::thread::scope(|s| {
        let first = s.spawn(|| install().output().unwrap().status.success());
        let second = s.spawn(|| install().output().unwrap().status.success());
        (first.join().unwrap(), second.join().unwrap())
    });
    assert!(matches!(attempts, (true, false) | (false, true)));
    assert_eq!(floor(), 7);

    let successor = serde_json::to_vec(&serde_json::json!({
        "policy_version":2, "initial_floor":5, "threshold":2, "revoked":["one"],
        "keys":[["one",hex::encode(keys[0].public_key())],["two",hex::encode(keys[1].public_key())],
                ["three",hex::encode(keys[2].public_key())]]
    }))
    .unwrap();
    fs::write(&policy_file, &successor).unwrap();
    let next_pin = hex::encode(digest(&SHA256, &successor));
    let rotate = |pin: &str| {
        cli(&store, "rotate")
            .arg("--policy")
            .arg(&policy_file)
            .arg("--policy-sha256")
            .arg(pin)
            .arg("--manifest")
            .arg(&manifest)
            .arg("--artifact")
            .arg(&artifact)
            .output()
            .unwrap()
            .status
            .success()
    };
    signed(8, &payload, &[0, 1]);
    assert!(!rotate(&next_pin)); // old quorum alone
    signed(8, &payload, &[1, 2]);
    assert!(!rotate(&next_pin)); // new quorum alone
    signed(8, &payload, &[0, 1, 2]);
    assert!(!rotate(&pin)); // wrong independent new policy pin
    assert_eq!(floor(), 7);
    assert!(rotate(&next_pin));
    assert_eq!(floor(), 8);
    signed(9, &payload, &[0, 1, 2]);
    for forget_key in [false, true] {
        let mut next: serde_json::Value = serde_json::from_slice(&successor).unwrap();
        next["policy_version"] = 3.into();
        next["revoked"] = serde_json::json!([]);
        if forget_key {
            next["keys"].as_array_mut().unwrap().remove(0);
        }
        let bytes = serde_json::to_vec(&next).unwrap();
        fs::write(&policy_file, &bytes).unwrap();
        assert!(!rotate(&hex::encode(digest(&SHA256, &bytes))));
        assert_eq!(floor(), 8);
    }
    signed(9, &payload, &[0, 1]); // revoked signer no longer counts
    assert!(!install().output().unwrap().status.success());
    signed(9, &payload, &[1, 2]);
    assert!(install().output().unwrap().status.success());
    assert_eq!(floor(), 9);
    fs::remove_file(store.join("current/floor")).unwrap();
    assert!(!cli(&store, "status").output().unwrap().status.success());
    signed(10, &payload, &[1, 2]);
    assert!(!install().output().unwrap().status.success());
}

#[test]
fn cli_enforces_total_historical_signer_limit_at_provisioning() {
    if rustix::process::geteuid().is_root() {
        return;
    }
    let dir = tempfile::Builder::new()
        .permissions(Permissions::from_mode(0o700))
        .tempdir()
        .unwrap();
    let mut keys = Vec::new();
    for index in 0..33 {
        keys.push((
            format!("local-{index}"),
            hex::encode(NodeIdentity::generate().unwrap().public_key()),
        ));
    }
    for (count, accepted) in [(32, true), (33, false)] {
        let store = dir.path().join(format!("store-{count}"));
        let policy = serde_json::to_vec(&serde_json::json!({
            "policy_version":1, "initial_floor": 5, "threshold": 2, "keys": &keys[..count],
            "revoked": keys[..count-2].iter().map(|(id,_)| id).collect::<Vec<_>>(),
        }))
        .unwrap();
        let file = dir.path().join("policy");
        fs::write(&file, &policy).unwrap();
        let output = cli(&store, "init")
            .arg("--policy")
            .arg(file)
            .arg("--policy-sha256")
            .arg(hex::encode(digest(&SHA256, &policy)))
            .output()
            .unwrap();
        assert_eq!(output.status.success(), accepted);
        assert_eq!(store.exists(), accepted);
    }
}

#[test]
#[ignore = "generates disposable signed guest inputs for vm_update_cut.py"]
fn export_power_cut_inputs() {
    let output = std::path::PathBuf::from(std::env::var_os("KNP_UPDATE_VM_INPUTS").unwrap());
    assert!(output.is_dir() && output.read_dir().unwrap().next().is_none());
    let keys = [
        NodeIdentity::generate().unwrap(),
        NodeIdentity::generate().unwrap(),
    ];
    let signers = [("one", &keys[0]), ("two", &keys[1])];
    let policy = serde_json::to_vec(&serde_json::json!({
        "policy_version":1, "initial_floor": 5, "threshold": 2, "revoked": [],
        "keys": signers.iter().map(|(id,key)| (id,hex::encode(key.public_key()))).collect::<Vec<_>>(),
    })).unwrap();
    let mut payload = fs::read("/usr/bin/true").unwrap();
    fs::write(output.join("channel"), &policy).unwrap();
    fs::write(output.join("pin"), hex::encode(digest(&SHA256, &policy))).unwrap();
    fs::write(output.join("small"), &payload).unwrap();
    fs::write(output.join("six"), sign(6, &payload, &signers)).unwrap();
    payload.resize(64 * 1024 * 1024, 0);
    fs::write(output.join("seven"), sign(7, &payload, &signers)).unwrap();
}
