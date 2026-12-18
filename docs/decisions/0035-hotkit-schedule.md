# 0035: `skillsinc schedule` can register sync as a Hotkit schedule

This record is for anyone changing the Hotkit scheduler backend, or wondering why SkillSinc edits another program's configuration file.

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

[Hotkit](https://github.com/mikejhill/hotkit) is a Windows AutoHotkey app whose `config.json` has a `schedules` array: actions run every interval, on cron times, or on events such as startup and resume, with a Schedules window that lists every schedule, its next runs, and its last 25 results. Mike asked for SkillSinc sync to run there instead of in Task Scheduler, so one window shows every recurring job on the machine. Hotkit's config folder is often shared between PCs (Mike's syncs through OneDrive), while the SkillSinc interpreter path belongs to one machine.

## Decision

- **`--scheduler hotkit`** on `schedule install|remove|status`. It is never chosen by default: Task Scheduler stays the Windows default, since not every Windows user runs Hotkit.
- **One entry per machine.** The entry is named `SkillSinc sync (<COMPUTERNAME>)` and carries `"machines": ["<COMPUTERNAME>"]`, so a shared config holds one entry per PC, each PC runs only its own, and install, status, and remove touch only this machine's entry. Names match ignoring case, as Hotkit compares them.
- **The entry runs `run.wait` with `Hide`**, every interval, and on `startup` and `resume` after a 30-second `delay` (Task Scheduler's logon trigger and start-when-available). `run.wait` makes Hotkit skip a trigger while the previous run is still going, and records a non-zero exit as a failed run in its Schedules window. Intervals above Hotkit's 24-day `every` limit are refused.
- **Edits are spliced into the JSONC text**, as for VS Code's `mcp.json`: install replaces this machine's entry or appends one (adding `schedules` if missing), remove deletes the entry, and every other byte, comments and trailing commas included, stays. The file is replaced atomically and only if it did not change since it was read. Hotkit reloads its config when the file changes, so no command is needed.
- **Config folder lookup matches Hotkit:** `HOTKIT_CONFIG_DIR`, then `XDG_CONFIG_HOME\hotkit`, then `~\.config\hotkit`. A Hotkit started with `--config-dir` needs `HOTKIT_CONFIG_DIR` set for `schedule` too. Install refuses when no `config.json` exists there.
- **Status** reads the entry from `config.json` and the newest run from Hotkit's machine-local `%LOCALAPPDATA%\hotkit\schedules.json`.

## Consequences

- Scheduled runs only happen while Hotkit is running. Switching schedulers is two commands: `schedule remove` (Task Scheduler) and `schedule install --scheduler hotkit`.
- Hotkit starts the job with its own environment, so variables follow the same rule as Task Scheduler: save them as user variables.
- Hotkit restarts whenever `config.json` changes, so with a shared config folder an install or removal on one PC also restarts Hotkit on the others. A sync already started there keeps running as its own process; only Hotkit's record of that run ends as *Interrupted*.
- Hotkit expands `%NAME%` in `run.wait` commands, so an interpreter or log path that literally contains `%` is altered; use Task Scheduler on such a machine.
- The backend depends on Hotkit's schedule format (`every`, `on`, `delay`, `machines`, `run.wait`, `schedules.json` history). A change there needs a matching change here.
