//! Protect the local CLI seed using the current Windows user's DPAPI profile.
use std::fs::File;
use std::io::{Error, ErrorKind, Read, Write};
use std::path::Path;
use std::ptr::{null, null_mut};

use anyhow::{ensure, Context, Result};
use keystone_proto::identity::NodeIdentity;
use windows_sys::Win32::Foundation::LocalFree;
use windows_sys::Win32::Security::Cryptography::{
    CryptProtectData, CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
};
use zeroize::{Zeroize, Zeroizing};

const MAX_BLOB: usize = 4096;

fn dpapi(input: &mut [u8], protect: bool) -> Result<Zeroizing<Vec<u8>>> {
    let source = CRYPT_INTEGER_BLOB {
        cbData: input.len().try_into()?,
        pbData: input.as_mut_ptr(),
    };
    let mut result = CRYPT_INTEGER_BLOB::default();
    // DPAPI reads 'source' for the duration of this call and allocates its output
    // with LocalAlloc. NULL optional arguments select the non-interactive user scope.
    let ok = unsafe {
        if protect {
            CryptProtectData(
                &source,
                null(),
                null(),
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut result,
            )
        } else {
            CryptUnprotectData(
                &source,
                null_mut(),
                null(),
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut result,
            )
        }
    };
    if ok == 0 {
        return Err(Error::last_os_error()).context("Windows DPAPI failed");
    }
    ensure!(!result.pbData.is_null(), "DPAPI returned no data");
    // A successful call grants exclusive access to cbData initialized bytes.
    // Copy the result into zeroizing storage and erase the OS copy before releasing it.
    let bytes = unsafe { std::slice::from_raw_parts_mut(result.pbData, result.cbData as usize) };
    let value = Zeroizing::new(bytes.to_vec());
    bytes.zeroize();
    unsafe {
        LocalFree(result.pbData.cast());
    }
    ensure!(value.len() <= MAX_BLOB, "unexpected DPAPI output size");
    Ok(value)
}

fn load(file: File) -> Result<NodeIdentity> {
    let mut encrypted = Vec::new();
    file.take((MAX_BLOB + 1) as u64)
        .read_to_end(&mut encrypted)?;
    ensure!(
        !encrypted.is_empty() && encrypted.len() <= MAX_BLOB,
        "invalid DPAPI identity file"
    );
    let seed = dpapi(&mut encrypted, false)?;
    let seed: &[u8; 32] = seed
        .as_slice()
        .try_into()
        .context("invalid identity seed length")?;
    Ok(NodeIdentity::from_seed(*seed)?)
}

pub fn identity(dir: &Path) -> Result<NodeIdentity> {
    std::fs::create_dir_all(dir)?;
    let path = dir.join("identity.dpapi");
    match File::open(&path) {
        Ok(file) => return load(file),
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    let identity = NodeIdentity::generate()?;
    let mut seed = Zeroizing::new(identity.export_seed());
    let encrypted = dpapi(&mut *seed, true)?;
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    tmp.write_all(&encrypted)?;
    tmp.as_file().sync_all()?;
    match tmp.persist_noclobber(&path) {
        Ok(_) => Ok(identity),
        Err(error) if error.error.kind() == ErrorKind::AlreadyExists => load(File::open(path)?),
        Err(error) => Err(error.error.into()),
    }
}
