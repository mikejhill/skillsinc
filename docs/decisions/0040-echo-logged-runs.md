# 0040: `--echo` lets a logged run also print

This record is for anyone changing how unattended runs report, or wondering why `--log-file` alone prints nothing.

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

`--log-file` sends the report and diagnostics to a file *instead of* printing them, so a run can keep its own log or be visible to whatever started it, not both. Schedulers, service wrappers, CI jobs, and scripts commonly capture a program's output to show or store it; for a logged SkillSinc run they captured nothing. Every installed schedule except systemd's was affected, because `schedule install` passes `--log-file`.

## Decision

- **`plan` and `sync` accept `--echo`:** with `--log-file`, the run also prints what it would print without a log: the report to stdout, diagnostics to stderr. The log is unchanged. Without `--log-file` the flag changes nothing.
- **`--log-file` alone stays silent.** Printing by default would change every existing caller; for example, existing crontab lines would start sending mail on every run.
- **Installed jobs that write a log also echo, unless printing has a side effect.** SkillSinc does not track which schedulers display output: one that ignores it loses nothing, and one that captures it, now or later, has something to show. Cron is the exception, because it mails whatever a job prints. Systemd jobs write no log and already print to the journal.
- **The copy is UTF-8 and flushed on every write.** Redirected output on Windows otherwise uses the ANSI code page, which cannot encode every name.
- **The copy never fails a run.** A windowless process (`pythonw.exe`) has no standard streams unless they are redirected, and a reader can go away. Either ends the copy; the sync, its log, and its exit code are unaffected.

## Consequences

- Jobs installed by an older version keep logging only, until `skillsinc schedule install` runs again.
- An older SkillSinc rejects `--echo` as a usage error, so reinstall the job after a downgrade. Where PCs share a scheduler's configuration, upgrade each PC before installing its job.
