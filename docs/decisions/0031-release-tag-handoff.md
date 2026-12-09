# 0031: Build each release from its tag, handing older tags to a tag run

This record replaces the same-commit and original-run rules in [decision 0016](0016-trusted-release-boundary.md). It is for anyone changing how the Release workflow picks the commit it tests, builds, attests, and publishes.

- **Status:** Superseded by [decision 0033](0033-tag-triggered-release.md)
- **Date:** 2026-12-09

## Context

Decision 0016 required the release tag, the workflow run, CI, and the build to name one commit, and told the owner to retry an unpublished older tag from its original run.

The Release workflow runs in one concurrency group with `cancel-in-progress: false`. GitHub keeps one pending run per group and cancels an older pending one. When the release PR merges (push A) and another push (B) lands while an earlier run is still going, the run for A is cancelled while pending, and the run for B tags merge A. The tag then names A while the run's commit is B, so the same-commit check fails and nothing is published. Retrying A's run is impossible, because it never started, and re-running B fails the same way. The release stays tagged and unpublished until someone intervenes. Auto-merging the release PR makes the race more likely, because the merge lands whenever checks finish.

Provenance attestations name the run's workflow ref and commit, so a run on B cannot honestly attest a build of A.

## Decision

- **The build target is the tag's commit.** A push run on `main` still runs Release Please, tags a merged version PR, and opens the next one. It reads the version from the manifest, finds that release, and resolves its tag's commit. When the release lacks either distribution and the tag names this run's commit, the run builds, tests, attests, attaches, and publishes it as before.
- **Hand off when the tag names another commit.** When the tag is an ancestor of `main` but not this run's commit, the run dispatches `release.yml` on the tag ref (`createWorkflowDispatch`, `ref: vX.Y.Z`) and marks itself `handoff`, so its CI, build, and publish jobs are skipped. Only the target job gets `actions: write`.
- **Tag runs rebuild one release.** A run on `refs/tags/v*` is accepted only from `workflow_dispatch`, by the owner or by this workflow's hand-off (`github-actions[bot]`, which is how GitHub reports a `GITHUB_TOKEN` dispatch), as both actor and triggering actor. It requires a SemVer tag, a GitHub release for it, the tag's commit to be the run's commit and an ancestor of `main`, and the tagged manifest to name that version. CI, the build, attestation, and publication all use that commit, and the run's provenance names the tag. TestPyPI dry runs stay on `main`.
- **Tag runs have their own concurrency group** (`release-vX.Y.Z`), so a hand-off never waits behind, or cancels, the `main` queue.
- **A rebuild never replaces an attached file.** Distributions are attached before they are published: a file with the same name and digest is skipped, a missing one is uploaded, and a different digest fails the run before PyPI. The PyPI publish keeps `skip-existing`.
- **The release App alone owns version PRs.** Release Please opens them only with the App token, so the GitHub Actions bot is no longer an accepted owner.
- Every other check from decision 0016 remains: owner-only writer jobs on unchanged `main` (now also the release App's merge, see [decision 0032](0032-release-app-writer.md)), the exact four-file version-only diff, file modes, the single parent, the integrity-locked release tool, and one build artifact per run consumed by its publishers.

Rejected alternatives:

- Keep the same-commit rule and ask the owner to retry: there is no original run to retry after the race.
- Build the tagged commit inside the run for B: the attestation would name B's workflow and commit for files built from A.
- Dispatch from `main` with the tag as an input: the run's ref and provenance would still name `main`.

## Consequences

- A release merged during a busy push queue is published by a tag run a minute later instead of failing.
- Recovery is one command: `gh workflow run release.yml --ref vX.Y.Z`. Every push to `main` while the current release lacks a distribution hands it off again, so a deterministic failure repeats until a patch release ships.
- Tags created before this change carry the old workflow and cannot be rebuilt by a tag run.
- The `pypi` and `testpypi` environments must allow `tag:v*` as well as `main`. The `main` environment, which holds the App key, stays limited to `main`; tag runs never read it.
- A dispatched run loads the workflow from the tag, so its checks are only as trustworthy as whoever can create `v*` tags. Tag creation is limited to accounts with write access; restricting it further to the release App also requires tagging with the App token instead of `GITHUB_TOKEN`.
- A tag run accepts `github-actions[bot]` as actor. Any workflow in this repository with `actions: write` could start one, but it can only rebuild an existing release from its immutable tag, and published files are never replaced.
