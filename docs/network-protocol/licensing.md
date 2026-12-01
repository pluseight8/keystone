# KNP licensing and provenance

Copyright 2026 Keystone copyright holders.

Keystone-owned prose and diagrams in this directory are licensed under Creative Commons Attribution 4.0 International. The attribution is “Keystone Network Protocol documentation, Keystone copyright holders.” External quotations, cited material and trademarks retain the rights of their respective holders. [CC BY 4.0 legal code](https://creativecommons.org/licenses/by/4.0/legalcode)

## License by component

| Component | Current grant | Scope |
| --- | --- | --- |
| Keystone-owned KNP code, reference clients, platform adapters, build scripts and test harnesses | `Apache-2.0 OR MIT` | `net/` code and the KNP workflow. This includes the Android service, Kotlin and JNI client code, Linux adapters, Apple extension and Windows broker sources under `net/`. |
| Existing Keystone product code | Keystone Source-Available License | The application packages and other Keystone materials covered by the root license. A package that uses KNP retains the license covering its own source. |
| KNP specification | CC BY 4.0 | Keystone-owned prose and diagrams in this directory. |
| Canonical test vectors | CC0 1.0 | Bytes and data in `net/conformance/v1.json`. The generator and checker use the KNP code grant. |
| Third-party components | Their respective terms | Identify material and notices from actual build and distribution inputs. Cargo metadata alone is an inventory. |

The scope reflects the rights indicated by the checked-out material. The KNP files were untracked in the base checkout and build independently from the existing product packages. The root carve-out governs a mixed checkout. The main Cargo workspace and the separate Android native and fuzz crates carry matching SPDX expressions. [Code grant](../../net/LICENSE.md) · [Existing product terms](../../LICENSE.md) · [Contributor agreement](../../CONTRIBUTING.md)

Target-filtered Cargo metadata recorded 139 third-party package entries for Linux x86_64, 138 for Windows x86_64 GNU, 148 for Android arm64 and 149 for Android x86_64. This is a package inventory, including builder and workspace resolution dependencies. Cargo metadata found permissive expressions with specific additional clauses, including ring's `Apache-2.0 AND ISC` and unicode-ident's `(MIT OR Apache-2.0) AND Unicode-3.0`. Use the union of applicable license texts and notices across actual linked or bundled components. Android also incorporates Kotlin standard library. The Windows worker and broker are Keystone code. Distributing the real Wintun runtime separately requires following the driver publisher's terms. Apple provisioning and SDK access follow Apple's applicable terms. The test tools Chromium, curl, TAYGA, aioquic and platform emulators are external tools. They are outside the protocol source grant. [Pinned Rust dependencies](../../net/Cargo.lock) · [Android packages](../../net/platforms/android/native/Cargo.lock) · [Wintun publisher](https://www.wintun.net/)

```sh
cargo metadata --locked --format-version 1 --manifest-path net/Cargo.toml --filter-platform x86_64-unknown-linux-gnu
cargo metadata --locked --format-version 1 --manifest-path net/platforms/android/native/Cargo.toml --filter-platform aarch64-linux-android
```

Apache-2.0 section 3 grants a defined patent license from contributors for covered contributions. CC0 and CC BY do not establish an industry-wide patent commitment. A separate royalty-free promise on essential claims for independent reimplementations requires an actual commitment from each relevant rights holder. Protocol conformance is available for independent code without access to proprietary product objects. The checked-in grant creates no public release, platform signing or independent conformity certification. [Apache-2.0 section 3](https://www.apache.org/licenses/LICENSE-2.0#patent) · [Conformance fixtures](../../net/conformance/v1.json)


## Permissive choice and a proposed reciprocal alternative

`Apache-2.0 OR MIT` gives each recipient a choice. Recipients can distribute proprietary changes under either option while meeting its notice conditions. Neither requires distribution of modified source. Apache-2.0 adds its covered patent grant and notice requirements under sections 3 and 4. [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) · [MIT](https://opensource.org/license/mit)

If the project requires source availability for distributed modifications, adopt `MPL-2.0` for explicitly identified future code files after confirming the necessary contribution rights. Mark those files and their package metadata consistently. Ship the covered source for binaries or clearly tell recipients how to obtain it. Maintain a release inventory that checks dependency notices and any store or installer terms. MPL section 3 applies reciprocity to covered files and permits separate files in a larger work under other terms. Adding MPL as a third `OR` choice beside Apache-2.0 and MIT would leave recipients free to use a permissive option for that material. [MPL 2.0 §§3.1–3.3](https://www.mozilla.org/en-US/MPL/2.0/#distribution) · [Mozilla FAQ](https://www.mozilla.org/en-US/MPL/2.0/FAQ/)

`GPL-3.0-only` is a broader alternative when reciprocity is meant to cover a distributed combined program. Check all combined dependencies, distribution channels and any additional conditions before choosing it. Apache-2.0 code is compatible with GPLv3 according to the GNU license list. GPLv2-only has different compatibility limits. Separate components and independently implemented clients require their own provenance analysis. The MPL proposal addresses distributed modifications. Network service use would require a separately evaluated policy such as AGPLv3 section 13. [GNU GPLv3](https://www.gnu.org/licenses/gpl-3.0.en.html) · [GNU compatibility list](https://www.gnu.org/licenses/license-list.en.html#apache2) · [GNU AGPLv3](https://www.gnu.org/licenses/agpl-3.0.en.html)

The proposal applies prospectively to code for which the project can obtain the necessary rights. Recipients keep permissions already granted for earlier copies and may continue making derivatives under those permissions. An independent compatible implementation does not acquire the reference code's file license solely by following the specification or passing its tests. Reusing implementation source invokes that source's terms. External patent and trademark rights remain separate. This proposal has no effect on existing grants.
