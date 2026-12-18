# 0038: Codex hooks and current hook events

This record adds hook support to the `codex` profile, refreshes the Claude Code event list, and states how tool matchers are carried. It extends [decision 0006](0006-hooks.md), which refused hooks for Codex until its user hook location was confirmed.

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Codex documents its hooks at [learn.chatgpt.com/docs/hooks](https://learn.chatgpt.com/docs/hooks) (read 2026-12-18):

- User hooks live in `$CODEX_HOME/hooks.json` (`~/.codex/hooks.json`); a trusted project's in `.codex/hooks.json`. A `[hooks]` table in `config.toml` is an alternative; when one layer uses both, Codex loads both and warns.
- The file has Claude Code's shape: `{"hooks": {"<Event>": [{"matcher": ..., "hooks": [{"type": "command", "command": ..., "timeout": ...}]}]}}`. Input is snake_case JSON (`tool_name`, `tool_input`); output uses `hookSpecificOutput`, as in Claude Code.
- Events: `SessionStart`, `SessionEnd`, `PreToolUse`, `PermissionRequest`, `PostToolUse`, `PreCompact`, `PostCompact`, `UserPromptSubmit`, `SubagentStart`, `SubagentStop`, `Stop`, `Interrupt`, `PreModelRequest`, `PostModelRequest`. Tool matchers test Codex tool names (`Bash`, `apply_patch`, `mcp__server__tool`).
- Hooks are on by default. Every non-managed hook, user hooks included, runs only after the user trusts it in `/hooks`; trust is tied to the hook's hash, so a new or changed hook is skipped until trusted again. The default timeout is 600 seconds.

Claude Code now defines 35 events ([hooks](https://code.claude.com/docs/en/hooks), read 2026-12-18), including `UserPromptExpansion` (a typed `/skill`), `PostCompact`, and `PermissionDenied`. Decision 0006 knew only the 12 that Copilot CLI maps to, so a library hook on any newer event was dropped as "an event Claude Code lacks".

The skill-context framework needs tool matchers to reach each harness intact: `Skill` on Claude Code's `PostToolUse`, `skill` on Copilot CLI's `postToolUse`, and `Bash` on Codex's `PostToolUse`. Without them its hook would run on every tool call.

## Decision

- **Codex.** The `codex` profile converts each library hook file into `hooks.json` beside `config.toml` (user level) or in `.codex/` (project), with the same rules as Claude Code: entries in `hooks` keyed by event, owned per event array and merged across hook files, user-written events blocking until `--adopt`. camelCase events map to Codex events where Codex has one; events Codex lacks are losses, as for Claude. A missing timeout becomes an explicit 30 seconds, Copilot's default, rather than Codex's 600. A file with `"disableAllHooks": true`, or with nothing Codex can run, is skipped. SkillSinc never writes hooks into `config.toml`.
- **Trust stays with the user.** SkillSinc does not mark hooks trusted. After a sync adds or changes a Codex hook, the user reviews it once in `/hooks`; until then Codex skips it. This is documented rather than reported per run.
- **Events.** The Claude Code target knows all 35 documented events and the Codex target its 14. A PascalCase event the target defines passes through; one it lacks is a loss.
- **Output losses.** An event is reported as reading output differently only when Copilot CLI also runs it and the formats differ (decision 0006's list). Events only Claude Code or Codex runs, such as `UserPromptExpansion` or `PostCompact`, are written for that harness's protocol, so they lose nothing.
- **Matchers.** A `matcher` is always carried as written. On a PascalCase tool event it is exact. On a camelCase tool event it was written for Copilot's tool names and is reported as a loss. Copilot CLI receives the hook file unchanged, matchers included.

## Consequences

- One library can deliver a hook to Claude Code, Copilot CLI, and Codex. Because their tool names differ, a hook that filters by tool ships one file per harness and routes each file to its destination; [`examples/organization-library`](../../examples/organization-library) does this.
- `PostToolUse` and `UserPromptSubmit` hooks still need `allow_lossy` for Claude Code and Codex, because Copilot CLI reads their output differently. A hook written for each harness's own protocol, as skill-context's is, loses nothing in practice; the route states that acceptance.
- Codex users see a one-time trust prompt per new or changed hook. An organization that changes its hook command (for example, a new pinned version) triggers it again.
- Codex hooks inside plugins remain a loss until plugin hook expansion is designed (decision 0005).
