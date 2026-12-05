# Verification and artifact provenance

A committed effect survives worker loss before acknowledgement.

Use a fresh checkout. Run `bash scripts/verify.sh core` followed by `bash scripts/verify.sh integration` in the same checkout. Exact lane commands and tool dependencies are in [the runner](../scripts/verify.sh). Run Python package installs inside an isolated environment.

Pull requests use read-only repository access. Checkout discards credentials. Actions use upstream commit pins. No application secrets or cache writes are configured. The security workflow scans all Git blobs reachable from HEAD for selected credential formats and queries OSV using public package names and exact versions. Its CycloneDX inventory covers locked application and selected build/test packages. OS images, compiler internals, and GitHub runner software have a separate trust boundary. License metadata is informational. Review unasserted terms, source provenance and media rights before distribution.

For a private build artifact, dispatch the release workflow on a protected vMAJOR.MINOR.PATCH tag. Configure required reviewers and prevent self-review in the release-review environment. The workflow rechecks this run’s approval record, includes a source commit, hashes, advisory and inventory records, and retains the private build for seven days. The configuration has no package-publishing or deployment step. A maintainer can revert the CI commit to restore the previous workflows. Protect workflow files and scripts through required review before enabling the release lane.

The release workflow also requires a private repository. Its approval lookup is fail-closed if the platform cannot provide the record. Configure the GitHub-hosted private advisory channel and native secret scanning where your account supports them. These settings require repository administration.

Hosted integration requires Docker for Testcontainers and Compose. Maven Central supplies the declared runtime, test and build tooling; the Maven BOM includes test scope. The three delivery images have immutable registry digests.
