# 0043: A release waits for main's CI run instead of repeating it

This record supersedes the "then runs CI" part of [decision 0033](0033-tag-triggered-release.md). It is for anyone changing `ci.yml`'s triggers or how the Release workflow decides that a commit is tested.

- **Status:** Accepted
- **Date:** 2026-12-31

## Context

Merging a release PR ran the full CI workflow twice on the same commit: once for the push to `main`, once inside the tag run. The second run found nothing the first could not, delayed the release, and gave a flaky test a second chance to stop it. Skipping CI on the tag altogether would publish a commit whose `main` run failed.

## Decision

- **The tag run waits for CI on `main`.** The shared `require-ci.yml` workflow (`mikejhill/workflows`) finds the `ci.yml` run on exactly the tagged commit and waits for it. The build starts only if that run passed. A failed, cancelled, or missing run stops the release.
- **Only complete runs count.** A push run on `main` counts, or a manual run on `main` or the tag. The release PR's own run never does: it tested a different commit.
- **CI runs in full on every push to `main`.** The `paths-ignore` filter is gone and each push has its own concurrency group, so every commit that can be tagged has a result.

## Consequences

- One full CI run fewer per release.
- A documentation-only push to `main` now runs CI.
- Recovering from a flaky failure means re-running CI's failed jobs, then the release's.
