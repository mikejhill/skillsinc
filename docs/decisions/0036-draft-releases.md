# 0036: Release Please creates draft releases; the tag run publishes them

This record supersedes the `tag-run: false` bullet of [decision 0034](0034-shared-release-please-workflow.md). It is for anyone changing when a GitHub release becomes public.

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Release Please published each GitHub release as soon as it tagged it, before the tag run built anything. When the tag run could not start (an Actions actor policy refused the release App's runs), v0.12.3 and v0.13.0 stayed public with no files attached and never reached PyPI until someone dispatched them by hand. The owner's other repositories that publish artifacts already use draft releases.

## Decision

- **Draft releases.** `release-please-config.json` sets `draft: true` and `force-tag-creation: true`, so Release Please still creates the `vX.Y.Z` tag that starts the tag run, but the release stays a draft.
- **The tag run publishes the release last.** After attaching the distributions and publishing to PyPI, `publish-pypi` turns the draft into a published release. A failed tag run leaves only a draft, which only writers can see.
- **`tag-run` is left at its default (`true`).** The shared workflow then checks that the config keeps `draft` and `force-tag-creation` on.

## Consequences

- A release is public only with its files attached and its version on PyPI.
- Recovery is unchanged: dispatch the Release workflow on the tag. The publish step skips a release that is already public.
- If Release Please created the tag but no release, the tag run fails waiting for it; a later `main` push lets Release Please create the draft, then dispatch the Release workflow on the tag.
- Publishing an older draft after a newer release can make it GitHub's *Latest*; release in order.
