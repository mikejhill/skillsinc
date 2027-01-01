# SkillSinc

<!-- Generated from README.md by scripts/pypi_readme.py; do not edit. -->

<!-- markdownlint-disable MD033 -->
![SkillSinc](https://raw.githubusercontent.com/mikejhill/skillsinc/main/docs/brand/wordmark-light.png)
<!-- markdownlint-enable MD033 -->

[![CI](https://github.com/mikejhill/skillsinc/actions/workflows/ci.yml/badge.svg)](https://github.com/mikejhill/skillsinc/actions/workflows/ci.yml)
[![Release](https://github.com/mikejhill/skillsinc/actions/workflows/release.yml/badge.svg)](https://github.com/mikejhill/skillsinc/actions/workflows/release.yml)
[![PyPI](https://img.shields.io/pypi/v/skillsinc)](https://pypi.org/project/skillsinc/)
[![License](https://img.shields.io/github/license/mikejhill/skillsinc)](https://github.com/mikejhill/skillsinc/blob/main/LICENSE)

Write your agent skills, instructions, agents, prompts, MCP servers, reference files, hooks, and other files once. SkillSinc copies them into Claude Code, GitHub Copilot, VS Code, Codex, and the shared `~/.agents` folder, converting formats where it must and saying so when a conversion loses something.

It replaces hand-copying, symlinks, and per-tool sync scripts with a plan of the file actions a sync would perform.

SkillSinc is **alpha software for developers**. Automated tests cover Windows,
macOS, and Linux; native harness verification is partial. Review the
[verified behavior and remaining checks](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/harness-profiles.md), keep
your source library versioned, and inspect a plan before enabling scheduled sync.

## How it works

![How it works](https://raw.githubusercontent.com/mikejhill/skillsinc/main/docs/assets/how-it-works.svg)

- **Your library is the source of truth.** A sync makes each destination match it: new items are added, changed items updated, removed items deleted.
- **SkillSinc only touches what it wrote.** It records every file it owns. An existing file it did not write blocks that destination until you review it and pass `--adopt`.
- **Nothing is written without a plan.** `skillsinc plan` previews current file actions; `skillsinc sync` calculates a fresh plan and checks files again before applying it.
- **Lossy conversions are opt-in.** If a harness cannot represent a field (for example, Claude ignores Copilot `tools` lists), the item is skipped until the route sets `allow_lossy = true`.
- **A broken source never deletes anything.** If a library cannot be read completely, its destinations are left untouched.
- **Pick only what you want.** From 0.6.0, a source's `include` selectors take just the named skills (or other resources) from a library or GitHub repository. [Select specific resources](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#select-specific-resources).
- **Share settings between machines.** A configuration can [include](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#includes) others and hold only what differs on this machine.
- **Per-project syncs.** From 0.6.0, a repository's `.config/skillsinc/config.json` syncs chosen resources into that repository's `.claude/`, `.github/`, `AGENTS.md`, and `.mcp.json`, with its own state; run it from a task such as `poe sync-skills`. [Project configurations](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/projects.md).
- **Removing a destination cleans it up.** From 0.6.0, a destination deleted from the configuration has its managed output removed on the next sync, like Terraform destroying a resource removed from its configuration.
- **Disable resources without deleting originals.** From 0.4.0, a source's `disabled` selectors suppress items across every route. [Preview cleanup and preserve local edits](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#disable-resources-while-preserving-their-sources) before syncing.

## Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install skillsinc
```

This installs the latest published release. Run `skillsinc --version` to check
your installation and `uv tool upgrade skillsinc` to update it. The documentation
on `main` can describe unreleased features; consult the matching
[release tag](https://github.com/mikejhill/skillsinc/releases) for your version.

## Quick start

1. Write a configuration. It enables a destination for every harness folder found on this machine and creates an empty library at `~/.config/skillsinc/library` (`$XDG_CONFIG_HOME/skillsinc/library`). Pass `--source DIR` to use an existing library instead:

    ```bash
    skillsinc init
    ```

    Starting with 0.3.0, detecting Codex or VS Code also enables the shared
    `agents` destination for skill discovery, even when `~/.agents` does not
    exist yet. For older releases, add that destination and route skills to it
    in the [configuration](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md). Destination folders
    are created only when you explicitly sync.

    Optionally use `skillsinc init --with-guidance` to add a SkillSinc skill and
    always-on instruction to the library (**requires 0.3.0 or later**). They tell
    assistants to author shared
    guidance at its source and distribute it through SkillSinc. You own and can
    edit both files; differing existing files are never overwritten, even with
    `--force`. Nothing is synced, scheduled, or committed to Git by `init`.

2. Preview the changes:

    ```bash
    skillsinc plan
    ```

    Plans show paths, actions, conflicts, and conversion losses. They do not
    display content diffs; review your source changes separately before syncing.

3. Apply them:

    ```bash
    skillsinc sync
    ```

4. Optionally keep destinations in sync on a schedule (Task Scheduler or a Hotkit schedule on Windows, launchd on macOS, a systemd user timer or cron on Linux). Manual `skillsinc sync` remains supported:

    ```bash
    skillsinc schedule install --interval 5m
    ```

    Installing the package cannot register this for you; run it once per machine. `skillsinc schedule status` shows the last result and `skillsinc schedule remove` undoes it. See [scheduling](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/scheduling.md). An overlapping run exits without writing.

## Library layout

The layout matches GitHub Copilot's file conventions, so an existing Copilot library works unchanged:

```text
my-agent-library/
├── skills/<name>/SKILL.md            # plus any supporting files
├── instructions/<name>.instructions.md  # subfolders allowed; names stay flat
├── agents/<name>.agent.md
├── prompts/<name>.prompt.md
├── mcp/<name>.json                   # one MCP server definition per file
├── resources/<name>.md               # reference files, copied as written
├── hooks/<name>.json                 # one Copilot CLI hook file per file
├── files/<name>                      # folders or files copied as-is by a files destination
└── plugins/<plugin>/                 # Claude Code or Agent Plugins layout, expanded or copied whole
```

A library can also live in a Git repository, public or private. Name it instead of a path, and SkillSinc keeps a cached checkout current at the cost of one `git ls-remote` per run, serving the last good copy if the remote is unreachable (**requires 0.5.0 or later**):

```jsonc
"sources": { "public": { "github": "mikejhill/agent-skills" } }
```

See [remote sources](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#remote-sources).

An [APM](https://github.com/microsoft/apm) package (`apm.yml` with `.apm/`, a `SKILL.md`, `skills/`, or a plugin) can be a source too: add `"format": "apm"` to a path or repository source (**requires 0.12.0 or later**). See [APM packages](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#apm-packages).

Instructions are scoped with Copilot's `applyTo` or Claude Code's `paths`; SkillSinc converts either for each harness. A skill's own dotfiles are delivered with it; secrets such as `.env`, caches, and authoring notes (`INTENT.md`, `*.intent.md`) are [left out](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#what-is-left-out). A plugin's `skills/`, `agents/`, `commands/`, and `.mcp.json` are synced as skills, agents, prompts, and MCP servers; everything else in it (hooks, scripts, LSP servers) is reported as a loss. Plugins in the open [Agent Plugins](https://agent-plugins.org) format are read the same way. To deliver a plugin with its code intact, such as a Claude Code mod, set `"plugins": "copy"` on a route (**requires 0.15.0 or later**); see [copy whole plugins](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#copy-whole-plugins).

## What each harness receives

| Profile   | Skills    | Instructions                 | Agents               | Prompts              | MCP servers                    | Resources                             | Hooks                   |
| --------- | --------- | ---------------------------- | -------------------- | -------------------- | ------------------------------ | ------------------------------------- | ----------------------- |
| `claude`  | `skills/` | `rules/<name>.md` (`paths`)  | `agents/<name>.md`   | `commands/<name>.md` | `~/.claude.json` `mcpServers`  | `resources/` + `CLAUDE.md` `@` import | `settings.json` `hooks` |
| `copilot` | `skills/` | `instructions/`              | `agents/`            | —                    | `mcp-config.json` `mcpServers` | `resources/`                          | `hooks/`                |
| `vscode`  | —         | `<name>.instructions.md`     | `<name>.agent.md`    | `<name>.prompt.md`   | `User/mcp.json` `servers`      | —                                     | —                       |
| `codex`   | —         | managed block in `AGENTS.md` | `agents/<name>.toml` | —                    | `config.toml` `mcp_servers`    | —                                     | `hooks.json` `hooks`    |
| `agents`  | `skills/` | —                            | —                    | —                    | —                              | —                                     | —                       |
| `generic` | verbatim  | verbatim                     | verbatim             | verbatim             | verbatim                       | verbatim                              | verbatim                |

A `files` destination receives only `files/<name>` items and copied plugins, at `<path>/<name>`; it may sit inside another destination, such as `~/.agents/context` (**requires 0.14.0 or later**). An organization can ship hooks, instructions, and context folders to every user from one library: see [`examples/organization-library`](https://github.com/mikejhill/skillsinc/blob/main/examples/organization-library). Run `skillsinc harnesses` for the same table. See [harness profiles](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/harness-profiles.md) for exact conversions.

## Commands

| Command                | Purpose                                                   |
| ---------------------- | --------------------------------------------------------- |
| `skillsinc init`       | Write a starter configuration                             |
| `skillsinc plan`       | Show every change a sync would make; write nothing        |
| `skillsinc sync`       | Apply the plan                                            |
| `skillsinc status`     | Show each source's state, including remote failures       |
| `skillsinc history`    | List recent syncs and how each went                       |
| `skillsinc profiles`   | List sync profiles and which apply on this machine        |
| `skillsinc harnesses`  | List harness profiles and what each kind becomes          |
| `skillsinc mcp import` | Copy an MCP server from a harness into a library          |
| `skillsinc schedule`   | `install`, `remove`, or show `status` of a scheduled sync |
| `skillsinc tray`       | Run as a tray app that syncs on its own schedule          |

`plan` and `sync` accept `--profile NAME` ([sync profiles](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#profiles): one config, a different segment per machine), `--destination NAME` (repeatable), `--adopt`, `--json`, `--verbose`, `--log-file PATH`, `--echo`, `--config PATH`, and `--user`. Inside a project with `.config/skillsinc/config.json`, they use that file. Exit codes: `0` success, `1` a destination was blocked or failed, `2` configuration or usage error, `130` interrupted.

## Editing, recovery, and uninstalling

Edit your source library: sync overwrites edits to managed destination content
that is still routed. SkillSinc does not keep backup versions or provide an
automatic rollback. Preserve source history and copy any destination edits you
want to retain before syncing or adopting existing files.

To uninstall, first run `skillsinc schedule remove` if you registered a job,
then run `uv tool uninstall skillsinc`. Uninstalling the package leaves your
library, configuration, ownership records, and distributed files in place;
harnesses can still load those files. See
[removing managed content and recovery](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md#removing-things)
to retire a destination or remove distributed content deliberately.

## Documentation

- [Brand assets and usage](https://github.com/mikejhill/skillsinc/blob/main/docs/brand/README.md)

- [Configuration reference](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md)
- [Project configurations](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/projects.md)
- [Command-line reference](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/command-line.md)
- [Scheduling](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/scheduling.md)
- [Application settings](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/settings.md)
- [Tray application](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/tray.md)
- [Development guide](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/development.md)
- [Roadmap](https://github.com/mikejhill/skillsinc/blob/main/docs/planning/roadmap.md)
- [Harness profiles](https://github.com/mikejhill/skillsinc/blob/main/docs/guides/harness-profiles.md)
- [Philosophy and goals](https://github.com/mikejhill/skillsinc/blob/main/docs/architecture/philosophy.md)
- [Architecture](https://github.com/mikejhill/skillsinc/blob/main/docs/architecture/overview.md)
- [Decision: rebuild scope](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0001-rebuild-scope.md)
- [Decision: MCP server entries](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0002-mcp-server-entries.md)
- [Decision: resources and Claude imports](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0003-resources-and-claude-imports.md)
- [Decision: TOML entries with tomlkit](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0004-toml-entries-with-tomlkit.md)
- [Decision: plugins expand into kinds](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0005-plugins-expand-into-kinds.md)
- [Decision: entry files beside a destination root](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0007-files-beside-the-root.md)
- [Decision: edit VS Code's JSONC mcp.json in place](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0008-jsonc-edits-in-place.md)
- [Decision: one copy of each item per harness](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0009-one-copy-per-harness.md)
- [Decision: MCP server options and per-profile overrides](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0010-mcp-server-options.md)
- [Decision: remote Git sources](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0019-remote-git-sources.md)
- [Decision: project configurations](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0021-project-configurations.md)
- [Decision: the files kind and profile](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0037-files-kind-and-profile.md)
- [Decision: copied plugins and the Agent Plugins format](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0039-copied-plugins-and-agent-plugins.md)
- [Decision: Codex hooks and current hook events](https://github.com/mikejhill/skillsinc/blob/main/docs/decisions/0038-codex-hooks.md)
- [Contributing](https://github.com/mikejhill/skillsinc/blob/main/CONTRIBUTING.md) · [Security](https://github.com/mikejhill/skillsinc/blob/main/SECURITY.md) · [Changelog](https://github.com/mikejhill/skillsinc/blob/main/CHANGELOG.md)

## License

[MIT](https://github.com/mikejhill/skillsinc/blob/main/LICENSE)
