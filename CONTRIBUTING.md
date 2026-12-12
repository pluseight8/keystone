# Contributing to Keystone Network Protocol

Start with the [KNP specification](docs/network-protocol/specification.md), [threat model](docs/network-protocol/threat-model.md) and [governance proposal](docs/network-protocol/governance.md). Use the [Idea / Feature Request form](https://github.com/pluseight8/keystone/issues/new?template=idea.yml) to describe a problem and the behavior you want. Before submitting a contribution, read the [Contributor Assignment Agreement](#contributor-assignment-agreement).

**Report suspected vulnerabilities [privately](https://github.com/pluseight8/keystone/security/advisories/new).** Include the affected commit, platform and a minimal redacted description. If the private channel is unavailable, ask for a private contact without posting details.

## Prepare a change

- Keep each change focused. Include a regression test and update the affected protocol or platform guide. Explain new dependencies and update the relevant Cargo lockfile.
- For a wire change, describe how older peers behave. Document versioning or authenticated feature negotiation, preserve existing [conformance vectors](net/conformance/v1.json) and add examples of accepted and rejected inputs.
- Explain changes to peer trust, permissions, routing, DNS, resource limits or consent to relay traffic or operate an exit. Cover failure and recovery. Document migration and rollback for persistent state.

## Run the checks

From the repository root, use Rust 1.99.1 and Node.js. The independent wire checker uses Node built-ins.

```sh
rustup toolchain install 1.99.1 --profile minimal --component rustfmt,clippy
export RUSTUP_TOOLCHAIN=1.99.1
for manifest in net/Cargo.toml net/platforms/android/native/Cargo.toml net/fuzz/Cargo.toml; do
    cargo fmt --manifest-path "$manifest" --all -- --check
done
cargo clippy --locked --manifest-path net/Cargo.toml --workspace --all-targets
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
```

See the [Network protocol workflow](.github/workflows/network-protocol.yml) for optional feature tests, dependency checks and platform jobs. For Linux development, see the [Bazzite setup](docs/network-protocol/bazzite-stage-eight.md).

Use disposable identities and isolated networks for packet tests. Use only devices and networks you have permission to test. Record which checks ran in a simulator, container, VM, emulator or on physical hardware. Verify routing, permissions and recovery on the target device before claiming device support.

## Submit a pull request

Use the [pull request template](.github/pull_request_template.md). Include the full commit SHA, exact commands, test topology, aggregate results, CI status and untested cases. Keep keys, tokens, private profiles, live addresses, device IDs, raw logs and captures out of commits and public reports.

Before pushing, inspect the outgoing commits and scan them with [Gitleaks](net/gitleaks.toml). Fetch the destination branch first and substitute it for `origin/main` when needed.

```sh
gitleaks git --config net/gitleaks.toml --log-opts='origin/main..HEAD' --redact .
```

Review the [distribution assessment](docs/network-protocol/censorship-and-legal.md#publication-of-the-stage-three-materials) before publishing protocol materials.

## License scope and contributor assignment

The [KNP licensing record](docs/network-protocol/licensing.md) specifies the grants for each component. Keystone-owned [protocol code](net/LICENSE.md) and the protocol workflow use `Apache-2.0 OR MIT`. Keystone-owned prose and diagrams in `docs/network-protocol/` use CC BY 4.0. The canonical data in `net/conformance/v1.json` uses CC0 1.0. See the [root license](LICENSE.md) for its scope and the protocol carve-out. Third-party terms and notices still apply.

### Contributor Assignment Agreement

The following terms apply to every pull request, patch, commit, document, design, test, asset, or other copyrightable material you intentionally submit for inclusion in Keystone (the **“Contribution”**). Merely opening an issue or describing an uncopyrightable idea is not a Contribution under these terms.

By submitting a Contribution, you represent and agree that:

1. you have read these terms, are legally able to agree to them, and own the Contribution or have sufficient written authority from its owner and your employer to submit and assign it;
2. to the maximum extent permitted by law, you hereby irrevocably assign to the current Keystone copyright holder(s) all worldwide right, title, and interest in the Contribution, including all transferable copyrights and all rights to reproduce, modify, create derivative works, distribute, publicly display or perform, sublicense, relicense, enforce, and commercialize it, for the full term of those rights and all renewals and extensions;
3. where an assignment is not legally effective, you grant the Keystone copyright holder(s) an exclusive, perpetual, irrevocable, worldwide, fully paid, royalty-free, transferable, sublicensable license to exercise those rights for any purpose and under any license, and you agree not to assert non-transferable moral or similar rights to the extent waiver/non-assertion is permitted;
4. the assignment is effective when you submit the Contribution through a pull request or another maintainer-approved channel and record assent using the pull-request template (including the checkbox and GitHub username as an electronic signature); and
5. you will identify third-party material and its license. You do not knowingly submit confidential information, patent-encumbered material without disclosure, or code that you lack authority to assign.

The assignment lets the project owner incorporate, modify, dual-license, relicense, and commercially distribute the Contribution. It does not promise that a Contribution will be accepted, and it does not retroactively change licenses validly granted for earlier Keystone releases. Corporate or high-value contributions may require a separately signed CLA/assignment before merge. Because assignment formalities and moral rights vary by jurisdiction, maintainers should have these terms reviewed by qualified counsel before relying on them.

If you do not agree, **do not submit code**. Use the Feature Request form to propose an idea without implementation.
