# Releasing SkillSinc

Releases are automatic. Versions follow [SemVer](https://semver.org/) and are computed from [Conventional Commits](https://www.conventionalcommits.org/) on `main` by [release-please](https://github.com/googleapis/release-please).

The manifest sets `always-update` so the generated version branch is rebuilt on
the current `main` even when a CI-only change leaves its release notes unchanged.

## How a release happens

1. Pull requests are squash-merged into `main`; the PR title (checked by CI) becomes the commit message.
2. On every push to `main`, the **Release** workflow, as the owner's release GitHub App, tags a merged release pull request and opens or updates the next one, titled `chore: release X.Y.Z`. It bumps the version in `pyproject.toml`, `uv.lock`, and `.release-please-manifest.json`, and writes the release's `CHANGELOG.md` entry. The App-opened PR starts **CI** and **Security** through its own PR events. Without the App the Release job fails before Release Please runs. With repository variable `RELEASE_AUTO_MERGE` set to `true`, the App arms auto-merge, so the release PR merges once its required checks pass.
3. The `main` run started by merging the release pull request creates the `vX.Y.Z` tag and its GitHub release as a draft ([decision 0036](../decisions/0036-draft-releases.md)). The App's tag push starts a Release run on the tag ([decision 0033](../decisions/0033-tag-triggered-release.md)), which:
   - checks that the tag is a SemVer version tag on `main` whose manifest names the same version,
   - waits for `main`'s CI run on exactly the tagged commit, and stops unless it passed ([decision 0043](../decisions/0043-release-waits-for-main-ci.md)),
   - builds the sdist and wheel once, checks their metadata and that their version matches the tag, and smoke-tests the installed wheel,
   - creates build-provenance attestations,
   - attaches the distributions to the GitHub release, keeping any identical file already attached,
   - publishes to PyPI with trusted publishing (no API tokens; PEP 740 attestations included),
   - publishes the draft GitHub release, so a release is public only once its files and PyPI version exist.

The `CHANGELOG.md` date is the day release-please last regenerated the release pull request, which happens only on a push to `main`. A release PR merged days later keeps the older date (0.6.0 is dated 2026-11-12 but was released 2026-11-19), and `CHANGELOG.md` is never edited by hand, so merge release PRs promptly; the GitHub release and PyPI show the real publication date.

While the version is below 1.0, breaking changes bump the minor version.

| Commit                        | Example                                 | Next version from 0.4.2 |
| ----------------------------- | --------------------------------------- | ----------------------- |
| `fix:` / `perf:`              | `fix: keep comments in mcp.json`        | 0.4.3                   |
| `feat:`                       | `feat: add a Cursor profile`            | 0.5.0                   |
| `feat!:` / `BREAKING CHANGE:` | `feat!: rename the routes table`        | 0.5.0 (1.0+ → major)    |
| others                        | `docs:`, `ci:`, `chore:`, `test:`, ...  | no release              |

`feat`, `fix`, `perf`, and `revert` commits appear in the changelog; the other types are hidden. To force a specific version, merge a commit whose body has a `Release-As: 1.0.0` footer.

Release Please runs through the owner's shared reusable workflow (`mikejhill/workflows`, `release-please.yml`), pinned by commit SHA in `release.yml`. It runs `googleapis/release-please-action` as the release App, keeps the release PR up to date with `main`, and arms auto-merge on the head it validated. No personal access token is used, and no release tooling is installed in this repository ([decision 0034](../decisions/0034-shared-release-please-workflow.md)).

## One-time setup

These need the repository owner; the workflows cannot do them.

1. **PyPI trusted publisher.** On [pypi.org](https://pypi.org/manage/account/publishing/), add a *pending publisher*: PyPI project name `skillsinc`, owner `mikejhill`, repository `skillsinc`, workflow `release.yml`, environment `pypi`. The `pypi` environment allows deployments only from `v*` tags, which is safe because of the tag rulesets below.
2. **Release App.** Add this repository to the owner's release App installation. Confirm the `main` environment allows only the `main` branch, store the App's private key as environment secret `RELEASE_APP_PRIVATE_KEY` in it, and only then set repository variable `RELEASE_APP_CLIENT_ID`. The App is required: the shared workflow's default identity is `app`, so a missing variable or key fails the token step and Release Please does not run. There is no `GITHUB_TOKEN` fallback. Do not add an Actions policy that restricts which actors may run `release.yml`: the App's runs are started by its bot user, which an App-id entry does not match, so GitHub refuses them at startup ("Actor is not allowed to trigger Actions workflows"). The tag rulesets and the `main` and `pypi` environment policies already limit who can release.
3. **Tag rulesets.** `Release tag creation` lets only the release App create `v*` tags, and `Immutable version tags` blocks updating or deleting them. Before setting `RELEASE_AUTO_MERGE`, also add `Release branch writer`: *Restrict updates* on `release-please--branches--main--components--skillsinc` with only the release App as bypass, so nobody else can change a release PR after auto-merge is armed.
4. **Actions policy.** Under *Settings → Actions → General*, select *Allow all actions and reusable workflows* and enable *Require actions to be pinned to a full-length commit SHA*. A tag whose workflow still uses tag refs cannot then be rebuilt by a dispatch; ship a new patch release instead.
5. **Optional: release approval.** Add a required reviewer to the `pypi` environment (created by the first run) so publishing waits for an approval.

The `Protected main` ruleset needs no bypass: release-please changes `main` only through its pull request, and the `Immutable version tags` ruleset allows creating new tags.

## Before merging a release pull request

- Check the generated changelog entry reads well; edit the pull request titles (not the changelog) if it does not, then re-run the Release workflow on `main`.
- The **CI** and **Security** checks on the release pull request must be green.

## Commit and artifact boundary

Only tag runs build and publish. A tag run's ref and commit are the tag's, so the CI check, the build, the attestation, and the publish all use the tagged commit and the provenance names the tag. The run releases only a SemVer tag whose commit is on `main` and whose manifest names the same version; with the tag rulesets, that is a tag the App created for a merged release PR. The CI check accepts only `main`'s run on that commit (or a manual run on `main` or the tag), and the publisher consumes the artifact ID from the build in the same run.

## Recovery

| Failure | Action |
| --- | --- |
| Tagged, but `main`'s CI run failed for a transient reason | Re-run CI's failed jobs, then the release's failed jobs |
| Tagged, but the commit has no CI run | `gh workflow run ci.yml --ref vX.Y.Z`, then re-run the release's failed jobs |
| Tagged, but the build or attaching failed for a transient reason | `gh workflow run release.yml --ref vX.Y.Z`. Attached files with the same digest are kept; a rebuild that produces different bytes stops before PyPI |
| Tagged, and the failure comes from the tagged source | Fix it on `main` with a `fix:` commit and release the next patch version. Rebuilding the same tag rebuilds the same defect |
| Version PR merged, but no tag | Re-run the latest `main` Release run; the writer tags any merged release PR it finds. A run that failed at startup (`startup_failure`) can't be re-run: fix the cause, then merge any change to `main` as the owner. If tagging keeps failing, follow [Tag a merged version PR by hand](#tag-a-merged-version-pr-by-hand) |
| Tag created, but no Release run on the tag (`startup_failure`, or none at all) | Fix the cause (for example the Actions policy), then `gh workflow run release.yml --ref vX.Y.Z` |
| Files attached, PyPI publish failed | Re-run the failed *Publish to PyPI* job, which reuses the run's built files |

Version tags are immutable; never delete or move one. A dispatch on a tag runs the workflow file as it was at that tag, so tags before 0.12.1 (decision 0033) cannot be rebuilt that way: their workflow builds only on `main`. For those, ship a new patch release.

### Tag a merged version PR by hand

Only the owner can do this, on their own machine, from an up-to-date `main` checkout.

1. Confirm the owner's token can change workflows: `gh auth status` must list the `workflow` scope (add it with `gh auth refresh -s workflow`). Tagging a commit whose workflow files differ from `main` needs it, and the ruleset bypass does not grant it.
2. Install the CLI into a new empty temporary directory with package scripts disabled, before any bypass is granted: `npm install --prefix "$RP_DIR" --no-save --ignore-scripts release-please@17.12.0`.
3. Add the Repository admin role as a bypass actor to the `Release tag creation` ruleset.
4. Run the installed CLI directly, not through `npx`, so npm does not log the token: `node "$RP_DIR/node_modules/release-please/build/src/bin/release-please.js" github-release --token="$(gh auth token)" --repo-url=mikejhill/skillsinc --target-branch=main`. It tags the merged version PR's commit, creates its release, and labels the PR tagged.
5. Remove the bypass and read the ruleset back, whether step 4 succeeded or not. Delete `$RP_DIR`.
6. Publish: the tag created with your token starts the tag run; if it does not, `gh workflow run release.yml --ref vX.Y.Z`.
7. Resume the writer: re-run the failed push run if its commit is still the tip of `main`; otherwise the next push to `main` runs it. Confirm the next version PR opens.

The release branch is `release-please--branches--main--components--skillsinc`. Before Release Please runs, the shared workflow checks every open release PR and disables any armed auto-merge. Afterwards it acts only on the PR Release Please reported, after checking it is from that branch in this repository, targets `main`, and was opened by the App; it brings the PR up to date with `main` and arms auto-merge only for the head it validated. The `Release branch writer` ruleset keeps everyone else off that branch. A push run whose commit is no longer the tip of `main` fails before Release Please; run the workflow for the newest commit instead.
