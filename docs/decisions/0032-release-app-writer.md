# 0032: The release App's merge of the version PR runs the release

This record replaces the "owner-only writer jobs" clause that [decision 0031](0031-release-tag-handoff.md) kept from [decision 0016](0016-trusted-release-boundary.md). It is for anyone changing who may start the Release workflow's writer jobs or which token creates release tags.

- **Status:** Superseded by [decision 0033](0033-tag-triggered-release.md)
- **Date:** 2026-12-09

## Context

With repository variable `RELEASE_AUTO_MERGE` set, the release App arms auto-merge on the version PR, so the merge push to `main` is made by `mikejhill-release[bot]`, not the owner. The 0.12.1 merge published nothing, for two separate reasons:

1. The repository Actions policy `Owner only privileged Actions` allows only the owner to start `release.yml`, so GitHub refused the run at startup ("Actor is not allowed to trigger Actions workflows") with no jobs.
2. Had it started, the writer and target jobs accepted only the owner as actor, so they would have been skipped.

A "Release tag creation" ruleset now lets only the release App create `v*` tags. Release Please tagged with `GITHUB_TOKEN`, which that ruleset refuses.

## Decision

- **A push to `main` runs the writer when the owner or the release App made it**, as both actor and triggering actor. Pushes to `main` arrive only through merged pull requests, and the App merges only a version PR it opened and verified.
- **TestPyPI dry runs stay the owner's,** from `workflow_dispatch` only.
- **The release App creates the tag.** Every write in the writer job uses the App token, and the job's `GITHUB_TOKEN` is read-only.
- **The Actions policy for `release.yml` allows the owner, the release App, and the GitHub Actions bot.** The App starts its merge's run; the Actions bot starts hand-off tag runs, which decision 0031 already accepts in the jobs. The workflow change alone does not start a run.
- Every other check from decisions 0016 and 0031 remains.

## Consequences

- A released version PR publishes without the owner's push.
- If GitHub refuses the App a tag (for example on a commit older than a workflow change on `main`), the tag step fails closed and the next version PR does not open. The owner recovers by tagging with their own token under a temporary ruleset bypass, then dispatching the tag run; see the Recovery table in the [release guide](../guides/releasing.md).
- The fix is confirmed only when an App-made push to `main` starts the Release run and its writer job.
