'use strict';

// Gate the release-tool `npm audit --json` report: every moderate or higher advisory
// fails the check unless .github/release-tools/audit-exceptions.json lists its GHSA ID
// with an expiry date that has not passed. Expired or unlisted advisories fail.
const fs = require('node:fs');

const LEVELS = {info: 0, low: 1, moderate: 2, high: 3, critical: 4};
const GHSA = /GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

function advisories(report) {
  if (!report || typeof report !== 'object' || report.error || !report.vulnerabilities) {
    throw new Error(`npm audit did not produce a report: ${JSON.stringify(report?.error ?? report)}`);
  }
  const found = new Map();
  for (const [name, vulnerability] of Object.entries(report.vulnerabilities)) {
    for (const via of vulnerability.via ?? []) {
      if (typeof via !== 'object') continue; // Propagated through another package.
      const id = GHSA.exec(via.url ?? '')?.[0] ?? `npm-${via.source}`;
      found.set(id, {id, package: via.name ?? name, severity: via.severity, title: via.title});
    }
  }
  return [...found.values()];
}

function evaluate(report, exceptions, today, threshold = 'moderate') {
  const byId = new Map();
  for (const entry of exceptions) {
    if (!GHSA.test(entry.id ?? '') || !DATE.test(entry.expires ?? '') || !entry.reason) {
      throw new Error(`Invalid exception entry: ${JSON.stringify(entry)}`);
    }
    byId.set(entry.id, entry);
  }
  const result = {failures: [], excepted: [], expired: [], unused: []};
  const seen = new Set();
  for (const advisory of advisories(report)) {
    if ((LEVELS[advisory.severity] ?? LEVELS.critical) < LEVELS[threshold]) continue;
    const entry = byId.get(advisory.id);
    seen.add(advisory.id);
    if (!entry) result.failures.push(advisory);
    else if (entry.expires < today) result.expired.push({...advisory, expires: entry.expires});
    else result.excepted.push({...advisory, expires: entry.expires});
  }
  result.unused = [...byId.keys()].filter(id => !seen.has(id));
  return result;
}

function main([reportPath, exceptionsPath]) {
  const report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
  const {exceptions} = JSON.parse(fs.readFileSync(exceptionsPath, 'utf8'));
  const today = new Date().toISOString().slice(0, 10);
  const result = evaluate(report, exceptions, today);
  const line = a => `${a.id} ${a.package} (${a.severity}): ${a.title}`;
  for (const a of result.excepted) console.log(`Accepted until ${a.expires}: ${line(a)}`);
  for (const id of result.unused) console.log(`::warning::Exception ${id} no longer matches any advisory; remove it.`);
  for (const a of result.expired) console.log(`::error::Exception expired on ${a.expires}: ${line(a)}`);
  for (const a of result.failures) console.log(`::error::${line(a)}`);
  return result.failures.length + result.expired.length === 0 ? 0 : 1;
}

module.exports = {advisories, evaluate};

if (require.main === module) process.exitCode = main(process.argv.slice(2));
