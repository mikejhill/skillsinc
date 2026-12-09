# Releasing SkillSinc

Releases are automatic. Versions follow [SemVer](https://semver.org/) and are computed from [Conventional Commits](https://www.conventionalcommits.org/) on `main` by [release-please](https://github.com/googleapis/release-please).

The manifest sets `always-update` so the generated version branch is rebuilt on
the current `main` even when a CI-only change leaves its release notes unchanged.
The version-only diff and single-parent checks still run on every update.

## How a release happens

1. Pull requests are squash-merged into `main`; the PR title (checked by CI) becomes the commit message.
2. On every push to `main`, the **Release** workflow opens or updates a release pull request titled `chore: release X.Y.Z`. It bumps the version in `pyproject.toml`, `uv.lock`, and `.release-please-manifest.json`, and writes the release's `CHANGELOG.md` entry. The writer runs only for a push to `main` by the owner or by the release App (its auto-merge of the release PR), as the owner's release GitHub App, which also creates the `v*` tag (the "Release tag creation" ruleset admits only the App; see decision 0032); without the App the Release job fails before Release Please runs. It then verifies the PR owner (the release App's bot, resolved by its id), same-repository release branch, current base and single generated commit, and an exact four-file version-only diff. The App-opened PR starts **CI** and **Security** through its own PR events. The writer never approves held workflow runs or merges the PR.
3. Merging the release pull request tags `vX.Y.Z` and creates the GitHub release. If the tag names this run's commit, the same run continues; if another push ran first and the tag names an older commit, the run dispatches the workflow on the tag and stops, and that tag run continues ([decision 0031](../decisions/0031-release-tag-handoff.md)). The run that continues:
   - runs the full CI workflow against the tagged commit,
   - builds the sdist and wheel once, checks their metadata and that their version matches the tag, and smoke-tests the installed wheel,
   - creates build-provenance attestations,
   - attaches the distributions to the GitHub release, keeping any identical file already attached,
   - publishes to PyPI with trusted publishing (no API tokens; PEP 740 attestations included).

The `CHANGELOG.md` date is the day release-please last regenerated the release pull request, which happens only on a push to `main`. A release PR merged days later keeps the older date (0.6.0 is dated 2026-11-12 but was released 2026-11-19), and `CHANGELOG.md` is never edited by hand, so merge release PRs promptly; the GitHub release and PyPI show the real publication date.

While the version is below 1.0, breaking changes bump the minor version.

| Commit                        | Example                                 | Next version from 0.4.2 |
| ----------------------------- | --------------------------------------- | ----------------------- |
| `fix:` / `perf:`              | `fix: keep comments in mcp.json`        | 0.4.3                   |
| `feat:`                       | `feat: add a Cursor profile`            | 0.5.0                   |
| `feat!:` / `BREAKING CHANGE:` | `feat!: rename the routes table`        | 0.5.0 (1.0+ → major)    |
| others                        | `docs:`, `ci:`, `chore:`, `test:`, ...  | no release              |

`feat`, `fix`, `perf`, `revert`, and `docs` commits appear in the changelog; the other types are hidden. To force a specific version, merge a commit whose body has a `Release-As: 1.0.0` footer.

release-please runs as its exact-version npm CLI with every transitive package integrity-locked in `.github/release-tools/package-lock.json`. Installation disables package scripts. No personal access token is used.

Dependabot proposes weekly updates for that lock. The required **Security** check
audits its dependency graph without installing packages or running lifecycle scripts,
and fails on moderate or higher npm advisories. CodeQL and the Python dependency audit
remain separate checks.

## One-time setup

These need the repository owner; the workflows cannot do them.

1. **PyPI trusted publisher.** On [pypi.org](https://pypi.org/manage/account/publishing/), add a *pending publisher*: PyPI project name `skillsinc`, owner `mikejhill`, repository `skillsinc`, workflow `release.yml`, environment `pypi`. The `pypi` and `testpypi` environments allow deployments from `main` and from `v*` tags, so tag runs can publish.
2. **Release App.** Add this repository to the owner's release App installation. Confirm the `main` environment allows only the `main` branch, store the App's private key as environment secret `RELEASE_APP_PRIVATE_KEY` in it, and only then set repository variable `RELEASE_APP_CLIENT_ID`. The App is required: the workflow declares `RELEASE_IDENTITY: app`, so a missing variable or key fails the token step and Release Please does not run. There is no `GITHUB_TOKEN` fallback. The repository's Actions policy for `release.yml` (`Owner only privileged Actions`) must allow the owner, the release App, and the GitHub Actions bot, or GitHub refuses the run at startup ("Actor is not allowed to trigger Actions workflows"). The App starts the run its merge triggers; the Actions bot starts the tag run a hand-off dispatches with `GITHUB_TOKEN`. The jobs still check actors: main runs write only for the owner or the App, and a tag run started by the Actions bot can only rebuild an existing release from its tag.
3. **Optional: TestPyPI dry run.** Add the same pending publisher on [test.pypi.org](https://test.pypi.org/manage/account/publishing/) with environment `testpypi`, then run **Actions → Release → Run workflow** with *testpypi* checked to publish the current `main` there.
4. **Optional: release approval.** Add a required reviewer to the `pypi` environment (created by the first run) so publishing waits for an approval.

The `Protected main` ruleset needs no bypass: release-please changes `main` only through its pull request, and the `Immutable version tags` ruleset allows creating new tags.

## Before merging a release pull request

- Check the generated changelog entry reads well; edit the pull request titles (not the changelog) if it does not, then re-run the Release workflow on `main`.
- The **CI** and **Security** checks on the release pull request must be green.

## Commit and artifact boundary

The build target is the release tag's commit, which must be an ancestor of `main`. A push run builds only when the tag names its own commit; otherwise it hands off to a run dispatched on the tag, so the run's workflow ref and commit, and therefore the provenance, are the tag's. A tag run is accepted only from a dispatch by the owner or by this workflow, for a SemVer tag with a GitHub release, whose tagged manifest names the same version. Reusable CI checks out that immutable SHA, the distribution build checks out the same SHA and verifies it, and publishers consume the artifact ID from that build in the same run. Existing PyPI and TestPyPI environment approval settings remain in force.

The workflow fails closed if the generated version PR contains source, workflow, dependency, rename, executable or symlink changes. Review unexpected generator changes before updating the validator. Release PR checks have the ordinary CI permissions; the native CodeQL upload retains its existing narrow permission and analysis mode. With repository variable `RELEASE_AUTO_MERGE` set to `true`, the release App arms auto-merge on the release PR, so it merges once its required checks pass.

## Recovery

| Failure | Action |
| --- | --- |
| Tagged, but CI, the build, or attaching failed for a transient reason | `gh workflow run release.yml --ref vX.Y.Z`. Attached files with the same digest are kept; a rebuild that produces different bytes stops before PyPI |
| Tagged, and the failure comes from the tagged source | Fix it on `main` with a `fix:` commit and release the next patch version. Rebuilding the same tag rebuilds the same defect |
| Version PR merged, but no tag: the Release run never started, or *Tag a merged version PR* failed (for example, GitHub refused the App a tag on a commit older than a workflow change). The next version PR does not open until this is fixed | Follow [Tag a merged version PR by hand](#tag-a-merged-version-pr-by-hand) |
| Files attached, PyPI publish failed | Re-run the failed *Publish to PyPI* job, which reuses the run's built files |

Until both distributions are attached to the current release, every push to `main` hands it off to a tag run again. Version tags are immutable; never delete or move one. Tags created before [decision 0031](../decisions/0031-release-tag-handoff.md) carry the older workflow and cannot be rebuilt by a tag run.

### Tag a merged version PR by hand

Only the owner can do this, on their own machine, from an up-to-date `main` checkout.

1. Confirm the owner's token can change workflows: `gh auth status` must list the `workflow` scope (add it with `gh auth refresh -s workflow`). Tagging a commit whose workflow files differ from `main` needs it, and the ruleset bypass does not grant it.
2. Add the Repository admin role as a bypass actor to the `Release tag creation` ruleset.
3. Run `npm ci --prefix .github/release-tools --ignore-scripts`, then `node .github/release-tools/node_modules/release-please/build/src/bin/release-please.js github-release --token="$(gh auth token)" --repo-url=mikejhill/skillsinc --target-branch=main`. It tags the merged version PR's commit, creates its release, and labels the PR tagged.
4. Remove the bypass and read the ruleset back, whether step 3 succeeded or not.
5. Publish: `gh workflow run release.yml --ref vX.Y.Z`.
6. Resume the writer: re-run the failed push run if its commit is still the tip of `main`; otherwise the next push to `main` runs it. Confirm the next version PR opens.

The expected generated branch is `release-please--branches--main--components--skillsinc`,
matching the configured `skillsinc` package. Changing the package or generator's branch
format requires updating and testing the exact branch validator before releasing.
