//! Local CLI storage. Both writers and concurrent first starts see a complete seed.
#[cfg(not(windows))]
use anyhow::bail;
#[cfg(unix)]
use anyhow::Context;
#[cfg(not(windows))]
use anyhow::Result;
#[cfg(not(windows))]
use keystone_proto::identity::NodeIdentity;
#[cfg(not(windows))]
use std::path::Path;

#[cfg(unix)]
pub fn identity(dir: &Path) -> Result<NodeIdentity> {
    load(dir, true)
}

// An IP assignment already names the provisioned client's public key.
// Neither launching an application nor restarting its worker may replace it.
#[cfg(target_os = "linux")]
pub fn existing_identity(dir: &Path) -> Result<NodeIdentity> {
    load(dir, false).context("restore the provisioned IP client identity")
}

#[cfg(unix)]
fn load(dir: &Path, allow_creation: bool) -> Result<NodeIdentity> {
    use rustix::{
        fs::{open, Mode, OFlags},
        process::geteuid,
    };
    use std::{
        fs::{DirBuilder, File},
        io::{Read, Write},
        os::{
            fd::OwnedFd,
            unix::fs::{DirBuilderExt, MetadataExt},
        },
    };
    use zeroize::Zeroizing;

    if allow_creation {
        DirBuilder::new().recursive(true).mode(0o700).create(dir)?;
    }
    let owner = geteuid().as_raw();
    let meta = dir.symlink_metadata()?;
    if !meta.is_dir() || meta.uid() != owner || meta.mode() & 0o077 != 0 {
        bail!("choose an owner-only state directory (mode 0700)");
    }
    let path = dir.join("identity.seed");
    let read = || -> Result<NodeIdentity> {
        let fd: OwnedFd = open(
            &path,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let mut file = File::from(fd);
        let meta = file.metadata()?;
        if !meta.is_file() || meta.uid() != owner || meta.mode() & 0o077 != 0 || meta.len() != 32 {
            bail!("invalid identity file type, owner, permissions or length");
        }
        let mut seed = Zeroizing::new([0; 32]);
        file.read_exact(&mut *seed)?;
        Ok(NodeIdentity::from_seed(*seed)?)
    };
    if !allow_creation {
        return read();
    }
    match path.symlink_metadata() {
        Ok(_) => return read(),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(e.into()),
    }
    let id = NodeIdentity::generate()?;
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    tmp.write_all(&*Zeroizing::new(id.export_seed()))?;
    tmp.as_file().sync_all()?;
    match tmp.persist_noclobber(&path) {
        Ok(_) => {
            File::open(dir)?
                .sync_all()
                .context("sync identity directory")?;
            Ok(id)
        }
        Err(e) if e.error.kind() == std::io::ErrorKind::AlreadyExists => read(),
        Err(e) => Err(e.error.into()),
    }
}

#[cfg(windows)]
#[path = "cli_state_windows.rs"]
mod windows;
#[cfg(windows)]
pub use windows::identity;

#[cfg(not(any(unix, windows)))]
pub fn identity(_dir: &Path) -> Result<NodeIdentity> {
    bail!("persistent CLI identity needs a platform secure-storage adapter");
}

#[cfg(all(test, any(unix, windows)))]
mod tests {
    use super::*;
    #[cfg(target_os = "linux")]
    #[test]
    fn ip_client_requires_the_provisioned_identity_even_on_restart() {
        let dir = tempfile::tempdir().unwrap();
        let state = dir.path().join("device");
        assert!(existing_identity(&state).is_err());
        assert!(!state.exists());
        let id = identity(&state).unwrap().node_id();
        assert_eq!(existing_identity(&state).unwrap().node_id(), id);
        let path = state.join("identity.seed");
        let backup = dir.path().join("backup");
        std::fs::rename(&path, &backup).unwrap();
        assert!(existing_identity(&state).is_err());
        assert!(!path.exists());
        std::fs::rename(&backup, &path).unwrap();
        assert_eq!(existing_identity(&state).unwrap().node_id(), id);
    }

    #[test]
    fn concurrent_starts_share_one_persistent_key_and_corruption_is_an_error() {
        let dir = tempfile::tempdir().unwrap();
        let state = dir.path().join("node");
        let ids = std::thread::scope(|s| {
            let jobs: Vec<_> = (0..8)
                .map(|_| s.spawn(|| identity(&state).unwrap().node_id()))
                .collect();
            jobs.into_iter()
                .map(|j| j.join().unwrap())
                .collect::<Vec<_>>()
        });
        assert!(ids.iter().all(|id| id == &ids[0]));
        let filename = if cfg!(windows) {
            "identity.dpapi"
        } else {
            "identity.seed"
        };
        std::fs::write(state.join(filename), b"broken").unwrap();
        assert!(identity(&state).is_err());
    }
}
