# Roadmap

This is the prioritized list of work after the 2026-10 rebuild, with enough context for someone new to start any item. Scope decisions behind it are in [decision 0001](../decisions/0001-rebuild-scope.md).

## Status

| Area                                                  | State                                                                                                                            |
| ----------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| CLI (`init`, `plan`, `sync`, `profiles`, `harnesses`) | Complete, tested                                                                                                                 |
| Profiles                                              | `claude`, `copilot`, `vscode`, `codex`, `agents`, `generic`                                                                      |
| MCP servers                                           | Claude Code, Copilot CLI, VS Code, Codex; see the [gap list](gap-list.md)                                                        |
| Harness locations                                     | Verified on Windows on 2026-10-21 for Claude Code, Copilot CLI, and Codex; see [harness profiles](../guides/harness-profiles.md) |
| Releases                                              | Automated with release-please; see [releasing](../guides/releasing.md)                                                           |

Published releases are alpha releases for developers. The test matrix covers
Windows, macOS, and Linux filesystem and CLI behavior; it does not establish
that every harness discovers or applies the generated content on each OS.

## Next

1. **Remaining native checks.** Confirm that VS Code lists synced instructions, agents, and prompts, and that a Claude rule with `paths` loads only for matching files. Then test on macOS and Linux. Record the results under each profile's "Verified" note in [harness profiles](../guides/harness-profiles.md). Codex loading the `AGENTS.md` block was confirmed on Windows on 2026-11-25.
2. **Content diff in `plan`.** `plan --diff` printing a unified diff per changed file (and for the managed block) so users can review updates, not just paths.

## Later

- **APM dependency resolution.** Phase 2 of [decision 0030](../decisions/0030-apm-sources.md): an `apm` source type that resolves `dependencies.apm` (transitive packages, semver tags, single-file dependencies) with a lock under `$XDG_STATE_HOME/skillsinc/apm/`. Start only after `"format": "apm"` has been used on real packages.
- **Codex hooks.** Waiting until Codex's user hook location is confirmed; see gap 2 in the [gap list](gap-list.md).
- **More profiles.** Cursor (`~/.cursor`), Gemini CLI (`~/.gemini`), OpenCode (`~/.config/opencode`). Each is one class plus tests; verify locations against vendor docs.
- **Project-scope destinations.** Writing into a repository's `.github/` or `.claude/` folders. Profiles currently assume user-level folders.
- **`skillsinc release <destination>`.** Drop a destination's manifest deliberately (today: delete the manifest file by hand, as the error message explains).

## Not planned

Watch mode, OS login services, and transformation plugins. See [decision 0001](../decisions/0001-rebuild-scope.md); reinstating any of them needs a new decision record. Git source fetching was reinstated by [decision 0019](../decisions/0019-remote-git-sources.md).
