'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const {spawnSync} = require('node:child_process');
const os = require('node:os');
const {evaluate, escape, lockedPackageCount} = require('./npm_audit_gate.cjs');

const ID = 'GHSA-4x64-245j-54h4';
const OTHER = 'GHSA-3924-r96c-gp9w';
const TODAY = '2026-12-14';
const LOCKED = 2;
const exception = {id: ID, package: 'css-what', expires: '2027-03-14', reason: 'release-only tool'};
const policy = JSON.parse(fs.readFileSync(path.join(__dirname, '../.github/release-tools/audit-exceptions.json'), 'utf8'));
const ORDER = ['info', 'low', 'moderate', 'high', 'critical'];

function advisory(id, severity = 'moderate', name = 'css-what', url = `https://github.com/advisories/${id}`) {
  return {source: 1, name, dependency: name, title: `advisory ${id}`, url, severity};
}

function withMetadata(value, total = LOCKED) {
  const counts = {info: 0, low: 0, moderate: 0, high: 0, critical: 0};
  for (const v of Object.values(value.vulnerabilities)) counts[v.severity] += 1;
  return {...value, metadata: {vulnerabilities: {...counts, total: Object.keys(value.vulnerabilities).length},
    dependencies: {prod: total, dev: 0, optional: 0, peer: 0, peerOptional: 0, total}}};
}

function entries(vulnerabilities) {
  for (const v of Object.values(vulnerabilities)) v.effects ??= [];
  return withMetadata({auditReportVersion: 2, vulnerabilities});
}

// Build a report the way npm does: css-what holds the advisories, and css-select
// reaches them through a string reference, inheriting the highest severity.
function report(advisories) {
  const top = advisories.reduce((max, a) => ORDER.indexOf(a.severity) > ORDER.indexOf(max) ? a.severity : max, 'low');
  const vulnerabilities = {};
  if (advisories.length) {
    vulnerabilities['css-what'] = {name: 'css-what', severity: top, via: advisories, effects: ['css-select']};
    vulnerabilities['css-select'] = {name: 'css-select', severity: top, via: ['css-what'], effects: []};
  }
  return withMetadata({auditReportVersion: 2, vulnerabilities});
}

const run = (value, exceptions = [exception], today = TODAY) => evaluate(value, exceptions, today, LOCKED);

test('the checked-in policy accepts exactly the three css-what advisories until 2027-03-14', () => {
  const ids = ['GHSA-4x64-245j-54h4', 'GHSA-2xp8-p559-r942', 'GHSA-9j36-46c5-8qff'];
  assert.deepEqual(policy.exceptions.map(({id, package: name, expires}) => ({id, package: name, expires})),
    ids.map(id => ({id, package: 'css-what', expires: '2027-03-14'})));
  const current = run(report(ids.map(id => advisory(id))), policy.exceptions, '2027-03-14');
  assert.deepEqual([current.failures, current.expired, current.excepted.length], [[], [], 3]);
  assert.equal(run(report(ids.map(id => advisory(id))), policy.exceptions, '2027-03-15').expired.length, 3);
  assert.deepEqual(run(report([advisory(OTHER)]), policy.exceptions).failures.map(a => a.id), [OTHER]);
});

test('an unlisted moderate advisory fails', () => {
  assert.deepEqual(run(report([advisory(ID), advisory(OTHER)])).failures.map(a => a.id), [OTHER]);
});

test('an exception for the same ID in another package does not apply', () => {
  assert.deepEqual(run(report([advisory(ID)]), [{...exception, package: 'css-select'}]).failures.map(a => a.id), [ID]);
});

test('an advisory without an exact GitHub advisory URL never matches an exception', () => {
  const vendor = advisory(ID, 'moderate', 'css-what', `https://example.com/?ref=${ID}`);
  assert.deepEqual(run(report([vendor])).failures.map(a => a.url), [vendor.url]);
});

test('advisories below the threshold pass, whatever their URL', () => {
  const vendor = advisory('x', 'low', 'css-what', 'https://vendor.example/advisory/1');
  assert.deepEqual(run(report([advisory(OTHER, 'low'), vendor]), []).failures, []);
});

test('a high occurrence still fails when a low one shares its ID', () => {
  assert.deepEqual(run(report([advisory(OTHER, 'high'), advisory(OTHER, 'low')]), []).failures.map(a => a.severity), ['high']);
  assert.deepEqual(run(report([advisory(OTHER, 'low'), advisory(OTHER, 'high')]), []).failures.map(a => a.severity), ['high']);
});

test('an exception that matches nothing is reported as unused', () => {
  assert.deepEqual(run(report([])).unused, [`${ID} css-what`]);
});

test('malformed or incomplete reports fail closed', () => {
  const cases = {
    'npm error object': {error: {code: 'ENOAUDIT'}},
    'error beside a normal report': {...report([]), error: {code: 'EAUDITNOPJSON'}},
    'array of vulnerabilities': {...report([]), vulnerabilities: []},
    'metadata disagrees': {...report([]), metadata: {...report([]).metadata,
      vulnerabilities: {info: 0, low: 0, moderate: 0, high: 1, critical: 0, total: 1}}},
    'no dependency coverage': {...report([]), metadata: {vulnerabilities: report([]).metadata.vulnerabilities}},
    'covers fewer packages than locked': withMetadata({auditReportVersion: 2, vulnerabilities: {}}, 0),
    'package without via': entries({x: {name: 'x', severity: 'high', via: []}}),
    'dangling reference': entries({x: {name: 'x', severity: 'high', via: ['gone']}}),
    'severity not explained': entries({
      x: {name: 'x', severity: 'high', via: ['y']}, y: {name: 'y', severity: 'low', via: [advisory(OTHER, 'low', 'y')]}}),
    'missing severity': report([{...advisory(ID), severity: undefined}]),
    'severity that is not a string': report([{...advisory(ID), severity: ['low']}]),
    'advisory for another dependency': report([{...advisory(ID), dependency: 'css-select'}]),
    'package severity below its advisory': entries({
      'css-what': {name: 'css-what', severity: 'low', via: [advisory(ID)]}}),
    'severity not supported at every hop': entries({
      'css-what': {name: 'css-what', severity: 'moderate', via: [advisory(ID)]},
      'css-select': {name: 'css-select', severity: 'low', via: ['css-what']},
      'node-html-parser': {name: 'node-html-parser', severity: 'moderate', via: ['css-select']}}),
    'packages that only cite each other': entries({
      'css-what': {name: 'css-what', severity: 'moderate', via: ['css-select']},
      'css-select': {name: 'css-select', severity: 'moderate', via: ['css-what']}}),
    'negative dependency counter': (() => { const r = report([]); r.metadata.dependencies.prod = -1; return r; })(),
    'effects that are not a list': (() => { const r = report([advisory(ID)]); r.vulnerabilities['css-what'].effects = null; return r; })(),
    'cycle that reaches its advisory only through a milder package': entries({
      'css-what': {name: 'css-what', severity: 'moderate', via: [advisory(ID)], effects: ['low-hop']},
      'low-hop': {name: 'low-hop', severity: 'low', via: ['css-what'], effects: ['a']},
      a: {name: 'a', severity: 'moderate', via: ['b', 'low-hop'], effects: ['b']},
      b: {name: 'b', severity: 'moderate', via: ['a'], effects: ['a']}}),
    'effect that does not cite the package': (() => {
      const r = report([advisory(ID)]);
      r.vulnerabilities['css-select'].via = ['css-what'];
      r.vulnerabilities.other = {name: 'other', severity: 'moderate', via: ['css-select'], effects: []};
      r.vulnerabilities['css-what'].effects = ['css-select', 'other'];
      r.metadata.vulnerabilities.moderate += 1; r.metadata.vulnerabilities.total += 1;
      return r;
    })(),
    'dangling effect': entries({
      'css-what': {name: 'css-what', severity: 'moderate', via: [advisory(ID)], effects: ['release-please']}}),
  };
  for (const [name, value] of Object.entries(cases)) {
    assert.throws(() => run(value), Error, name);
  }
});

test('a parent may be less severe than the advisories it reaches', () => {
  const value = entries({
    'css-what': {name: 'css-what', severity: 'moderate', via: [advisory(OTHER, 'low'), advisory(ID)], effects: ['css-select']},
    'css-select': {name: 'css-select', severity: 'low', via: ['css-what'], effects: []}});
  assert.deepEqual(run(value).failures, []);
});

test('invalid exception entries are rejected', () => {
  for (const entry of [{...exception, id: [ID]}, {...exception, reason: ''}, {...exception, expires: '2027-13-14'},
    {...exception, expires: '2027-02-30'}, {...exception, package: undefined}]) {
    assert.throws(() => run(report([]), [entry]), /Invalid exception/);
  }
});

test('the locked package count excludes the root project and rejects unversioned entries', () => {
  assert.equal(lockedPackageCount({packages: {'': {}, 'node_modules/a': {version: '1.0.0'}, 'node_modules/b': {version: '9007199254740991.0.0-rc.1'}}}), 2);
  for (const version of [undefined, 'unknown', ' ', '1.2', '6.2.2-beta..1', '01.2.3', '9007199254740992.0.0', `1.0.0-${'a'.repeat(260)}`]) {
    assert.throws(() => lockedPackageCount({packages: {'': {}, 'node_modules/a': {version}}}), /unversioned/, String(version));
  }
});

test('workflow-command data stays on one line', () => {
  assert.equal(escape('a\n::error::b%\r'), 'a%0A::error::b%25%0D');
});

test('the CLI exit status follows the verdict', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'npm-audit-gate-'));
  const write = (name, value) => {
    const file = path.join(dir, name);
    fs.writeFileSync(file, typeof value === 'string' ? value : JSON.stringify(value));
    return file;
  };
  const lock = write('lock.json', {packages: {'': {}, 'node_modules/css-what': {version: '6.2.2'}, 'node_modules/css-select': {version: '5.2.2'}}});
  const cli = (reportValue, exceptions) => spawnSync(process.execPath,
    [path.join(__dirname, 'npm_audit_gate.cjs'), write('report.json', reportValue), write('policy.json', {exceptions}), lock]).status;
  const far = {...exception, expires: '2999-12-31'};
  assert.equal(cli(report([advisory(ID)]), [far]), 0, 'accepted advisory');
  assert.equal(cli(report([advisory(ID), advisory(OTHER)]), [far]), 1, 'unlisted advisory');
  assert.equal(cli(report([advisory(ID)]), [{...exception, expires: '2000-01-01'}]), 1, 'expired exception');
  assert.equal(cli('not json', [far]), 1, 'malformed report');
  assert.equal(cli({error: {code: 'ENOAUDIT'}}, [far]), 1, 'npm error');
});
