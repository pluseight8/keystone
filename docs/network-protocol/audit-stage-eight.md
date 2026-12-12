# Stage eight review packet

Independent review remains outstanding. Use the [prior boundary map](audit-stage-seven.md), [wire specification](specification.md), [journal](verification-stage-eight.md) and [private reporting channel](https://github.com/pluseight8/keystone/security/advisories/new). The KNP wire format and the policy of leaving periodic fresh session replacement disabled are unchanged. The source publication includes locally controlled experiments and aggregate data. It grants no operator approval or binary distribution clearance. Review [licensing](licensing.md) and [distribution scope](censorship-and-legal.md) before sharing builds.

| Boundary | What to reproduce |
|---|---|
| Session and parser | Run the confirmation-loss model, locked protocol tests, frozen vectors and all three CI dependency checks. Keep idle-key expiry, replay, clock rollback and update trust separate from throughput. |
| [Admission](transport-stage-eight.md) | Cancel a blocked sender, confirm FIFO order and inspect ownership through partial writes. Reproduce the ordered stream fallback and compare producer expiry with the default workload. Caller-owned waiting buffers remain outside the writer bound. |
| [Transit quotas](ledger-stage-eight.md) | Compare exact persistence with the optional Unix build, including an abrupt process exit, a failed directory sync and a reduced allowance. Check daily and monthly overcount separately. Repeat [shared-link tests](relay-budget-stage-eight.md) with the same seed and both clients. |
| [Linux installation](bazzite-stage-eight.md) | Verify the independently supplied archive digest and recorded worker revision. Exercise the private installer with a modified file, an existing menu item, and a missing menu link. Check that the local UI never grants a relay or exit role. Metered and uncertain cost must select Economy. |
| [VM services](linux-vm-stage-eight.md) | Compare lockdown at boot, restricted device access and worker capabilities across restart. Keep the network guard in a disconnected provisioned guest. |
| [Update cut](evidence/update-cut-stage-eight.json) | Replay the [offline Rust installer fixture](../../net/platforms/linux/vm_update_cut.py) with disposable signatures and an isolated disk copy. Check which executable runs after the stop and after a retry. The GNOME archive installer has a separate lifecycle. |
| [Android](../../net/platforms/android/README.md) | Compare certificate pins before copying the artifact. Verify unchanged device identity on the same-signer emulator upgrade. Test billing changes during an authenticated peer session. |
| FFI | Repeat the CI Linux ASan test, Windows broker attachment and pump shutdown checks, and Apple serial drain/restart test. Signed device lifetimes need independent native checks. |

To prepare an identifiable source-only copy, select the reviewed commit and use a new output directory. Review the exact published range and keep receipts, credentials, capture files, local paths and signing material outside the archive.

```sh
review=$(git rev-parse HEAD)
out=$(mktemp -d)
git archive --format=tar --prefix=keystone-audit/ "$review" \
  README.md LICENSE.md net docs/network-protocol .github/workflows/network-protocol.yml \
  | gzip -n > "$out/keystone-audit.tar.gz"
gzip -dc "$out/keystone-audit.tar.gz" | git get-tar-commit-id
sha256sum "$out/keystone-audit.tar.gz"
```
