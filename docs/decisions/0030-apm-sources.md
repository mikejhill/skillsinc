# 0030: APM packages as sources

Status: Accepted

## Context

APM (Agent Package Manager, [microsoft/apm](https://github.com/microsoft/apm)) packages agent primitives in Git repositories: an `apm.yml` manifest plus skills, instructions, agents, prompts, and hooks under `.apm/<kind>/`. Its manifest and lockfile are specified by OpenAPM v0.1, a working draft. People publish packages this way, and SkillSinc users want them in the same harness folders as their own library.

The `apm` CLI cannot be used for this. `apm install` writes into the harness folders SkillSinc owns and records its own ownership there, so two reconcilers would fight over one folder. It is also not on PyPI, and its flags and output change with the draft.

Most packages are one repository with no dependencies, so reading one package covers the common case. Resolving a dependency graph (transitive packages, semver tags, single-file dependencies, a lock) is a separate, larger feature.

## Decision

Phase 1: `"format": "apm"` on any `path`, `github`, or `git` source reads that directory (or checkout `subdirectory`) as one APM package, in Python, without the `apm` CLI. Phase 2, a source type that resolves dependencies, is not started; it waits until phase 1 has been used on real packages.

- **Explicit format.** `format` is `"library"` (the default) or `"apm"`. It is never detected, because an upstream repository adding an `apm.yml` would otherwise change an existing source silently. `layout` is refused with `"apm"`, since APM fixes the layout; a package that needs a different layout is read with `"library"` and `layout`.
- **Package shapes, in APM's order.** Taken from APM's `NormalizationPlanner`:
  1. A plugin manifest (`plugin.json` or `.claude-plugin/plugin.json`) makes the package one plugin, expanded as in [decision 0005](0005-plugins-expand-into-kinds.md), unless `apm.yml` has an `.apm/` folder or declares dependencies. The plugin is named by its manifest, or else the folder. Item selectors are `plugins/<plugin>/<kind>/<name>`.
  2. A root `SKILL.md` makes the package one skill, with every other file as an asset except `apm.yml` and `apm.lock.yaml`.
  3. `skills/<name>/SKILL.md` folders are read as skills; other folders under `skills/` are shared files, not errors.
  4. `.apm/skills`, `.apm/instructions`, `.apm/agents`, `.apm/prompts`, and `.apm/hooks` are read as those kinds. The default `exclude` of `.*` applies to names inside them, not to `.apm` itself.
  5. At least one `hooks/*.json` makes a hook package.
  6. Otherwise a manifest that declares dependencies is a package with no primitives. Anything else fails the source: "is not an APM package". Only one shape is read; its siblings are ignored, as APM does.
- **Root skill name.** The manifest `name` when it is a valid item name, otherwise the folder: the last `subdirectory` segment, or the repository name, of a remote. A `SKILL.md` `name` that differs is rewritten to match, with a note, as for library skills. A name that still is not valid makes the skill an item error; `rename` cannot fix it, but an `apm.yml` `name` can.
- **Manifest strictness, from OpenAPM.** A manifest that is not a mapping, uses YAML anchors or aliases (req-mf-020), repeats a top-level key, is not UTF-8, holds a value JSON cannot (an explicit `!!timestamp`, `!!binary`, `.nan`, or `.inf`) or a tagged scalar that does not parse, lacks a text `name` or `version`, or has `dependencies`, `dependencies.apm`, or `dependencies.mcp` of the wrong type fails the whole source, like a missing directory. A blank `mcp:` or `apm:` is the wrong type, not an empty list, because reading it as empty would remove every server synced before. Scalars follow the YAML 1.2 core schema: only `true` and `false` are booleans, dates and `12:30` stay text, `010` is ten, and `0o`/`0x` mark octal and hex, so `MODE: off` is the string `off`. Dependency URLs in warnings have their credentials masked. Warnings never fail: a `version` that is not semantic, unknown top-level keys (`x-*` vendor keys are silent), and unresolved `dependencies.apm`. They appear as `warning: source '<name>': ...` lines and do not change the exit status, so a scheduled sync of a package with dependencies stays green.
- **Ignored, never run.** `scripts`, `lifecycle`, `executables`, `compilation`, `policy`, `marketplace`, `registries`, `targets` (routes decide destinations), `devDependencies`, and `dependencies.lsp` are not interpreted.
- **MCP servers.** `dependencies.mcp` entries become MCP items named by the last `/` segment of `name`, the key APM writes them under. A self-defined entry (`registry: false`) maps as follows: `stdio` gives `command`, `args` (a list of text or numbers, written as text; anything else is an item error), and `env`; `http` and `streamable-http` give `type: http`, and `sse` gives `type: sse`, with `url` and `headers`. `tools` must be a list of names (dropping a malformed one would widen access) and is kept unless it is `["*"]`. `version`, `package`, `enabled`, and `targets` are dropped. SkillSinc's own server options (`profiles`, `startupTimeoutSec`, `toolTimeoutSec`) are dropped as a loss, so a package cannot override a validated server through `profiles`; other keys pass through, as APM passes them to every harness. OpenAPM's rules (transport required, `command` for stdio, `url` otherwise, no whitespace in `command` without `args`) make an entry an item error ([decision 0022](0022-item-errors-and-renames.md)). Registry entries (a string, or `registry` not `false`) are skipped with a reason; SkillSinc does not query MCP registries.
- **`mcp` opt-in.** `sources.<name>.mcp` defaults to `true` for `path` and `false` for `github` and `git`, like `secrets`, because a third-party stdio server runs whenever a harness starts. When it is `false`, every MCP item of the package, plugin `.mcp.json` servers included, is skipped with a reason and never blocks a destination: entries are not converted, secrets are not read, a plugin's `.mcp.json` is not validated, and skipped entries sharing a name are listed once.
- **Variables become secrets.** `${VAR}`, `${env:VAR}`, and legacy `<VAR>` in `command`, `args`, `env`, `url`, or `headers` become `${secret:VAR}` ([decision 0029](0029-mcp-secrets-and-import.md)): the value comes from this machine's secrets file or `SKILLSINC_SECRET_VAR`, never from `VAR` itself, so a package cannot read arbitrary environment variables. This needs `secrets: true` on the source; otherwise the server is skipped with a reason. The same rules apply to the `.mcp.json` of a plugin-shaped package. `${input:...}`, `${VAR:-default}`, GitHub Actions `${{ ... }}`, and any other placeholder skip the server, because OpenAPM forbids writing an unresolved placeholder as literal text.
- **Hooks.** APM hook files use Claude Code's shape (matcher groups of handlers, PascalCase events), and APM also accepts Copilot's `"version": 1` files. A Copilot file is kept as written. A Claude file becomes a Copilot CLI hook file ([decision 0006](0006-hooks.md)): one entry per command handler, `{"type": "command", "command", "timeoutSec", "matcher"}`, under the same event name, which Copilot CLI accepts. A missing `timeout` becomes 600 seconds, Claude Code's default, so the Claude profile restores the original groups. Bare-string entries, handlers that are not commands, extra handler fields, and other top-level keys are losses. A file with nothing left is skipped.
- **Hook scripts are refused.** APM hooks usually run a script beside the hook file (`./scripts/format.sh`); APM copies it, SkillSinc does not. A hook file whose command (`bash`, `command`, `powershell`, or `exec` with its `args`) uses a `./` or `../` path, names a file that exists beside the hook file or in the package (`python scripts/check.py`), or uses a `${CLAUDE_PLUGIN_ROOT}` variable, is skipped with a reason. So is a file with `"disableAllHooks": true`, in either shape. Copying scripts would need a per-harness location, ownership, and executable handling; it can be added later if real packages need it.
- **Not an import target.** `skillsinc mcp import` never writes into an APM source: it reads servers from `apm.yml`, and a file under `mcp/` would be ignored, or copied as a skill asset.
- **No name prefix.** Items keep their own names, as APM deploys them. A collision with another source or the library is handled by the existing rules; fix it with `rename`.

Rejected alternatives:

- Shelling out to `apm install` into a scratch folder: a second package manager as a runtime dependency, coupled to a moving CLI.
- Auto-detecting `apm.yml`: silent behavior changes when a repository adds one.
- Copying hook scripts in phase 1: see above.
- Reading `layout` overrides with `"apm"`: APM fixes the layout, and `"library"` already covers non-standard folders.

## Consequences

- One package per source. A package that depends on others needs each dependency added as its own source; the warning names them.
- A remote package's MCP servers need `mcp: true`, and servers that read variables also need `secrets: true` plus each value in the secrets file under the variable's name.
- A `PostToolUse` or other output-reading hook from an APM package still reports the Claude output-protocol loss of decision 0006, so its route needs `allow_lossy`.
- Phase 2 (a dependency-resolving `apm` source type with a lock in `$XDG_STATE_HOME/skillsinc/apm/`) remains open.
