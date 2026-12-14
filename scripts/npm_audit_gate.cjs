'use strict';

// Gate the release-tool `npm audit --json` report. Every moderate or higher advisory
// fails unless .github/release-tools/audit-exceptions.json accepts that exact GHSA ID
// for that exact package with an expiry date that has not passed. The report is
// validated strictly: anything the gate cannot fully account for fails closed.
const fs = require('node:fs');

const LEVELS = {info: 0, low: 1, moderate: 2, high: 3, critical: 4};
const GHSA_ID = /^GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}$/;
const ADVISORY_URL = /^https:\/\/github\.com\/advisories\/(GHSA(?:-[23456789cfghjmpqrvwx]{4}){3})$/;
// The SemVer 2.0.0 grammar (semver.org), which npm's parser follows in strict mode.
const SEMVER = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$/;
const plainObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const level = severity => {
  if (typeof severity !== 'string' || !Object.hasOwn(LEVELS, severity)) throw new Error(`Unknown severity: ${JSON.stringify(severity)}`);
  return LEVELS[severity];
};

function realDate(text) {
  if (typeof text !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(text)) return false;
  const date = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === text;
}

// Return one record per advisory occurrence, after checking that the report covers
// every locked package and that every vulnerable package resolves to concrete
// advisories that explain its severity. `id` is null unless the advisory URL is
// exactly a GitHub advisory, and only an exact ID can match an exception.
function advisories(report, lockedPackages) {
  if (!plainObject(report) || Object.hasOwn(report, 'error') || report.auditReportVersion !== 2
      || !plainObject(report.vulnerabilities) || !plainObject(report.metadata?.vulnerabilities)
      || !plainObject(report.metadata?.dependencies)) {
    throw new Error(`npm audit did not produce a version 2 report: ${JSON.stringify(report?.error ?? report)?.slice(0, 500)}`);
  }
  const counters = report.metadata.dependencies;
  for (const key of ['prod', 'dev', 'optional', 'peer', 'peerOptional', 'total']) {
    if (!Number.isSafeInteger(counters[key]) || counters[key] < 0) throw new Error(`Report dependency counter ${key} is invalid`);
  }
  const covered = counters.total;
  if (!Number.isSafeInteger(covered) || covered < 1 || covered !== lockedPackages) {
    throw new Error(`npm audit covered ${covered} packages, but the lockfile holds ${lockedPackages}`);
  }
  const vulnerabilities = report.vulnerabilities;
  const names = Object.keys(vulnerabilities);
  const counts = {info: 0, low: 0, moderate: 0, high: 0, critical: 0};
  const occurrences = [];
  for (const name of names) {
    const vulnerability = vulnerabilities[name];
    if (!plainObject(vulnerability) || vulnerability.name !== name) throw new Error(`Malformed entry for ${name}`);
    level(vulnerability.severity);
    counts[vulnerability.severity] += 1;
    if (!Array.isArray(vulnerability.via) || vulnerability.via.length === 0) {
      throw new Error(`${name} lists no advisory or dependency path`);
    }
    if (!Array.isArray(vulnerability.effects)) throw new Error(`${name} has no effects list`);
    for (const effect of vulnerability.effects) {
      if (typeof effect !== 'string' || !Object.hasOwn(vulnerabilities, effect)
          || !Array.isArray(vulnerabilities[effect].via) || !vulnerabilities[effect].via.includes(name)) {
        throw new Error(`${name} affects ${JSON.stringify(effect)}, which does not list ${name} as a cause`);
      }
    }
    for (const via of vulnerability.via) {
      if (typeof via === 'string') {
        if (!Object.hasOwn(vulnerabilities, via)) throw new Error(`${name} refers to ${via}, which the report does not list`);
        continue;
      }
      if (!plainObject(via) || via.name !== name || via.dependency !== name) throw new Error(`${name} has a malformed advisory: ${JSON.stringify(via)}`);
      level(via.severity);
      const id = ADVISORY_URL.exec(typeof via.url === 'string' ? via.url : '')?.[1] ?? null;
      occurrences.push({id, url: String(via.url ?? ''), package: name, severity: via.severity, title: String(via.title ?? '')});
    }
  }
  const metadata = report.metadata.vulnerabilities;
  for (const [severity, count] of Object.entries(counts)) {
    if (metadata[severity] !== count) throw new Error(`Report metadata counts ${metadata[severity]} ${severity}, entries count ${count}`);
  }
  if (metadata.total !== names.length) throw new Error(`Report metadata total ${metadata.total} differs from ${names.length} entries`);

  // A package is at least as severe as its own advisories, and needs one path of packages
  // at least as severe as itself that ends at a concrete advisory of that severity, so
  // packages that cite each other or pass through a milder package explain nothing.
  // npm may rate a parent below its child, so a lower parent is allowed.
  const supported = (name, min, seen = new Set()) => {
    if (seen.has(name)) return false;
    seen.add(name);
    return vulnerabilities[name].via.some(via => typeof via === 'string'
      ? level(vulnerabilities[via].severity) >= min && supported(via, min, seen)
      : level(via.severity) >= min);
  };
  for (const name of names) {
    const own = Math.max(-1, ...vulnerabilities[name].via.filter(via => typeof via !== 'string').map(via => level(via.severity)));
    const severity = level(vulnerabilities[name].severity);
    if (severity < own || !supported(name, severity)) {
      throw new Error(`${name} is ${vulnerabilities[name].severity}, which its advisories do not explain`);
    }
  }
  return occurrences;
}

function evaluate(report, exceptions, today, lockedPackages, threshold = 'moderate') {
  if (!Array.isArray(exceptions) || !realDate(today)) throw new Error('Invalid exceptions list or date');
  const accepted = new Map();
  for (const entry of exceptions) {
    if (!plainObject(entry) || typeof entry.id !== 'string' || !GHSA_ID.test(entry.id) || typeof entry.package !== 'string'
        || !entry.package || !realDate(entry.expires) || typeof entry.reason !== 'string' || !entry.reason.trim()) {
      throw new Error(`Invalid exception entry: ${JSON.stringify(entry)}`);
    }
    accepted.set(`${entry.id} ${entry.package}`, entry);
  }
  const result = {failures: [], excepted: [], expired: [], unused: []};
  const used = new Set();
  for (const advisory of advisories(report, lockedPackages)) {
    if (level(advisory.severity) < level(threshold)) continue;
    const key = `${advisory.id} ${advisory.package}`;
    const entry = advisory.id === null ? undefined : accepted.get(key);
    if (!entry) { result.failures.push(advisory); continue; }
    used.add(key);
    (entry.expires < today ? result.expired : result.excepted).push({...advisory, expires: entry.expires});
  }
  result.unused = [...accepted.keys()].filter(key => !used.has(key));
  return result;
}

// Workflow-command data must stay on one line, or a crafted title could add a command.
const escape = text => String(text).replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');

// npm audit counts every installed package of the lockfile, not the root project, but
// sends only versioned packages to the advisory service: every entry must have one.
function lockedPackageCount(lockfile) {
  if (!plainObject(lockfile?.packages)) throw new Error('The lockfile has no packages map');
  const entries = Object.entries(lockfile.packages).filter(([path]) => path !== '');
  const unversioned = entries.filter(([, entry]) => !plainObject(entry) || typeof entry.version !== 'string'
    || entry.version.length > 256 || !SEMVER.test(entry.version)
    || entry.version.split(/[-+]/)[0].split('.').some(part => !Number.isSafeInteger(Number(part))));
  if (unversioned.length) throw new Error(`The audit cannot check unversioned lockfile entries: ${unversioned.map(([path]) => path).join(', ')}`);
  return entries.length;
}

function main([reportPath, exceptionsPath, lockfilePath]) {
  const read = path => JSON.parse(fs.readFileSync(path, 'utf8'));
  const {exceptions} = read(exceptionsPath);
  const today = new Date().toISOString().slice(0, 10);
  const result = evaluate(read(reportPath), exceptions, today, lockedPackageCount(read(lockfilePath)));
  // Advisory titles are third-party text: print them only as escaped annotation data.
  const line = a => escape(`${a.id ?? a.url} ${a.package} (${a.severity}): ${a.title}`);
  for (const a of result.excepted) console.log(`::notice::Accepted until ${a.expires}: ${line(a)}`);
  for (const key of result.unused) console.log(`::warning::Exception ${escape(key)} no longer matches any advisory; remove it.`);
  for (const a of result.expired) console.log(`::error::Exception expired on ${a.expires}: ${line(a)}`);
  for (const a of result.failures) console.log(`::error::${line(a)}`);
  return result.failures.length + result.expired.length === 0 ? 0 : 1;
}

module.exports = {advisories, evaluate, escape, lockedPackageCount};

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.log(`::error::${escape(error.message)}`);
    process.exitCode = 1;
  }
}
