"use strict";

// Data-only release checks; this module never loads SkillSinc or PR code.
const assert = require("node:assert/strict");
const RELEASE_BRANCH = "release-please--branches--main--components--skillsinc";
const OWNER = "mikejhill";
// Runs this workflow dispatches with GITHUB_TOKEN report this actor.
const ACTIONS_BOT_LOGIN = "github-actions[bot]";
const TAG_RUN_ACTORS = Object.freeze([OWNER, ACTIONS_BOT_LOGIN]);
// The release App merges the version PR when auto-merge is armed, so its push to
// main must run the release. Pushes to main come only from merged pull requests.
const RELEASE_APP_LOGIN = "mikejhill-release[bot]";
const MAIN_PUSH_ACTORS = Object.freeze([OWNER, RELEASE_APP_LOGIN]);

class ReleaseBoundary {
  static version(value) {
    assert.equal(typeof value, "string", "Version must be text");
    assert.match(value, /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/, "Invalid release version");
    return value;
  }

  static sha(value) {
    assert.equal(typeof value, "string");
    assert.match(value, /^[0-9a-f]{40}$/, "Expected an immutable commit SHA");
    return value;
  }

  static identity(pr, repository, baseSha, owners) {
    assert.ok(Array.isArray(owners) && owners.length > 0, "No verified release bot to own the version PR");
    assert.equal(pr.state, "open");
    assert.ok(
      owners.some(owner => pr.user.id === owner.id && pr.user.login === owner.login),
      "Only a verified release bot may own the version PR",
    );
    assert.equal(pr.head.repo.full_name, repository, "Cross-repository PR rejected");
    assert.equal(pr.base.repo.full_name, repository);
    assert.equal(pr.head.ref, RELEASE_BRANCH, "Unexpected release branch");
    assert.equal(pr.base.ref, "main");
    assert.equal(pr.base.sha, baseSha, "main changed; prepare from the new main run");
    this.sha(pr.head.sha);
  }

  static files(files, before, after) {
    const allowed = [".release-please-manifest.json", "CHANGELOG.md", "pyproject.toml", "uv.lock"];
    assert.equal(files.length, allowed.length, "Expected only the four generated version/changelog files");
    assert.deepEqual(files.map(file => file.filename).sort(), [...allowed].sort());
    for (const file of files) {
      assert.equal(file.status, "modified", "No added/deleted/renamed files");
      assert.ok(!file.previous_filename);
      assert.equal(typeof before[file.filename], "string");
      assert.equal(typeof after[file.filename], "string");
      assert.ok(after[file.filename].length <= 2000000, "Generated file too large");
    }
    const oldManifest = JSON.parse(before[allowed[0]]);
    const newManifest = JSON.parse(after[allowed[0]]);
    assert.deepEqual(Object.keys(oldManifest), ["."]);
    assert.deepEqual(Object.keys(newManifest), ["."]);
    const oldVersion = this.version(oldManifest["."]);
    const newVersion = this.version(newManifest["."]);
    assert.notEqual(oldVersion, newVersion, "Version must change");
    const projectLine = `version = "${oldVersion}"`;
    assert.equal(before["pyproject.toml"].split("\n").filter(line => /^version = /.test(line)).length, 1);
    assert.ok(before["pyproject.toml"].split("\n").includes(projectLine));
    assert.equal(after["pyproject.toml"], before["pyproject.toml"].replace(projectLine, `version = "${newVersion}"`), "Only project.version may change");
    const blocks = before["uv.lock"].split(/(?=^\[\[package\]\]$)/m);
    const own = blocks.filter(block => /^name = "skillsinc"$/m.test(block));
    assert.equal(own.length, 1);
    assert.equal(own[0].split("\n").filter(line => /^version = /.test(line)).length, 1);
    assert.ok(own[0].split("\n").includes(projectLine));
    const changed = own[0].replace(projectLine, `version = "${newVersion}"`);
    assert.equal(after["uv.lock"], blocks.map(block => block === own[0] ? changed : block).join(""), "Dependency/lock changes are not version-only");
    assert.ok(after["CHANGELOG.md"].includes(newVersion), "Changelog must identify the version");
    return newVersion;
  }

  // The tag names a released version on main; the build target is the tag's commit.
  static target(version, tag, tagSha, ancestor) {
    this.version(version);
    assert.equal(tag, `v${version}`);
    this.sha(tagSha);
    assert.equal(ancestor, tagSha, "Tag is not an ancestor of main");
  }

  static async context({ github, context }) {
    assert.equal(context.repo.owner, OWNER);
    assert.equal(context.eventName, "push", "The writer runs only on a push to main");
    assert.ok(MAIN_PUSH_ACTORS.includes(context.actor), `Main pushes release only from the owner or the release App, not ${context.actor}`);
    assert.equal(context.ref, "refs/heads/main");
    this.sha(context.sha);
    const { data } = await github.rest.repos.getBranch({ ...context.repo, branch: "main" });
    assert.equal(data.commit.sha, context.sha, "main advanced before the writer started");
  }

  static async content(github, repository, path, ref) {
    const { data } = await github.rest.repos.getContent({ ...repository, path, ref });
    assert.equal(data.type, "file");
    assert.equal(data.encoding, "base64");
    assert.ok(data.size <= 2000000);
    return Buffer.from(data.content, "base64").toString("utf8");
  }

  // The release App's bot account, resolved from its slug so its numeric id is verified.
  static async appBot(github, slug) {
    if (!slug) return null;
    assert.match(slug, /^[a-z0-9-]+$/, "Invalid App slug");
    const login = `${slug}[bot]`;
    const { data } = await github.rest.users.getByUsername({ username: login });
    assert.equal(data.login, login);
    assert.equal(data.type, "Bot");
    return { id: data.id, login };
  }

  // Verifies the version PR; the release App's PR events start its checks.
  static async versionPr({ github, context, core }, { appSlug = "" } = {}) {
    await this.context({ github, context });
    // Release Please opens the version PR only with the release App's token.
    const app = await this.appBot(github, appSlug);
    assert.ok(app, "No release App slug; only the release App may own the version PR");
    const owners = [app];
    const args = { ...context.repo, base: "main", head: `${context.repo.owner}:${RELEASE_BRANCH}`, state: "open", per_page: 100 };
    const { data: found } = await github.rest.pulls.list(args);
    if (found.length === 0) { core.info("No generated version PR"); return; }
    assert.equal(found.length, 1);
    const { data: pr } = await github.rest.pulls.get({ ...context.repo, pull_number: found[0].number });
    this.identity(pr, `${context.repo.owner}/${context.repo.repo}`, context.sha, owners);
    const { data: commit } = await github.rest.git.getCommit({ ...context.repo, commit_sha: pr.head.sha });
    assert.deepEqual(commit.parents.map(parent => parent.sha), [context.sha], "Version branch must be one commit on current main");
    const files = await github.paginate(github.rest.pulls.listFiles, { ...context.repo, pull_number: pr.number, per_page: 100 });
    const before = {}, after = {};
    for (const file of files) {
      assert.ok([".release-please-manifest.json", "CHANGELOG.md", "pyproject.toml", "uv.lock"].includes(file.filename));
      before[file.filename] = await this.content(github, context.repo, file.filename, context.sha);
      after[file.filename] = await this.content(github, context.repo, file.filename, pr.head.sha);
    }
    this.files(files, before, after);
    const { data: tree } = await github.rest.git.getTree({ ...context.repo, tree_sha: commit.tree.sha, recursive: "1" });
    assert.equal(tree.truncated, false);
    for (const file of files) assert.ok(tree.tree.some(node => node.path === file.filename && node.mode === "100644" && node.type === "blob"), "No symlink/executable version files");
    core.info(`Verified PR #${pr.number} at ${pr.head.sha}; the release App's PR events start its checks`);
  }

  static distributions(version) {
    return [`skillsinc-${version}-py3-none-any.whl`, `skillsinc-${version}.tar.gz`];
  }

  static async manifestVersion(github, repository, ref) {
    const manifest = JSON.parse(await this.content(github, repository, ".release-please-manifest.json", ref));
    assert.deepEqual(Object.keys(manifest), ["."]);
    return this.version(manifest["."]);
  }

  static async tagCommit(github, repository, tag) {
    const { data: commit } = await github.rest.repos.getCommit({ ...repository, ref: `refs/tags/${tag}` });
    const { data: comparison } = await github.rest.repos.compareCommitsWithBasehead({ ...repository, basehead: `${commit.sha}...main` });
    return { sha: this.sha(commit.sha), ancestor: comparison.merge_base_commit.sha };
  }

  // Selects what this run builds. Outputs mode: pypi, testpypi, handoff, or none.
  static async releaseTarget({ github, context, core }, { testpypi = false, triggeringActor = "" } = {}) {
    assert.equal(context.repo.owner, OWNER);
    this.sha(context.sha);
    if (context.ref === "refs/heads/main") {
      // A TestPyPI dispatch is the owner's; a push is the owner's or the release App's merge.
      const actors = testpypi ? [OWNER] : MAIN_PUSH_ACTORS;
      assert.equal(context.eventName, testpypi ? "workflow_dispatch" : "push",
        testpypi ? "TestPyPI runs only from a dispatch" : "Main releases run only on a push");
      for (const actor of [context.actor, triggeringActor]) {
        assert.ok(actors.includes(actor), `Main runs start only from ${actors.join(" or ")}, not ${actor}`);
      }
      return this.mainTarget({ github, context, core }, testpypi);
    }
    assert.match(context.ref, /^refs\/tags\/v/, "Release runs only from main or a v* tag");
    assert.equal(context.eventName, "workflow_dispatch", "Tag runs must be dispatched");
    assert.equal(testpypi, false, "TestPyPI runs only from main");
    for (const actor of [context.actor, triggeringActor]) {
      assert.ok(TAG_RUN_ACTORS.includes(actor), `Tag runs start only from the owner or this workflow, not ${actor}`);
    }
    return this.tagTarget({ github, context, core });
  }

  // A push to main publishes the release its manifest names, from the tag's commit.
  static async mainTarget({ github, context, core }, testpypi) {
    const version = await this.manifestVersion(github, context.repo, context.sha);
    core.setOutput("sha", context.sha);
    core.setOutput("version", version);
    if (testpypi) { core.setOutput("mode", "testpypi"); return; }
    let release;
    try { release = (await github.rest.repos.getReleaseByTag({ ...context.repo, tag: `v${version}` })).data; }
    catch (error) { if (error.status !== 404) throw error; core.setOutput("mode", "none"); return; }
    // Both distributions attached means the run reached PyPI; a partial set is retried.
    const attached = new Set(release.assets.map(asset => asset.name));
    if (this.distributions(version).every(name => attached.has(name))) { core.setOutput("mode", "none"); return; }
    const tag = release.tag_name;
    const { sha, ancestor } = await this.tagCommit(github, context.repo, tag);
    this.target(version, tag, sha, ancestor);
    core.setOutput("tag", tag);
    if (sha !== context.sha) {
      // Another push ran first, so this run's commit is not the tagged one. Provenance
      // names the run's commit: rebuild from a run on the tag instead.
      await github.rest.actions.createWorkflowDispatch({ ...context.repo, workflow_id: "release.yml", ref: tag });
      core.notice(`${tag} names ${sha}, not ${context.sha}; handed off to a release run on ${tag}`);
      core.setOutput("mode", "handoff");
      return;
    }
    core.setOutput("mode", "pypi");
  }

  // A run dispatched on a release tag rebuilds and publishes exactly that tag's commit.
  static async tagTarget({ github, context, core }) {
    const tag = context.ref.slice("refs/tags/".length);
    const version = this.version(tag.slice(1));
    let release;
    try { release = (await github.rest.repos.getReleaseByTag({ ...context.repo, tag })).data; }
    catch (error) { if (error.status === 404) assert.fail(`No GitHub release for ${tag}`); throw error; }
    assert.equal(release.tag_name, tag);
    const { sha, ancestor } = await this.tagCommit(github, context.repo, tag);
    this.target(version, tag, sha, ancestor);
    assert.equal(sha, context.sha, "Dispatch from the tag ref so provenance names the tagged commit");
    assert.equal(await this.manifestVersion(github, context.repo, sha), version, "The tagged commit's manifest names another version");
    core.setOutput("sha", sha);
    core.setOutput("version", version);
    core.setOutput("tag", tag);
    core.setOutput("mode", "pypi");
  }
}

module.exports = { ReleaseBoundary };
