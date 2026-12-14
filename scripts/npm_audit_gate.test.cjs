'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {evaluate, escape} = require('./npm_audit_gate.cjs');

const ID = 'GHSA-4x64-245j-54h4';
const OTHER = 'GHSA-2xp8-p559-r942';
const TODAY = '2026-12-14';
const exception = {id: ID, package: 'css-what', expires: '2027-03-14', reason: 'release-only tool'};

function advisory(id, severity = 'moderate', name = 'css-what') {
  return {source: 1, name, dependency: name, title: `advisory ${id}`, url: `https://github.com/advisories/${id}`, severity};
}

// Build a report the way npm does: css-what holds the advisories, and the packages
// above it reach them through string references, inheriting the highest severity.
function report(advisories) {
  const top = advisories.reduce((max, a) => ['low', 'moderate', 'high', 'critical'].indexOf(a.severity)
    > ['low', 'moderate', 'high', 'critical'].indexOf(max) ? a.severity : max, 'low');
  const vulnerabilities = {};
  if (advisories.length) {
    vulnerabilities['css-what'] = {name: 'css-what', severity: top, via: advisories};
    vulnerabilities['css-select'] = {name: 'css-select', severity: top, via: ['css-what']};
  }
  return withMetadata({auditReportVersion: 2, vulnerabilities});
}

function withMetadata(value) {
  const counts = {info: 0, low: 0, moderate: 0, high: 0, critical: 0};
  for (const v of Object.values(value.vulnerabilities)) counts[v.severity] += 1;
  return {...value, metadata: {vulnerabilities: {...counts, total: Object.keys(value.vulnerabilities).length}}};
}

test('a listed advisory passes until its expiry date and fails after it', () => {
  const current = evaluate(report([advisory(ID)]), [exception], '2027-03-14');
  assert.deepEqual([current.failures, current.expired, current.excepted.map(a => a.id)], [[], [], [ID]]);
  assert.deepEqual(evaluate(report([advisory(ID)]), [exception], '2027-03-15').expired.map(a => a.id), [ID]);
});

test('an unlisted moderate advisory fails', () => {
  assert.deepEqual(evaluate(report([advisory(ID), advisory(OTHER)]), [exception], TODAY).failures.map(a => a.id), [OTHER]);
});

test('an exception for the same ID in another package does not apply', () => {
  const result = evaluate(report([advisory(ID)]), [{...exception, package: 'css-select'}], TODAY);
  assert.deepEqual(result.failures.map(a => a.id), [ID]);
});

test('a low advisory stays below the threshold', () => {
  assert.deepEqual(evaluate(report([advisory(OTHER, 'low')]), [], TODAY).failures, []);
});

test('a high occurrence still fails when a low one shares its ID', () => {
  const both = report([advisory(OTHER, 'high'), advisory(OTHER, 'low')]);
  assert.deepEqual(evaluate(both, [], TODAY).failures.map(a => a.severity), ['high']);
});

test('an exception that matches nothing is reported as unused', () => {
  assert.deepEqual(evaluate(report([]), [exception], TODAY).unused, [`${ID} css-what`]);
});

test('malformed reports fail closed', () => {
  const cases = {
    'npm error': {error: {code: 'ENOAUDIT'}},
    'array of vulnerabilities': {...report([]), vulnerabilities: []},
    'metadata disagrees': {...report([]), metadata: {vulnerabilities: {info: 0, low: 0, moderate: 0, high: 1, critical: 0, total: 1}}},
    'package without via': withMetadata({auditReportVersion: 2, vulnerabilities: {x: {name: 'x', severity: 'high', via: []}}}),
    'dangling reference': withMetadata({auditReportVersion: 2, vulnerabilities: {x: {name: 'x', severity: 'high', via: ['gone']}}}),
    'severity not explained': withMetadata({auditReportVersion: 2, vulnerabilities: {
      x: {name: 'x', severity: 'high', via: ['y']}, y: {name: 'y', severity: 'low', via: [advisory(OTHER, 'low', 'y')]}}}),
    'advisory URL with extra text': report([{...advisory(OTHER), url: `https://example.com/?ref=${ID}`}]),
    'missing severity': report([{...advisory(ID), severity: undefined}]),
  };
  for (const [name, value] of Object.entries(cases)) {
    assert.throws(() => evaluate(value, [exception], TODAY), Error, name);
  }
});

test('invalid exception entries are rejected', () => {
  for (const entry of [{...exception, reason: ''}, {...exception, expires: '2027-13-14'},
    {...exception, expires: '2027-02-30'}, {...exception, package: undefined}]) {
    assert.throws(() => evaluate(report([]), [entry], TODAY), /Invalid exception/);
  }
});

test('workflow-command data stays on one line', () => {
  assert.equal(escape('a\n::error::b%\r'), 'a%0A::error::b%25%0D');
});
