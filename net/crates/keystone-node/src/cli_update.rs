//! Offline, owner-scoped Linux portable installation. The current symlink
//! selects the executable, signed manifest and rollback floor in one rename.
use std::fs::{self, DirBuilder, File, OpenOptions, Permissions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{symlink, DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use anyhow::{bail, ensure, Context, Result};
use clap::Subcommand;
use keystone_proto::update::{
    SignedUpdateManifest, UpdateRollbackState, UpdateTrustPolicy, MAX_UPDATE_MANIFEST_BYTES,
};
use ring::digest::{digest, SHA256};
use rustix::fs::{flock, renameat_with, FlockOperation, OFlags, RenameFlags, CWD};
use rustix::process::geteuid;
use serde::{Deserialize, Serialize};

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
    /// Repair a lost selector from the verified committed slot.
    Recover {
        #[arg(long)]
        store: PathBuf,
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

// Unlike Path::try_exists, this counts dangling symlinks as existing entries.
fn has_entry(path: &Path) -> io::Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e),
    }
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

/// Called under the exclusive store lock. Preserve an observed expiry across
/// installer invocations, including rejected candidates. Only device UTC is
/// written here; a timestamp from an input manifest must never move this floor.
fn checkpoint_utc(dir: &Path, wall: u64) -> Result<()> {
    let path = dir.join("clock.floor");
    if has_entry(&path)? {
        let bytes = bounded(stored(&path)?, 8)?;
        let floor = u64::from_be_bytes(bytes.as_slice().try_into()?);
        ensure!(
            wall >= floor,
            "device time moved backwards; check automatic date and time"
        );
        if wall == floor {
            return Ok(());
        }
    }
    let tmp = dir.join("clock.tmp");
    clean_file(&tmp)?;
    put(&tmp, &wall.to_be_bytes())?;
    fs::rename(tmp, path)?;
    Ok(File::open(dir)?.sync_all()?)
}

fn check_activation_time(start: u64, elapsed: u64, wall: u64, expiry: u64) -> Result<()> {
    ensure!(wall >= start, "device time moved backwards during update");
    ensure!(
        wall.max(start.saturating_add(elapsed)) < expiry,
        "update expired during installation"
    );
    Ok(())
}

#[cfg(test)]
#[test]
fn update_expiry_survives_reopening_and_staging() {
    let dir = tempfile::tempdir().unwrap();
    checkpoint_utc(dir.path(), 200).unwrap();
    assert!(checkpoint_utc(dir.path(), 199).is_err());
    checkpoint_utc(dir.path(), 201).unwrap();
    assert!(check_activation_time(201, 2, 200, 300).is_err());
    assert!(check_activation_time(201, 2, 300, 300).is_err());
    assert!(check_activation_time(201, 99, 201, 300).is_err());
    check_activation_time(201, 98, 299, 300).unwrap();
}

// A separate committed floor detects an accidentally reversed selector. A
// prepared record makes the two durable renames recoverable across crashes.
#[derive(Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Selection {
    slot: String,
    floor: u64,
    policy_sha256: String,
    manifest_sha256: Option<String>,
}

impl Selection {
    fn new(
        slot: &str,
        floor: UpdateRollbackState,
        policy: &Policy,
        manifest: Option<&[u8]>,
    ) -> Self {
        Self {
            slot: slot.to_owned(),
            floor: floor.version_floor(),
            policy_sha256: hex::encode(digest(&SHA256, &policy.bytes)),
            manifest_sha256: manifest.map(|bytes| hex::encode(digest(&SHA256, bytes))),
        }
    }

    fn read(path: &Path) -> Result<Self> {
        let record: Self = serde_json::from_slice(&bounded(stored(path)?, 512)?)?;
        ensure!(
            matches!(record.slot.as_str(), "slot-a" | "slot-b"),
            "invalid committed slot"
        );
        Ok(record)
    }

    fn persist(&self, dir: &Path, name: &str) -> Result<()> {
        let tmp = dir.join("selection.tmp");
        clean_file(&tmp)?;
        put(&tmp, &serde_json::to_vec(self)?)?;
        fs::rename(tmp, dir.join(name))?;
        Ok(File::open(dir)?.sync_all()?)
    }

    fn reconcile(&self, dir: &Path, legacy_selector: bool) -> Result<bool> {
        let committed = dir.join("selection.json");
        let prepared = dir.join("selection.prepared");
        if !has_entry(&committed)? {
            ensure!(
                legacy_selector && !has_entry(&prepared)?,
                "missing committed selection"
            );
            return Ok(false);
        }
        let previous = Self::read(&committed)?;
        if previous == *self {
            if has_entry(&prepared)? {
                clean_file(&prepared)?;
                File::open(dir)?.sync_all()?;
            }
        } else {
            ensure!(
                self.floor > previous.floor
                    && self.slot != previous.slot
                    && Self::read(&prepared)? == *self,
                "active slot differs from committed and prepared release"
            );
            fs::rename(prepared, committed)?;
            File::open(dir)?.sync_all()?;
        }
        Ok(true)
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
    Selection::new("slot-a", floor, &policy, None).persist(tmp.path(), "selection.json")?;
    symlink("./slot-a", tmp.path().join("current"))?;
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
    checkpointed: bool,
    selection: Selection,
    floor: UpdateRollbackState,
}

fn lock_store(path: &Path) -> Result<File> {
    private_dir(path)?;
    let lock = File::open(path)?;
    flock(&lock, FlockOperation::LockExclusive)?;
    // A previous process may have died just after renaming current.
    // Persist the observed selection before recycling its other slot.
    lock.sync_all()?;
    Ok(lock)
}

fn verify_slot(path: &Path, active: &str) -> Result<(Policy, UpdateRollbackState, Selection)> {
    for slot in ["slot-a", "slot-b"] {
        private_dir(&path.join(slot))?;
    }
    let dir = path.join(active);
    let policy = policy(&bounded(stored(&dir.join("channel.json"))?, MAX_CHANNEL)?)?;
    let floor = UpdateRollbackState::decode(&bounded(stored(&dir.join("floor"))?, 16)?)?;
    let mut encoded_manifest = None;
    if floor.version_floor() == policy.trust.current_version_code {
        ensure!(
            active == "slot-a"
                && !has_entry(&dir.join("keystone-node"))?
                && !has_entry(&dir.join("manifest"))?,
            "invalid bootstrap slot"
        );
    } else {
        // Installed artifacts can outlive their metadata. Authenticate this
        // archived manifest at its issue time, then rehash the active bytes.
        let encoded = bounded(stored(&dir.join("manifest"))?, MAX_UPDATE_MANIFEST_BYTES)?;
        let manifest = SignedUpdateManifest::decode(&encoded)?;
        encoded_manifest = Some(encoded);
        let base = UpdateRollbackState::from_installed_version(policy.trust.current_version_code);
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
        check_elf(stored(&dir.join("keystone-node"))?)?;
    }
    let selection = Selection::new(active, floor, &policy, encoded_manifest.as_deref());
    Ok((policy, floor, selection))
}

fn activate(path: &Path, slot: &str, lock: &File) -> Result<()> {
    let next = path.join("current.next");
    clean_file(&next)?;
    symlink(format!("./{slot}"), &next)?;
    fs::rename(next, path.join("current"))?;
    Ok(lock.sync_all()?)
}

fn slot_name(target: &Path) -> Option<(&'static str, bool)> {
    match target.as_os_str().to_str()? {
        "slot-a" => Some(("slot-a", true)),
        "slot-b" => Some(("slot-b", true)),
        "./slot-a" => Some(("slot-a", false)),
        "./slot-b" => Some(("slot-b", false)),
        _ => None,
    }
}

fn recover(path: &Path) -> Result<()> {
    let lock = lock_store(path)?;
    ensure!(
        !has_entry(&path.join("selection.prepared"))?,
        "pending transaction; inspect status before selector repair"
    );
    let committed = Selection::read(&path.join("selection.json"))?;
    let (_, _, verified) = verify_slot(path, &committed.slot)?;
    ensure!(
        verified == committed,
        "committed slot failed integrity verification"
    );
    let current = path.join("current");
    ensure!(
        !has_entry(&current)? || current.symlink_metadata()?.is_symlink(),
        "current contains an unexpected file"
    );
    if let Some((active, _)) = fs::read_link(&current)
        .ok()
        .and_then(|link| slot_name(&link))
    {
        if active != committed.slot {
            if let Ok((_, current_floor, _)) = verify_slot(path, active) {
                ensure!(
                    current_floor.version_floor() <= committed.floor,
                    "refusing to roll back a higher verified active release"
                );
            }
        }
    }
    activate(path, &committed.slot, &lock)
}

impl Store {
    fn open(path: &Path) -> Result<Self> {
        let lock = lock_store(path)?;
        let (active, legacy_selector) = slot_name(&fs::read_link(path.join("current"))?)
            .context("invalid active slot; verify the committed selection before recovery")?;
        let (policy, floor, selection) = verify_slot(path, active)?;
        let checkpointed = selection.reconcile(path, legacy_selector)?;
        Ok(Self {
            path: path.to_owned(),
            checkpointed,
            selection,
            _lock: lock,
            policy,
            active,
            floor,
        })
    }

    fn install(&self, encoded: &[u8], source: File, next_policy: Option<&Policy>) -> Result<()> {
        let manifest = SignedUpdateManifest::decode(encoded)?;
        let start = Instant::now();
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        checkpoint_utc(&self.path, now)?;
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
        if !self.checkpointed {
            // Existing stage-five stores retain their established trust boundary.
            self.selection.persist(&self.path, "selection.json")?;
        }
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
        Selection::new(slot, floor, next, Some(encoded))
            .persist(&self.path, "selection.prepared")?;
        let observed = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        checkpoint_utc(&self.path, observed)?;
        let wall = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        ensure!(
            wall >= observed,
            "device time moved backwards during update"
        );
        let elapsed = start.elapsed().as_secs();
        if let Err(error) =
            check_activation_time(now, elapsed, wall, installed.body.expires_at_secs)
        {
            checkpoint_utc(&self.path, wall.max(now.saturating_add(elapsed)))?;
            return Err(error);
        }
        activate(&self.path, slot, &self._lock)?;
        fs::rename(
            self.path.join("selection.prepared"),
            self.path.join("selection.json"),
        )?;
        self._lock.sync_all()?;
        Ok(())
    }
}

fn check_elf(mut file: File) -> Result<()> {
    // Native little-endian ELF64 for the two Linux portable targets. Inspect
    // file-backed segments and entry without executing any candidate code.
    const HEADER: usize = 64;
    const PROGRAM: usize = 56;
    let size = file.metadata()?.len();
    let mut header = [0; HEADER];
    file.read_exact(&mut header)?;
    let machine = if platform()?.starts_with("linux-x86_64-") {
        62
    } else {
        183
    };
    ensure!(
        &header[..7] == b"\x7fELF\x02\x01\x01"
            && matches!(u16::from_le_bytes(header[16..18].try_into()?), 2 | 3)
            && u16::from_le_bytes(header[18..20].try_into()?) == machine
            && u32::from_le_bytes(header[20..24].try_into()?) == 1
            && u16::from_le_bytes(header[52..54].try_into()?) as usize == HEADER
            && u16::from_le_bytes(header[54..56].try_into()?) as usize == PROGRAM,
        "expected a native ELF64 portable executable"
    );
    let entry = u64::from_le_bytes(header[24..32].try_into()?);
    ensure!(entry != 0, "ELF has no program entry point");
    let offset = u64::from_le_bytes(header[32..40].try_into()?);
    let count = u16::from_le_bytes(header[56..58].try_into()?);
    let table_bytes = u64::from(count) * PROGRAM as u64;
    ensure!(
        count > 0
            && table_bytes <= 65536
            && offset >= HEADER as u64
            && offset
                .checked_add(table_bytes)
                .is_some_and(|end| end <= size),
        "invalid ELF program header table"
    );
    file.seek(SeekFrom::Start(offset))?;
    let mut executable_entry = false;
    for _ in 0..count {
        let mut program = [0; PROGRAM];
        file.read_exact(&mut program)?;
        let kind = u32::from_le_bytes(program[..4].try_into()?);
        if kind == 0 {
            // PT_NULL leaves all remaining fields unspecified.
            continue;
        }
        let flags = u32::from_le_bytes(program[4..8].try_into()?);
        let offset = u64::from_le_bytes(program[8..16].try_into()?);
        let address = u64::from_le_bytes(program[16..24].try_into()?);
        let file_bytes = u64::from_le_bytes(program[32..40].try_into()?);
        let memory_bytes = u64::from_le_bytes(program[40..48].try_into()?);
        ensure!(
            file_bytes == 0
                || offset
                    .checked_add(file_bytes)
                    .is_some_and(|end| end <= size),
            "ELF segment extends beyond the signed file"
        );
        if kind == 1 {
            // PT_LOAD
            let align = u64::from_le_bytes(program[48..56].try_into()?);
            ensure!(
                file_bytes <= memory_bytes
                    && address.checked_add(memory_bytes).is_some()
                    && (align <= 1
                        || (align.is_power_of_two() && address % align == offset % align)),
                "invalid ELF load segment"
            );
            if flags & 1 != 0
                && entry
                    .checked_sub(address)
                    .is_some_and(|delta| delta < file_bytes)
            {
                executable_entry = true;
            }
        }
    }
    ensure!(
        executable_entry,
        "ELF entry is outside executable file-backed segments"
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
        Command::Recover { store } => {
            recover(&store)?;
            println!("Restored verified committed release selection");
        }
        Command::Status { store } => {
            let tx = Store::open(&store)?;
            println!(
                "{}",
                serde_json::json!({
                    "target": platform()?, "version_floor": tx.floor.version_floor(),
                    "policy_version": tx.policy.generation, "selection_checkpointed": tx.checkpointed,
                    "policy_sha256": hex::encode(digest(&SHA256, &tx.policy.bytes)),
                    "installed": tx.floor.version_floor() > tx.policy.trust.current_version_code
                })
            );
        }
    }
    Ok(())
}
