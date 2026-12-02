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

    let manifest = dir.path().join("release.postcard");
    let artifact = dir.path().join("candidate");
    let mut payload = fs::read("/usr/bin/true").unwrap();
    let signed = |version, bytes: &[u8], which: &[usize]| {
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
        let labels = ["one", "two", "three"];
        let signers: Vec<_> = which.iter().map(|&i| (labels[i], &keys[i])).collect();
        let signed = SignedUpdateManifest::sign_with(body, &signers).unwrap();
        fs::write(&manifest, postcard::to_allocvec(&signed).unwrap()).unwrap();
    };
    let install = || {
        let mut cmd = cli(&store, "install");
        cmd.arg("--manifest")
            .arg(&manifest)
            .arg("--artifact")
            .arg(&artifact);
        cmd
    };
    let floor = || {
        let result = cli(&store, "status").output().unwrap();
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        serde_json::from_slice::<serde_json::Value>(&result.stdout).unwrap()["version_floor"]
            .as_u64()
            .unwrap()
    };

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
