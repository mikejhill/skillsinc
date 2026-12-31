# 0033: Build and publish each release from its own tag push

This record supersedes [decision 0016](0016-trusted-release-boundary.md), [decision 0031](0031-release-tag-handoff.md), and [decision 0032](0032-release-app-writer.md). It is for anyone changing how the Release workflow decides what to build and who may start it.

- **Status:** Accepted; partly superseded by [decision 0034](0034-shared-release-please-workflow.md) (how Release Please runs) and [decision 0043](0043-release-waits-for-main-ci.md) (how a tag run knows the commit is tested)
- **Date:** 2026-12-09

## Context

The release App now creates every `v*` tag: a ruleset lets only the App create them, and another blocks moving or deleting them. A tag the App creates starts workflows, unlike one created with `GITHUB_TOKEN`.

Decisions 0016 and 0031 built the release inside the `main` push run. When another push landed first, that run was on a different commit than the tag, so it handed off to a run dispatched on the tag with `GITHUB_TOKEN`. That added `github-actions[bot]` as a second identity the Actions policy had to admit, and about 230 lines of release-boundary script with its own tests: actor allowlists, a four-file version-only diff check on the release PR, and the target and hand-off logic.

## Decision

- **The tag push starts the release.** `release.yml` also runs on `push` of `v*` tags. A `main` push run only runs Release Please as the App: it tags a merged release PR and opens or updates the next one, and optionally arms auto-merge. It never builds.
- **A tag run builds exactly its tag.** Its ref and commit are the tag's. It checks that the tag is a SemVer tag on `main` whose manifest names the same version, then runs CI, builds once, attests, attaches, and publishes to PyPI. Recovery is a dispatch on the tag, which is the same run.
- **One release identity.** The App starts both runs, so the Actions policy for `release.yml` admits only the owner and the App.
- **Only the App writes the release branch.** With auto-merge, a ruleset restricts updates to the release branch to the App, so the PR that merges is the one Release Please wrote.
- **The release-boundary script is removed.** The rulesets, the protected `main`, the release PR's required checks, the Actions policy, and the tag check above cover what it enforced. The release PR's content is no longer diff-checked: only the App writes its branch.
- **Release checks stay inline.** The tag, ancestry, manifest, current-main, and single-App-commit checks are a few lines of shell in `release.yml`, not a tested script.
- **The `pypi` environment allows only `v*` tags.** The TestPyPI dry run from `main` is dropped.

## Consequences

- No hand-off, no `github-actions[bot]`, and no `actions: write` in the release workflow.
- A tag run loads `release.yml` from the tagged commit, so the tag rulesets, not the workflow's own tag check, are what keep a tag run to a tag the App created. The tag check catches mistakes.
- Release builds no longer share the `main` queue, so a burst of pushes cannot delay or redirect a release.
