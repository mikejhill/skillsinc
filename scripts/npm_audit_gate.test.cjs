'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {evaluate} = require('./npm_audit_gate.cjs');

const ID = 'GHSA-4x64-245j-54h4';
const OTHER = 'GHSA-2xp8-p559-r942';
const exception = {id: ID, expires: '2027-03-14', reason: 'release-only tool'};

function report(...entries) {
  const vulnerabilities = {'node-html-parser': {severity: 'moderate', via: ['css-select']}};
  for (const [id, severity = 'moderate', name = 'css-what'] of entries) {
    vulnerabilities[name] = {severity, via: [...(vulnerabilities[name]?.via ?? []),
      {source: 1, name, title: `advisory ${id}`, url: `https://github.com/advisories/${id}`, severity}]};
  }
  return {auditReportVersion: 2, vulnerabilities};
}

test('a listed advisory passes before its expiry date', () => {
  const result = evaluate(report([ID]), [exception], '2027-03-14');
  assert.deepEqual(result.failures, []);
  assert.deepEqual(result.expired, []);
  assert.equal(result.excepted[0].id, ID);
});

test('a listed advisory fails after its expiry date', () => {
  const result = evaluate(report([ID]), [exception], '2027-03-15');
  assert.equal(result.expired[0].id, ID);
});

test('an unlisted moderate advisory fails', () => {
  const result = evaluate(report([ID], [OTHER]), [exception], '2026-12-14');
  assert.deepEqual(result.failures.map(a => a.id), [OTHER]);
});

test('a low advisory stays below the threshold', () => {
  const result = evaluate(report(['GHSA-3924-r96c-gp9w', 'low', 'minimatch']), [], '2026-12-14');
  assert.deepEqual(result.failures, []);
});

test('an exception that matches nothing is reported as unused', () => {
  assert.deepEqual(evaluate(report(), [exception], '2026-12-14').unused, [ID]);
});

test('a report without vulnerabilities, such as an npm error, fails closed', () => {
  assert.throws(() => evaluate({error: {code: 'ENOAUDIT'}}, [], '2026-12-14'), /did not produce a report/);
});

test('an exception without a reason or a valid date is rejected', () => {
  assert.throws(() => evaluate(report(), [{id: ID, expires: '2027-03-14'}], '2026-12-14'), /Invalid exception/);
  assert.throws(() => evaluate(report(), [{...exception, expires: 'soon'}], '2026-12-14'), /Invalid exception/);
});
