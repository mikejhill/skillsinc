# 0040: `--echo` prints a logged run, and only Hotkit schedules use it

This record is for anyone changing how scheduled runs report, or wondering why `--log-file` alone prints nothing.

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

`--log-file` sends the report and diagnostics to a file instead of printing them. Hotkit's Schedules window can show what a program prints, but its SkillSinc entry ([decision 0035](0035-hotkit-schedule.md)) runs with `--log-file`, so there was nothing to show.

## Decision

- **`plan` and `sync` accept `--echo`:** with `--log-file`, the run also prints what it would print without a log: the report to stdout, diagnostics to stderr. The log is unchanged. Without `--log-file` the flag changes nothing.
- **Only the Hotkit backend adds it.** `--log-file` alone stays silent, because cron mails whatever a job prints and existing crontab lines would start sending mail on every run. The other schedulers either show no output or keep it themselves.
- **The copy is UTF-8 and flushed on every write.** Redirected output on Windows otherwise uses the ANSI code page, which cannot encode every name.
- **The copy never fails a run.** `pythonw.exe` has no standard streams unless they are redirected, and a reader can go away. Either ends the copy; the sync, its log, and its exit code are unaffected.

## Consequences

- Entries installed by an older version keep logging only, until `skillsinc schedule install --scheduler hotkit` runs again.
- An older SkillSinc rejects `--echo` as a usage error, so upgrade a PC before installing its entry, and reinstall the entry after a downgrade.
