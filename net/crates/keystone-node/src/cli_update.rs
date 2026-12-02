//! Offline, owner-scoped Linux portable installation. The current symlink
//! selects the executable, signed manifest and rollback floor in one rename.
use std::fs::{self, DirBuilder, File, OpenOptions, Permissions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{symlink, DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{bail, ensure, Context, Result};
use clap::Subcommand;
use keystone_proto::update::{
    SignedUpdateManifest, UpdateRollbackState, UpdateTrustPolicy, MAX_UPDATE_MANIFEST_BYTES,
};
use ring::digest::{digest, SHA256};
use rustix::fs::{flock, renameat_with, FlockOperation, OFlags, RenameFlags, CWD};
use rustix::process::geteuid;
use serde::Deserialize;

const MAX_BINARY: u64 = 256 * 1024 * 1024;
const MAX_CHANNEL: usize = 8192;

#[derive(Subcommand)]
pub enum Command {
    /// Provision a new private store from an independently pinned policy.
    Init {
        #[arg(long)]
        store: PathBuf,
        #[arg(long)]
        policy: PathBuf,
        #[arg(long)]
        policy_sha256: String,
    },
    /// Authenticate and atomically activate a local portable binary.
    Install {
        #[arg(long)]
        store: PathBuf,
        #[arg(long)]
        manifest: PathBuf,
        #[arg(long)]
        artifact: PathBuf,
    },
    /// Rotate release keys together with a newer, jointly signed portable release.
    Rotate {
        #[arg(long)]
        store: PathBuf,
        #[arg(long)]
        policy: PathBuf,
        #[arg(long)]
        policy_sha256: String,
        #[arg(long)]
        manifest: PathBuf,
        #[arg(long)]
        artifact: PathBuf,
    },
    /// Read and verify the active slot and its durable rollback floor.
    Status {
        #[arg(long)]
        store: PathBuf,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Channel {
    policy_version: u64,
    initial_floor: u64,
    threshold: usize,
    keys: Vec<(String, String)>,
    revoked: Vec<String>,
}

struct Policy {
    bytes: Vec<u8>,
    generation: u64,
    trust: UpdateTrustPolicy,
}

fn policy(bytes: &[u8]) -> Result<Policy> {
    let c: Channel = serde_json::from_slice(bytes)?;
    let keys = c
        .keys
        .into_iter()
        .map(|(label, encoded)| {
            let mut key = [0; 32];
            hex::decode_to_slice(encoded, &mut key)?;
            Ok((label, key))
        })
        .collect::<Result<Vec<_>>>()?;
    let policy = UpdateTrustPolicy {
        trusted_keys: keys,
        revoked_key_ids: c.revoked,
        min_signatures: c.threshold,
        current_version_code: c.initial_floor,
    };
    policy.validate()?;
    ensure!(
        policy.min_signatures >= 2
            && policy
                .trusted_keys
                .iter()
                .filter(|(id, _)| !policy.revoked_key_ids.contains(id))
                .count()
                >= policy.min_signatures,
        "portable releases require at least two active independent signer keys"
    );
    ensure!(
        c.policy_version > 0
            && policy
                .revoked_key_ids
                .iter()
                .all(|id| policy.trusted_keys.iter().any(|(label, _)| label == id)),
        "invalid policy version or unknown revoked key"
    );
    Ok(Policy {
        bytes: bytes.to_owned(),
        generation: c.policy_version,
        trust: policy,
    })
}

fn platform() -> Result<&'static str> {
    match std::env::consts::ARCH {
        "x86_64" => Ok("linux-x86_64-portable-keystone-node"),
        "aarch64" => Ok("linux-aarch64-portable-keystone-node"),
        _ => bail!("unsupported portable ELF target"),
    }
}

// Traverse a clean absolute path. A sticky root-owned temporary directory may
// contain an owner-private parent, as in isolated tests. No other user can
// replace a checked component or manage this installation.
fn private_dir(dir: &Path) -> Result<()> {
    ensure!(dir.is_absolute(), "provide an absolute store path");
    let uid = geteuid().as_raw();
    let mut path = PathBuf::from("/");
    for component in dir.components() {
        match component {
            Component::RootDir => continue,
            Component::Normal(name) => path.push(name),
            _ => bail!("invalid store path"),
        }
        let m = path.symlink_metadata()?;
        ensure!(
            m.is_dir()
                && (m.uid() == uid || m.uid() == 0)
                && (m.mode() & 0o022 == 0 || (m.uid() == 0 && m.mode() & 0o1000 != 0)),
            "store path passes through an untrusted directory"
        );
    }
    let m = dir.symlink_metadata()?;
    ensure!(
        m.uid() == uid && m.mode() & 0o077 == 0,
        "store directory must be owner-only"
    );
    Ok(())
}

fn input(path: &Path) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags((OFlags::NOFOLLOW | OFlags::NONBLOCK).bits() as i32)
        .open(path)?;
    ensure!(file.metadata()?.is_file(), "expected a regular file");
    Ok(file)
}

fn stored(path: &Path) -> Result<File> {
    let file = input(path)?;
    let m = file.metadata()?;
    ensure!(
        m.uid() == geteuid().as_raw() && m.mode() & 0o077 == 0 && m.nlink() == 1,
        "invalid stored file permissions, owner or link count"
    );
    Ok(file)
}

fn bounded(file: File, max: usize) -> Result<Vec<u8>> {
    ensure!(file.metadata()?.len() <= max as u64, "file exceeds limit");
    let mut bytes = Vec::new();
    file.take(max as u64 + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= max, "file exceeds limit");
    Ok(bytes)
}

fn new_file(path: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(path)?)
}

fn put(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = new_file(path)?;
    file.write_all(bytes)?;
    Ok(file.sync_all()?)
}

fn clean_file(path: &Path) -> Result<()> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e.into()),
    }
}

fn pinned_policy(bytes: &[u8], pinned: &str) -> Result<Policy> {
    let mut pin = [0; 32];
    hex::decode_to_slice(pinned, &mut pin)?;
    ensure!(
        digest(&SHA256, bytes).as_ref() == pin,
        "policy digest differs from independent pin"
    );
    policy(bytes)
}

fn init(store: &Path, bytes: &[u8], pinned: &str) -> Result<()> {
    ensure!(store.file_name().is_some(), "invalid store name");
    let parent = store.parent().context("missing parent")?;
    private_dir(parent)?;
    let policy = pinned_policy(bytes, pinned)?;
    ensure!(policy.generation == 1, "initial policy version must be one");
    let tmp = tempfile::Builder::new()
        .prefix(".keystone-provision-")
        .permissions(Permissions::from_mode(0o700))
        .tempdir_in(parent)?;
    for slot in ["slot-a", "slot-b"] {
        DirBuilder::new()
            .mode(0o700)
            .create(tmp.path().join(slot))?;
    }
    put(&tmp.path().join("slot-a/channel.json"), bytes)?;
    let floor = UpdateRollbackState::from_installed_version(policy.trust.current_version_code);
    put(&tmp.path().join("slot-a/floor"), &floor.encode())?;
    for slot in ["slot-a", "slot-b"] {
        File::open(tmp.path().join(slot))?.sync_all()?;
    }
    symlink("slot-a", tmp.path().join("current"))?;
    File::open(tmp.path())?.sync_all()?;
    renameat_with(CWD, tmp.path(), CWD, store, RenameFlags::NOREPLACE)?;
    File::open(parent)?.sync_all()?;
    Ok(())
}

struct Store {
    path: PathBuf,
    _lock: File,
    policy: Policy,
    active: &'static str,
    floor: UpdateRollbackState,
}

impl Store {
    fn open(path: &Path) -> Result<Self> {
        private_dir(path)?;
        let lock = File::open(path)?;
        flock(&lock, FlockOperation::LockExclusive)?;
        // A previous process may have died just after renaming current.
        // Persist the observed selection before recycling its other slot.
        lock.sync_all()?;
        let active = match fs::read_link(path.join("current"))?.as_os_str().to_str() {
            Some("slot-a") => "slot-a",
            Some("slot-b") => "slot-b",
            _ => bail!("invalid active slot; repair from an independently trusted backup"),
        };
        for slot in ["slot-a", "slot-b"] {
            private_dir(&path.join(slot))?;
        }
        let dir = path.join(active);
        let policy = policy(&bounded(stored(&dir.join("channel.json"))?, MAX_CHANNEL)?)?;
        let floor = UpdateRollbackState::decode(&bounded(stored(&dir.join("floor"))?, 16)?)?;
        if floor.version_floor() == policy.trust.current_version_code {
            ensure!(
                active == "slot-a"
                    && !dir.join("keystone-node").try_exists()?
                    && !dir.join("manifest").try_exists()?,
                "invalid bootstrap slot"
            );
        } else {
            // Installed artifacts can outlive their metadata. Authenticate this
            // archived manifest at its issue time, then rehash the active bytes.
            let manifest = SignedUpdateManifest::decode(&bounded(
                stored(&dir.join("manifest"))?,
                MAX_UPDATE_MANIFEST_BYTES,
            )?)?;
            let base =
                UpdateRollbackState::from_installed_version(policy.trust.current_version_code);
            let target = manifest.verify_target(
                &policy.trust,
                base,
                manifest.body.issued_at_secs,
                platform()?,
            )?;
            ensure!(
                target.version_code() == floor.version_floor(),
                "installed floor mismatch"
            );
            let binary = stored(&dir.join("keystone-node"))?;
            ensure!(
                binary.metadata()?.mode() & 0o7777 == 0o500,
                "invalid executable mode"
            );
            target.verify_download(binary, MAX_BINARY)?;
        }
        Ok(Self {
            path: path.to_owned(),
            _lock: lock,
            policy,
            active,
            floor,
        })
    }

    fn install(&self, encoded: &[u8], source: File, next_policy: Option<&Policy>) -> Result<()> {
        let manifest = SignedUpdateManifest::decode(encoded)?;
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        let next = next_policy.unwrap_or(&self.policy);
        if next_policy.is_some() {
            ensure!(
                self.policy.generation.checked_add(1) == Some(next.generation)
                    && self.policy.trust.current_version_code == next.trust.current_version_code
                    && next.trust.min_signatures >= self.policy.trust.min_signatures,
                "invalid policy succession, threshold or initial floor"
            );
            ensure!(
                self.policy
                    .trust
                    .trusted_keys
                    .iter()
                    .all(|key| next.trust.trusted_keys.contains(key))
                    && self
                        .policy
                        .trust
                        .revoked_key_ids
                        .iter()
                        .all(|id| next.trust.revoked_key_ids.contains(id)),
                "retain historical keys and permanent revocations"
            );
            manifest.verify_target(&self.policy.trust, self.floor, now, platform()?)?;
        }
        let target = manifest.verify_target(&next.trust, self.floor, now, platform()?)?;
        let size = target.metadata().size_bytes;
        ensure!(
            size <= MAX_BINARY && source.metadata()?.len() == size,
            "artifact size mismatch or over limit"
        );
        let slot = if self.active == "slot-a" {
            "slot-b"
        } else {
            "slot-a"
        };
        let dir = self.path.join(slot);
        // Only these fixed names in the inactive private slot can be replaced.
        for name in ["keystone-node", "manifest", "floor", "channel.json"] {
            clean_file(&dir.join(name))?;
        }
        let binary_path = dir.join("keystone-node");
        let mut copy = new_file(&binary_path)?;
        ensure!(
            io::copy(&mut source.take(size + 1), &mut copy)? == size,
            "input changed while staging"
        );
        copy.set_permissions(Permissions::from_mode(0o500))?;
        copy.sync_all()?;
        drop(copy);
        let proof = target.verify_download(stored(&binary_path)?, MAX_BINARY)?;
        check_elf(stored(&binary_path)?)?;
        put(&dir.join("manifest"), encoded)?;
        put(&dir.join("channel.json"), &next.bytes)?;
        let installed = SignedUpdateManifest::decode(&bounded(
            stored(&dir.join("manifest"))?,
            MAX_UPDATE_MANIFEST_BYTES,
        )?)?;
        let readback = installed.verify_target(&next.trust, self.floor, now, platform()?)?;
        let mut floor = self.floor;
        floor.record_installation(proof, readback.version_code())?;
        put(&dir.join("floor"), &floor.encode())?;
        File::open(&dir)?.sync_all()?;
        let next = self.path.join("current.next");
        clean_file(&next)?;
        symlink(slot, &next)?;
        fs::rename(next, self.path.join("current"))?;
        self._lock.sync_all()?;
        Ok(())
    }
}

fn check_elf(mut file: File) -> Result<()> {
    let mut header = [0u8; 20];
    file.read_exact(&mut header)?;
    let machine = if platform()?.starts_with("linux-x86_64-") {
        62
    } else {
        183
    };
    ensure!(
        &header[..7] == b"\x7fELF\x02\x01\x01"
            && matches!(u16::from_le_bytes([header[16], header[17]]), 2 | 3)
            && u16::from_le_bytes([header[18], header[19]]) == machine,
        "expected a native ELF64 portable executable"
    );
    Ok(())
}

pub fn run(command: Command) -> Result<()> {
    ensure!(
        !geteuid().is_root(),
        "use an ordinary account for portable installation"
    );
    platform()?;
    match command {
        Command::Init {
            store,
            policy,
            policy_sha256,
        } => {
            init(
                &store,
                &bounded(input(&policy)?, MAX_CHANNEL)?,
                &policy_sha256,
            )?;
            println!("Portable release channel provisioned");
        }
        Command::Install {
            store,
            manifest,
            artifact,
        } => {
            let tx = Store::open(&store)?;
            tx.install(
                &bounded(input(&manifest)?, MAX_UPDATE_MANIFEST_BYTES)?,
                input(&artifact)?,
                None,
            )?;
            println!(
                "Activated {}",
                store.join("current/keystone-node").display()
            );
        }
        Command::Rotate {
            store,
            policy,
            policy_sha256,
            manifest,
            artifact,
        } => {
            let tx = Store::open(&store)?;
            let next = pinned_policy(&bounded(input(&policy)?, MAX_CHANNEL)?, &policy_sha256)?;
            tx.install(
                &bounded(input(&manifest)?, MAX_UPDATE_MANIFEST_BYTES)?,
                input(&artifact)?,
                Some(&next),
            )?;
            println!(
                "Activated release and policy generation {}",
                next.generation
            );
        }
        Command::Status { store } => {
            let tx = Store::open(&store)?;
            println!(
                "{}",
                serde_json::json!({
                    "target": platform()?, "version_floor": tx.floor.version_floor(),
                    "policy_version": tx.policy.generation,
                    "installed": tx.floor.version_floor() > tx.policy.trust.current_version_code
                })
            );
        }
    }
    Ok(())
}
