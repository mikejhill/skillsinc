# 0034: Run Release Please through the shared reusable workflow

This record supersedes the parts of [decision 0033](0033-tag-triggered-release.md) that describe how the `main` push run executes Release Please. The tag-triggered build and publish are unchanged. It is for anyone changing how release PRs and tags are written.

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

The owner's repositories each carried their own copy of the Release Please job: App token, current-main check, release PR update, and auto-merge. The copies drifted. This repository also ran release-please as an exact-version npm CLI from `.github/release-tools`, because its Actions policy admitted no third-party action for it. That lockfile needed its own Dependabot updates, an `npm audit` job in the **Security** check, a gate script with tests, and dated exceptions for advisories with no safe upgrade, all for a tool that only runs in the `main` push run.

## Decision

- **Release Please runs through the owner's shared reusable workflow.** The `release-please` job in `release.yml` calls `mikejhill/workflows/.github/workflows/release-please.yml`, pinned by commit SHA. The shared workflow requires the push to be the tip of `main`, checks the Release Please config, mints the release App token from the `main` environment, judges every open release PR before writing, runs `googleapis/release-please-action`, brings the reported release PR up to date, and arms auto-merge only for the head it validated.
- **The key is passed by name.** The caller passes `RELEASE_APP_PRIVATE_KEY` explicitly, never `secrets: inherit`, and grants `GITHUB_TOKEN` only `contents: read` and `pull-requests: read`.
- **`tag-run: false`.** Releases here are published, not drafts; the App's tag push starts the tag run as decision 0033 describes. Superseded by [decision 0036](0036-draft-releases.md): releases are drafts until the tag run publishes them.
- **The release-tool lock is removed.** `.github/release-tools`, its Dependabot entry, the `release-tool-audit` job, `scripts/npm_audit_gate.cjs`, and its tests go. The action's own dependencies are bundled and versioned upstream; Dependabot updates the shared workflow's pin.
- **The Actions policy allows all actions and requires full-length commit SHA pins.** This replaces the repository's allowlist, matching the owner's other repositories.

## Consequences

- One implementation to review and fix across the owner's repositories; this repository picks up a fix by moving its pin.
- This repository no longer audits Release Please's npm dependency graph. Trust moves to the pinned action and shared workflow commits.
- Tagging a merged version PR by hand uses `npx release-please` at a pinned version on the owner's machine.
