# 0032: The release App's merge of the version PR runs the release

This record replaces the "owner-only writer jobs" clause that [decision 0031](0031-release-tag-handoff.md) kept from [decision 0016](0016-trusted-release-boundary.md). It is for anyone changing who may start the Release workflow's writer jobs or which token creates release tags.

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

With repository variable `RELEASE_AUTO_MERGE` set, the release App arms auto-merge on the version PR, so the merge push to `main` is made by `mikejhill-release[bot]`, not the owner. The writer and target jobs accepted only the owner, so the 0.12.1 merge published nothing.

A "Release tag creation" ruleset now lets only the release App create `v*` tags. Release Please tagged with `GITHUB_TOKEN`, which that ruleset refuses.

## Decision

- **A push to `main` runs the writer when the owner or the release App made it**, as both actor and triggering actor. Pushes to `main` arrive only through merged pull requests, and the App merges only a version PR it opened and verified.
- **TestPyPI dry runs stay the owner's,** from `workflow_dispatch` only.
- **The release App creates the tag.** Every write in the writer job uses the App token, and the job's `GITHUB_TOKEN` is read-only.
- The repository's Actions policy must allow the release App to start workflows; otherwise GitHub refuses the run at startup ("Actor is not allowed to trigger Actions workflows").
- Every other check from decisions 0016 and 0031 remains.

## Consequences

- A released version PR publishes without the owner's push.
- If the App lacks a permission GitHub needs to tag an older commit (for example after a workflow change landed on `main`), the tag step fails closed; recover by granting the App the missing permission for that run or by shipping the next patch release.
