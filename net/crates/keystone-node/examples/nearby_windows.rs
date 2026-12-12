//! Private stdin/stdout companion of the Windows nearby button.
#[cfg(windows)]
#[path = "../src/cli_state_windows.rs"]
mod storage;

#[cfg(windows)]
fn run() -> anyhow::Result<()> {
    use anyhow::{ensure, Context};
    use keystone_node::node::nearby::Nearby;
    use std::{
        io::{stdin, stdout, IsTerminal, Read, Write},
        net::Ipv4Addr,
        path::{Component, PathBuf, Prefix},
        sync::mpsc,
        time::Duration,
    };

    // Only the foreground GUI supplies a local address and heartbeat. Never
    // read a key, state path or destination from the command line or the pipe.
    ensure!(!stdin().is_terminal() && !stdout().is_terminal());
    let mut address = [0; 5];
    stdin().read_exact(&mut address)?;
    let network = format!(
        "{}/{}",
        Ipv4Addr::new(address[0], address[1], address[2], address[3]),
        address[4]
    );
    let root = PathBuf::from(std::env::var_os("LOCALAPPDATA").context("missing local profile")?);
    ensure!(
        root.is_absolute()
            && matches!(root.components().next(),
        Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
    );
    let id = storage::identity(&root.join("Keystone").join("Nearby"))?;
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()?;
    let host = runtime.block_on(Nearby::start(id, &network))?;
    let (send, receive) = mpsc::sync_channel(0);
    std::thread::spawn(move || {
        let mut pulse = [0];
        let mut input = stdin().lock();
        while input.read_exact(&mut pulse).is_ok() && pulse == [1] && send.send(()).is_ok() {}
    });

    // An unresponsive, closed or disconnected UI stops participation.
    let mut output = stdout().lock();
    let result = (|| -> anyhow::Result<()> {
        while receive.recv_timeout(Duration::from_secs(5)).is_ok() {
            let count = runtime.block_on(host.neighbors())?;
            output.write_all(&[count.try_into()?])?;
            output.flush()?;
        }
        Ok(())
    })();
    runtime.block_on(host.shutdown());
    result
}

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    if run().is_ok() {
        std::process::ExitCode::SUCCESS
    } else {
        std::process::ExitCode::FAILURE
    }
}

#[cfg(not(windows))]
fn main() {
    eprintln!("This example requires the Windows nearby window.");
}
