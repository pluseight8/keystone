# KNP governance proposal

The specification and interoperability tests define KNP behavior. Repository maintainers currently decide what ships in the reference implementation. The following process is proposed for a shared protocol and for implementations maintained independently.

1. Open a protocol proposal describing the interoperability problem, trust boundaries, resource costs and deployment failure modes. Identify affected wire versions and the behavior of older peers before code review.
2. Record the decision in the specification. Changes to required validation, cryptographic interpretation, or wire encoding need a distinct interoperable version or an explicitly negotiated feature with authenticated negotiation. Local policy and implementation optimizations can ship separately when they preserve wire behavior.
3. Publish deterministic positive and negative vectors and an isolated interoperability fixture. Before declaring a new version stable, require independently reviewable implementations or interoperability proof from a separate implementation and document any gaps. Changes to golden vectors keep the previous version's fixtures available.
4. Record the maintainers who reviewed each change, the checks they relied on and the remaining limitations. Give implementers a public comment period for incompatible changes. Use private vulnerability reporting for unresolved security defects, then coordinate a public advisory with the affected maintainers.

Independent implementations can start from the wire specification, CC0 vectors and the independent JavaScript conformance check. An implementation needs to verify signatures, session transcripts, record authentication and failure behavior with another participant before claiming interoperability. Role consent, key storage, route capture and update installation also need their own platform review.

The reference source is offered under `Apache-2.0 OR MIT`. Recipients can distribute proprietary modifications subject to the selected license. The proposal does not add a license condition or an essential-patent commitment. Maintainers can evaluate prospective reciprocal licensing separately from protocol participation and previously granted rights. [Licensing and provenance](licensing.md) · [Specification](specification.md) · [Conformance fixtures](../../net/conformance/v1.json)

## Independent stewardship (proposed)

- Publish decision records with the proposal and version, dated comment period, reviewer affiliations, declared conflicts, compatibility evidence, objections and the rationale. Conflicted reviewers do not count as independent approval.
- Before claiming independently governed stable KNP, require at least two maintainers from independently controlled implementations or organizations to approve incompatible protocol changes. Repository ownership and reference-release signing are not substitutes for independent review. This gate has not yet been satisfied.
- Preserve earlier specifications and CC0 conformance fixtures and maintain an exportable proposal and decision index. Keep repository merge authority, copyright ownership and release-key policy distinct; this process does not amend existing contribution or license terms.
- Urgent security changes may use confidential coordinated review, followed by a redacted rationale when disclosure is safe.

## Private security reports

The repository accepts confidential GitHub vulnerability reports. Include the affected commit, platform, impact and the smallest redacted description that lets maintainers assess it. Keep raw traffic, credentials, device IDs and unrelated personal data out of reports. Maintainers can coordinate affected versions, mitigations and a reviewed public advisory in that private conversation. [Report a vulnerability](https://github.com/pluseight8/keystone/security/advisories/new)
