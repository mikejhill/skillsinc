"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { ReleaseBoundary: B } = require("./release_boundary.cjs");
const sha = "a".repeat(40), other = "b".repeat(40);
const fixture = () => {
  const before = { ".release-please-manifest.json": '{".":"0.2.1"}', "pyproject.toml": '[project]\nversion = "0.2.1"\nname = "skillsinc"\n', "uv.lock": 'version = 1\n[[package]]\nname = "skillsinc"\nversion = "0.2.1"\nsource = { editable = "." }\n[[package]]\nname = "pyyaml"\nversion = "6.0.2"\n', "CHANGELOG.md": "old" };
  const after = Object.fromEntries(Object.entries(before).map(([key, value]) => [key, value.replaceAll("0.2.1", "0.2.2")]));
  after["CHANGELOG.md"] = "## 0.2.2\nFixes\n";
  return { before, after, files: Object.keys(before).map(filename => ({ filename, status: "modified" })) };
};
test("accept generated version-only files", () => { const f = fixture(); assert.equal(B.files(f.files, f.before, f.after), "0.2.2"); });
for (const [name, mutate] of [
  ["workflow insertion", f => f.files.push({ filename: ".github/workflows/ci.yml", status: "added" })],
  ["renamed file", f => f.files[0].previous_filename = "other"],
  ["source deletion", f => f.files[0].status = "removed"],
  ["dependency change", f => f.after["uv.lock"] = f.after["uv.lock"].replace("6.0.2", "9.0.0")],
  ["project script injection", f => f.after["pyproject.toml"] += '[tool.evil]\nrun="bad"\n'],
  ["manifest injection", f => f.after[".release-please-manifest.json"] = '{".":"0.2.2","evil":true}'],
  ["missing version", f => f.after[".release-please-manifest.json"] = '{".":"$(bad)"}'],
  ["unchanged version", f => f.after = { ...f.before }],
]) test(`reject ${name}`, () => { const f = fixture(); mutate(f); assert.throws(() => B.files(f.files, f.before, f.after)); });
const app = { id: 123, login: "release-app[bot]" };
const pr = () => ({ state: "open", user: { ...app }, head: { repo: { full_name: "mikejhill/skillsinc" }, ref: "release-please--branches--main--components--skillsinc", sha: other }, base: { repo: { full_name: "mikejhill/skillsinc" }, ref: "main", sha } });
test("accept the verified release App bot as owner", () => B.identity(pr(), "mikejhill/skillsinc", sha, [app]));
test("reject an App bot login with the wrong id", () => {
  const p = pr(); p.user = { id: 999, login: "release-app[bot]" };
  assert.throws(() => B.identity(p, "mikejhill/skillsinc", sha, [app]));
});
test("reject any owner when no App is configured", () => assert.throws(() => B.identity(pr(), "mikejhill/skillsinc", sha, [])));
test("reject a version PR from the GitHub Actions bot", () => {
  const p = pr(); p.user = { id: 41898282, login: "github-actions[bot]" };
  assert.throws(() => B.identity(p, "mikejhill/skillsinc", sha, [app]));
});
for (const [name, mutate] of [
  ["fork", p => p.head.repo.full_name = "attacker/skillsinc"],
  ["human labelled PR", p => p.user.id = 12],
  ["wrong branch", p => p.head.ref = "untrusted"],
  ["stale base", p => p.base.sha = other],
  ["wrong base", p => p.base.ref = "feature"],
]) test(`reject ${name}`, () => { const p = pr(); mutate(p); assert.throws(() => B.identity(p, "mikejhill/skillsinc", sha, [app])); });
test("accept a tag on main", () => B.target("0.2.2", "v0.2.2", sha, sha));
test("reject tag outside main", () => assert.throws(() => B.target("0.2.2", "v0.2.2", sha, other)));
test("reject mismatched version tag", () => assert.throws(() => B.target("0.2.2", "v9.0.0", sha, sha)));
test("reject a mutable tag reference", () => assert.throws(() => B.target("0.2.2", "v0.2.2", "main", "main")));
const ctx = () => ({ repo: {owner:'mikejhill', repo:'skillsinc'}, actor:'mikejhill', ref:'refs/heads/main', eventName:'push', sha });
test('writer refuses advanced main before any writer API', async () => {
  await assert.rejects(B.context({context:ctx(),github:{rest:{repos:{getBranch:async()=>({data:{commit:{sha:other}}})}}}}));
});
test('writer refuses nonowner actor', async () => {
  await assert.rejects(B.context({context:{...ctx(),actor:'contributor'},github:{}}));
});
test('missing release skips publication', async () => {
  const outputs={};
  await B.releaseTarget({context:ctx(),core:{setOutput:(k,v)=>outputs[k]=v},github:{rest:{repos:{
    getContent:async()=>({data:{type:'file',encoding:'base64',size:20,content:Buffer.from('{".":"0.2.2"}').toString('base64')}}),
    getReleaseByTag:async()=>{throw Object.assign(new Error('absent'),{status:404});}
  }}}}, {triggeringActor:'mikejhill'});
  assert.equal(outputs.mode,'none');
});
test('release API failures do not become an empty release', async () => {
  await assert.rejects(B.releaseTarget({context:ctx(),core:{setOutput:()=>{}},github:{rest:{repos:{
    getContent:async()=>({data:{type:'file',encoding:'base64',size:20,content:Buffer.from('{".":"0.2.2"}').toString('base64')}}),
    getReleaseByTag:async()=>{throw Object.assign(new Error('denied'),{status:403});}
  }}}}, {triggeringActor:'mikejhill'}));
});

const generated = () => {
  const f = fixture();
  const versionPr = { ...pr(), number: 41 };
  versionPr.head.ref = 'release-please--branches--main--components--skillsinc';
  const calls = [];
  const rest = {
    repos: {
      getBranch: async () => ({ data: { commit: { sha } } }),
      getContent: async ({ path, ref }) => {
        const content = (ref === sha ? f.before : f.after)[path];
        return { data: { type: 'file', encoding: 'base64', size: content.length,
          content: Buffer.from(content).toString('base64') } };
      },
    },
    pulls: {
      list: async args => {
        calls.push(['lookup', args]);
        return { data: args.head === `mikejhill:${versionPr.head.ref}` ? [{ number: 41 }] : [] };
      },
      get: async () => ({ data: versionPr }),
      listFiles: () => {},
    },
    users: {
      getByUsername: async ({ username }) => ({ data: { login: username, type: 'Bot', id: app.id } }),
    },
    git: {
      getCommit: async () => ({ data: { parents: [{ sha }], tree: { sha } } }),
      getTree: async () => ({ data: { truncated: false, tree: f.files.map(file =>
        ({ path: file.filename, mode: '100644', type: 'blob' })) } }),
    },
  };
  return { f, versionPr, calls, rest,
    github: { rest, paginate: async () => f.files },
    core: { info: message => calls.push(['info', message]) } };
};

test('verifies the actual component version branch without dispatching checks', async () => {
  const g = generated();
  await B.versionPr({ context: ctx(), github: g.github, core: g.core }, { appSlug: 'release-app' });
  assert.ok(g.calls.some(([kind, message]) => kind === 'info' && message.startsWith('Verified PR #41 ')));
});

test('version workflow rejects executable generated files', async () => {
  const g = generated();
  g.rest.git.getTree = async () => ({ data: { truncated: false, tree:
    g.f.files.map(file => ({ path: file.filename, mode: '100755', type: 'blob' })) } });
  await assert.rejects(B.versionPr({ context: ctx(), github: g.github, core: g.core }, { appSlug: 'release-app' }));
});

test('version workflow requires the release App', async () => {
  const g = generated();
  await assert.rejects(B.versionPr({ context: ctx(), github: g.github, core: g.core }), /release App/);
});

const manifest = version => async () => ({ data: { type: 'file', encoding: 'base64', size: 20,
  content: Buffer.from(`{".":"${version}"}`).toString('base64') } });
// A fake API: release v0.2.2 exists without files, its tag names tagSha, and tagSha is on main.
const api = ({ tagSha = sha, assets = [], release = true, manifestVersion = '0.2.2' } = {}) => {
  const calls = [], outputs = {};
  const github = { rest: {
    repos: {
      getContent: manifest(manifestVersion),
      getReleaseByTag: async ({ tag }) => {
        if (!release) throw Object.assign(new Error('absent'), { status: 404 });
        return { data: { tag_name: tag, assets } };
      },
      getCommit: async ({ ref }) => { calls.push(['commit', ref]); return { data: { sha: tagSha } }; },
      compareCommitsWithBasehead: async () => ({ data: { merge_base_commit: { sha: tagSha } } }),
    },
    actions: { createWorkflowDispatch: async args => { calls.push(['dispatch', args]); } },
  } };
  const core = { setOutput: (k, v) => outputs[k] = v, notice: m => calls.push(['notice', m]) };
  return { github, core, calls, outputs };
};
const owner = { triggeringActor: 'mikejhill' };

test('publication exports the same verified SHA for CI and the package build', async () => {
  const a = api();
  await B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, owner);
  assert.deepEqual(a.outputs, { sha, version: '0.2.2', tag: 'v0.2.2', mode: 'pypi' });
  assert.ok(!a.calls.some(([kind]) => kind === 'dispatch'));
});

test('an older tag hands off to a run on the tag instead of publishing', async () => {
  const a = api({ tagSha: other });
  await B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, owner);
  assert.equal(a.outputs.mode, 'handoff');
  assert.deepEqual(a.calls.find(([kind]) => kind === 'dispatch')[1],
    { owner: 'mikejhill', repo: 'skillsinc', workflow_id: 'release.yml', ref: 'v0.2.2' });
});

test('a release with both distributions attached is not rebuilt from main', async () => {
  const a = api({ tagSha: other, assets: [{ name: 'skillsinc-0.2.2-py3-none-any.whl' }, { name: 'skillsinc-0.2.2.tar.gz' }] });
  await B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, owner);
  assert.equal(a.outputs.mode, 'none');
  assert.ok(!a.calls.some(([kind]) => kind === 'dispatch'));
});

test('a partially attached release is handed off again', async () => {
  const a = api({ tagSha: other, assets: [{ name: 'skillsinc-0.2.2-py3-none-any.whl' }] });
  await B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, owner);
  assert.equal(a.outputs.mode, 'handoff');
});

test('an older tag outside main is neither handed off nor published', async () => {
  const a = api({ tagSha: other });
  a.github.rest.repos.compareCommitsWithBasehead = async () => ({ data: { merge_base_commit: { sha } } });
  await assert.rejects(B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, owner));
  assert.ok(!a.calls.some(([kind]) => kind === 'dispatch'));
});

test('testpypi publishes the current main commit', async () => {
  const a = api();
  await B.releaseTarget({ context: { ...ctx(), eventName: 'workflow_dispatch' }, core: a.core, github: a.github }, { ...owner, testpypi: true });
  assert.deepEqual(a.outputs, { sha, version: '0.2.2', mode: 'testpypi' });
  await assert.rejects(B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, { ...owner, testpypi: true }));
});

const tagCtx = (extra = {}) => ({ ...ctx(), ref: 'refs/tags/v0.2.2', eventName: 'workflow_dispatch', actor: 'github-actions[bot]', ...extra });
test('a tag run dispatched by this workflow publishes the tagged commit', async () => {
  const a = api({ tagSha: other });
  await B.releaseTarget({ context: tagCtx({ sha: other }), core: a.core, github: a.github },
    { triggeringActor: 'github-actions[bot]' });
  assert.deepEqual(a.outputs, { sha: other, version: '0.2.2', tag: 'v0.2.2', mode: 'pypi' });
  assert.ok(a.calls.some(([kind, ref]) => kind === 'commit' && ref === 'refs/tags/v0.2.2'));
});
test('a tag run rebuilds even when files are attached', async () => {
  const a = api({ assets: [{ name: 'x.whl' }] });
  await B.releaseTarget({ context: tagCtx({ actor: 'mikejhill' }), core: a.core, github: a.github }, owner);
  assert.equal(a.outputs.mode, 'pypi');
});
for (const [name, context, options, fake] of [
  ['without a GitHub release', tagCtx(), owner, { release: false }],
  ['from another actor', tagCtx({ actor: 'contributor' }), owner, {}],
  ['re-run by another actor', tagCtx(), { triggeringActor: 'contributor' }, {}],
  ['on a non-version tag', tagCtx({ ref: 'refs/tags/vnext' }), owner, {}],
  ['on a non-release ref', tagCtx({ ref: 'refs/heads/feature' }), owner, {}],
  ['from a push', tagCtx({ eventName: 'push' }), owner, {}],
  ['for TestPyPI', tagCtx(), { ...owner, testpypi: true }, {}],
  ['whose tag moved off the run commit', tagCtx(), owner, { tagSha: other }],
  ['whose tagged manifest names another version', tagCtx(), owner, { manifestVersion: '0.2.1' }],
]) test(`reject a tag run ${name}`, async () => {
  const a = api(fake);
  await assert.rejects(B.releaseTarget({ context, core: a.core, github: a.github }, options));
  assert.equal(a.outputs.mode, undefined);
});
test('reject a main run re-run by the Actions bot', async () => {
  const a = api();
  await assert.rejects(B.releaseTarget({ context: ctx(), core: a.core, github: a.github }, { triggeringActor: 'github-actions[bot]' }));
});

test('the release App merge of the version PR runs the main release', async () => {
  const app = { ...ctx(), actor: 'mikejhill-release[bot]' };
  const getBranch = async () => ({ data: { commit: { sha } } });
  await B.context({ context: app, github: { rest: { repos: { getBranch } } } });
  const a = api();
  await B.releaseTarget({ context: app, core: a.core, github: a.github }, { triggeringActor: 'mikejhill-release[bot]' });
  assert.equal(a.outputs.mode, 'pypi');
});

test('main runs refuse other bots, non-push events, and App TestPyPI dispatches', async () => {
  const getBranch = async () => ({ data: { commit: { sha } } });
  for (const context of [{ ...ctx(), actor: 'github-actions[bot]' }, { ...ctx(), eventName: 'workflow_dispatch' }]) {
    await assert.rejects(B.context({ context, github: { rest: { repos: { getBranch } } } }));
  }
  const a = api();
  await assert.rejects(B.releaseTarget({ context: { ...ctx(), actor: 'github-actions[bot]' }, core: a.core, github: a.github },
    { triggeringActor: 'github-actions[bot]' }));
  await assert.rejects(B.releaseTarget({ context: { ...ctx(), eventName: 'workflow_dispatch' }, core: a.core, github: a.github }, owner));
  const app = { ...ctx(), actor: 'mikejhill-release[bot]', eventName: 'workflow_dispatch' };
  await assert.rejects(B.releaseTarget({ context: app, core: a.core, github: a.github },
    { triggeringActor: 'mikejhill-release[bot]', testpypi: true }));
});
