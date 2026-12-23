# 0039: Copied plugins and the Agent Plugins format

This record lets a route deliver a plugin as a whole folder, and makes expansion read the open Agent Plugins format. It is for anyone extending plugin support or adding a harness.

- **Status:** Accepted
- **Date:** 2026-12-23
- **Amends:** [0005](0005-plugins-expand-into-kinds.md) (expansion is no longer the only mode), [0037](0037-files-kind-and-profile.md) (a `files` destination also holds copied plugins)

## Context

Expansion drops what no kind carries. A Claude Code mod is a plugin whose value is code in `hooks/`, so it expands into nothing. The `files` kind could carry such a folder only with a second source, a fake `layout`, and a changed `exclude`, and never into `~/.claude/skills`, where a `claude` destination already writes.

[Decision 0005](0005-plugins-expand-into-kinds.md) rejected a local marketplace because the harness runs its own cached copy, which SkillSinc cannot see or own. How a harness loads a plain folder differs (vendor docs, 2026-12-23):

| Harness     | Loads a plugin from a plain folder                                                                                                             |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| Claude Code | [In place](https://code.claude.com/docs/en/plugins/loading): `~/.claude/skills/<plugin>/` always, any folder through `CLAUDE_CODE_PLUGIN_DIRS` |
| VS Code     | Folders listed in [`chat.pluginLocations`](https://code.visualstudio.com/docs/agents/reference/agent-plugin-reference) (experimental)          |
| Copilot CLI | [`--plugin-dir`](https://docs.github.com/en/copilot/how-tos/copilot-sdk/features/plugin-directories) at each start                             |
| Codex       | Never: it runs [the copy in its cache](https://developers.openai.com/plugins/build/plugins.md), installed from a marketplace                   |

Where a folder loads in place, SkillSinc owns the files that run, so the objection does not apply.

Separately, [Agent Plugins](https://agent-plugins.org/specification) 1.x is an open format that several vendors read. It fixes a root `plugin.json`, `skills/`, and `mcp.json`. Expansion read only Claude Code's layout, so it missed those servers and reported the manifest as a loss.

## Decision

- **A route chooses.** `routes[].plugins` is `"expand"` (the default) or `"copy"`. Routes already choose what goes where and which losses are acceptable, and one destination can then expand skills-only plugins and copy a mod. A per-destination switch could not. Plugins in Claude Code's layout expand exactly as before without the key.
- **One neutral item.** A copied plugin is one item of the kind `plugins`, selector `plugins/<plugin>`. Any known manifest location marks a folder as a plugin, whoever defined it. The profile, not the reader, knows which manifest its harness needs and where the folder goes.
- **Placement.** `claude` writes `skills/<plugin>/` and requires `.claude-plugin/plugin.json`, without which Claude Code ignores the folder. `files` writes `<path>/<plugin>/` and `generic` writes `plugins/<plugin>/`. Other profiles refuse, naming the alternatives. There is no separate profile for plugin folders, since `files` already means "copy without understanding".
- **Copied means unchanged.** There are no losses and no refusal for `${CLAUDE_PLUGIN_ROOT}`, which resolves in a real plugin. The source's `exclude` still applies, except to manifests, `.mcp.json`, and `.lsp.json`, which the default hidden-file pattern would drop without a trace. SkillSinc adds no missing manifest: that would be a conversion.
- **Refusals.** A folder with no manifest is skipped, because nothing would load it. So is one with `${secret:NAME}` in a manifest or server file, because a copy cannot resolve it, and an APM package's servers when the source's `mcp` is false.
- **Copy wins.** A plugin reaches a destination in one form. If one route copies it there, no other route expands it there.
- **A copied folder has one owner.** Any other item, or nested `files` destination, that would write inside it blocks the destination, ignoring letter case and even when the files are identical. Only the same plugin from another source may share it. The state records which folders were copied as plugins, so a nested destination is refused inside one an earlier sync copied, too. Otherwise a plugin and a skill with one name would merge in `skills/<name>/`.
- **Relocated components.** A manifest that moves its components still cannot be expanded. When a route copies from the source, that failure blocks only the destinations of routes that would expand the plugin, whatever they include, because the items it would have given them are unknown. Excluding `plugins/<plugin>/*` clears it.
- **Settings stay the user's.** SkillSinc never writes `CLAUDE_CODE_PLUGIN_DIRS`, `enabledPlugins`, or `chat.pluginLocations`; the guide lists them.
- **Open format by schema.** A root `plugin.json` is read as Agent Plugins only if its `$schema` is a 1.x one, since Copilot CLI keeps a different manifest at that path. `mcp.json` then supplies the servers and wins over a vendor's `.mcp.json`. Vendor `extensions`, vendor folders, and hooks stay visible losses. This needs no opt-in: a route that takes MCP servers already takes any `.mcp.json` a library adds, so `mcp.json` crosses no new trust boundary. It does mean that an upgrade can deliver servers that were a loss before, which the release notes must say.

## Consequences

- A mod reaches Claude Code from the same library and route table as everything else, with ownership, drift detection, and removal.
- A copied plugin works only where its code does. `"copy"` moves files between machines, not between harnesses.
- A copied plugin's code runs in the harness, so copying from a remote source trusts its future commits. The route key is the opt-in.
- Files are replaced one at a time, so a harness that reloads plugins during a sync can briefly see a mix of versions.
- Claude Code does not install a plugin's npm dependencies when it loads a folder in place; such a plugin must bundle them.
- Codex still needs a marketplace to run a whole plugin. That stays behind its own decision.
