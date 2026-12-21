# Fork maintenance

This document covers the Nexus backport fork's upstream synchronization and release automation. The user-facing
add-on documentation remains in [README.md](../README.md) and the rest of this documentation folder.

## Release automation

`Sync Upstream Release` runs after pushes to `master`, polls upstream once per hour, and can be run manually from
the Actions tab; the GitHub cron trigger is best-effort. A manual run can be a dry run or can name one upstream tag.

The workflow has two isolated jobs. The read-only validation job merges each pending upstream release, verifies that the
Nexus backport still passes compilation, lint, tests and `kodi-addon-checker --branch nexus`, and reports the exact
validated tree. The write-capable publishing job recreates only those exact trees, compares their git tree hashes, then
pushes `master` and the matching tag atomically. The workflow starts the synchronizer with Python's isolated `-I` mode
so merged files in `scripts/` cannot shadow standard-library modules. It builds the zip from that fork tag using the
fork-controlled copy of `scripts/package.py` and publishes a release with the upstream title, notes and prerelease flag.
If the release content is already incorporated but the fork tag or release is missing, the workflow validates and
backfills the missing pieces; this also bootstraps the first release for the already-synced upstream baseline.

Upstream changes are applied as real merge commits preserving upstream parents, so the repository's ahead/behind
relationship with upstream remains meaningful. Immediately after merging, `.github/workflows`, `.gitea`, `README.md`,
`docs/FORK.md`, `scripts/package.py`, `scripts/patch_release.py`, `scripts/sync_upstream_release.py`, and the fork-owned
packaging and release-automation tests are reset to the fork version: upstream changes to those files remain in the
upstream side of the history but are not adopted in the final tree. When upstream changes them, synchronization emits
a workflow warning and records the paths in the merge commit and GitHub release notes for manual backport review. Each
merge commit also records an `Upstream-Commit:` trailer for human traceability.

Because upstream workflow-writing commits become reachable from this fork, pushing a release that contains such commits
requires a workflow-capable token. The workflow uses the optional `UPSTREAM_SYNC_TOKEN` repository secret when present
and otherwise falls back to the built-in `GITHUB_TOKEN` (which works only for release histories that do not write
workflow files). For a classic PAT, grant `repo` and `workflow`. For a fine-grained PAT limited to this repository,
grant Contents read/write and Workflows write. Store it as a repository Actions secret named `UPSTREAM_SYNC_TOKEN`.

A merge conflict outside those fork-controlled paths, version mismatch or validation failure aborts before anything is
pushed or published, leaving the conflict for manual resolution. Controlled-path conflicts resolve in the fork's favor.
When resolving a release manually, complete it as a real git merge so the upstream release commit is a parent of the
resolution commit; do not squash it. Keeping the `Upstream-Commit: <upstream sha>` trailer is recommended for
traceability, but the trailer alone is not sufficient because future merges need the true upstream ancestry.

A failure after a successful push is recoverable: the next run validates the fork tag before reusing it and creates or
repairs the missing release asset, including completing a draft release left by an interrupted upload. Asset names are
compared in the normalized form GitHub stores after upload, since GitHub rewrites characters such as `~` to `.`. If
one release in a batch fails validation, earlier releases validated in the same run are still published while the
workflow itself fails, so the bad release remains visible for manual attention without blocking the good earlier releases.

### Intermediate patch releases

`Patch Release` runs after pushes to `master`. When the tree contains user changes past the latest release tag, it
increments a fork-only `+cpN` suffix (for example `8.0.0~beta17+cp1`). When a manual upstream conflict-resolution
merge has not been tagged yet, patch release skips that transient state: upstream synchronization runs on the same push
and owns bootstrapping the upstream base tag. Like upstream synchronization, it separates
validation and publication: a read-only job validates the tree with compilation, lint and unit tests and reports its
exact git tree hash, then a write-capable job recreates only that version bump, compares the tree hash, commits it, pushes `master` and the git-safe tag
atomically, packages the exact tree and publishes a GitHub release. `+cpN` sorts after the upstream version it patches
and before the next upstream version; the counter resets after each upstream sync. The generated release notes list
merged pull-request titles since the previous patch or upstream release and then include the corresponding upstream
release notes. Kodi's `<news>` metadata is intentionally not rewritten for these fork-only notes.

The network-dependent add-on checker is not repeated here because pull-request CI already runs it for user
patches, and its Kodi repository dependency lookup has no network timeout.

The release commit is exactly the commit tagged for that version, and automation pushes do not recursively trigger
another patch release. If a run fails after pushing, rerunning the workflow repairs the missing GitHub release or asset
without incrementing the suffix; if another merge superseded that patch first, publication completes the interrupted
patch before creating its successor so neither the release nor its changelog entry is stranded. If a run fails before
pushing, later user commits can be batched into the same pending patch number.

Operational caveats:

- GitHub scheduled workflows are best-effort polling, not instant webhook delivery. GitHub may delay or drop scheduled
  runs, disable them after prolonged repository inactivity, or silently stop dispatching them; changing the cron value
  re-registers a stopped schedule. Use the manual Actions run if an immediate sync is needed.
- The workflow pushes directly to `master`; branch protection that blocks the GitHub Actions bot or the
  `UPSTREAM_SYNC_TOKEN` owner must be adjusted or the workflow will fail without publishing.
- Pushes made with automation tokens do not necessarily trigger the separate CI workflow, so validation is
  deliberately performed inside the sync workflow before anything is pushed.
- Validation is static and unit-test validation, not a fresh Kodi 20 runtime playback test for every upstream release.
