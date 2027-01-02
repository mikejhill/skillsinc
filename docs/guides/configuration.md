# Configuration reference

This guide documents every key in `config.json`. `skillsinc init` writes a working starting point; edit it, then run `skillsinc plan`.

The file keeps the `.json` extension but is read as JSONC: JSON plus `//` and `/* */` comments and trailing commas, as in VS Code's `settings.json` ([decision 0011](../decisions/0011-jsonc-configuration.md)). Duplicate keys are errors, and so is `null`, except to [remove an included value](#includes); omit a key to get its default.

## Location

| Item        | Default                                                   | Override                             |
| ----------- | --------------------------------------------------------- | ------------------------------------ |
| Config file | `$XDG_CONFIG_HOME/skillsinc/config.json` (`~/.config`)    | `--config PATH`, or a project file   |
| Library     | `$XDG_CONFIG_HOME/skillsinc/library/` (written by `init`) | `init --source DIR`, or `path` below |
| State       | `$XDG_STATE_HOME/skillsinc/` (`~/.local/state`)           | `XDG_STATE_HOME`                     |

Inside a directory tree containing `.config/skillsinc/config.json`, `plan`, `sync`, and `status` use that **project configuration** instead, with destinations, relative paths, and state inside the project; `--user` forces the user file. See [project configurations](projects.md).

The XDG variables are honoured on Windows and macOS too. Relative paths in the file resolve against the file's directory; `~` expands to the home directory. Unknown keys are errors, so typos never pass silently.

When `config.json` is absent but a `config.jsonc` from an early build sits beside it, that file is read instead. Any path given to `--config` is read as JSONC whatever its extension, except `.toml`.

### Editor support

Editors treat a `.json` file as strict JSON and flag comments, unless the file names a schema that allows them. Starting with **0.8.0**, SkillSinc ships a JSON Schema and points the file at it ([decision 0023](../decisions/0023-configuration-schema.md)):

```jsonc
"$schema": "./config.schema.json",
```

The schema tells VS Code, and editors built on its JSON support, to accept comments and trailing commas, and adds completion, hover text, and validation for every key. A local file loads offline and without a trust prompt.

- **New files.** `init` writes the key and `config.schema.json`.
- **Existing files.** The first `sync` with 0.8.0 or later inserts the key as the first member, changing nothing else (comments, indentation, line endings, and a byte-order mark stay). This happens once per configuration file: `upgrades.json` in the state directory records that the upgrade ran, so if you delete the key, SkillSinc leaves it out. A file whose `$schema` names something else is never edited.
- **The schema file.** Whenever the file names `./config.schema.json`, `sync` creates it, or replaces an older SkillSinc copy, atomically. A different file, a link, or a directory of that name is never touched.
- **Preview.** `plan` lists these under `Configuration:` (JSON: `configuration`), counts them in the summary, and writes nothing. A failed write is a warning and does not fail the sync; the next sync tries again. The insertion also waits, with a warning, while a foreign `config.schema.json` is in the way or `upgrades.json` is damaged, and an edit you save while it runs is never overwritten.

Commit the schema with a project configuration so editors in a fresh clone find it. Versions before 0.8.0 reject `$schema` as an unknown key; there, use VS Code's `"files.associations": { "**/skillsinc/config.json": "jsonc" }` user setting instead.

## Example

```jsonc
{
  "version": 1,
  "sources": {
    "library": { "path": "~/.config/skillsinc/library" },
    "team": { "path": "~/src/team-agent-library" },
  },
  "destinations": {
    "claude": {}, // profile defaults to the destination name
    "copilot": {},
    "codex": {},
    "agents": {},
    "vscode": { "enabled": false }, // kept, but neither written nor cleaned
  },
  "routes": [
    {
      "sources": ["library", "team"],
      "destinations": ["claude", "copilot", "agents"],
      "include": ["skills/*", "instructions/*", "agents/*"],
    },
    {
      "sources": ["library"],
      "destinations": ["codex"],
      "include": ["instructions/*"],
      "allow_lossy": true, // accept applyTo becoming advisory text
    },
  ],
}
```

## Optional self-management guidance

Starting with 0.3.0, `skillsinc init --with-guidance` adds `skills/skillsinc/SKILL.md` and
`instructions/skillsinc.instructions.md` to the selected source. These are
ordinary library files: edit them there, review `skillsinc plan`, and explicitly
run `skillsinc sync` to distribute them. No configuration schema key is added.
When Codex or VS Code is detected, init enables an `agents` destination for
shared skill discovery, even without this option and even if `~/.agents` has
not yet been created. Init does not create that destination directory.

The option does not create Git history or contact a remote. Keep the library in
your own local Git repository and review eligible files before committing or
publishing. Guidance upgrades never overwrite installed customizations.
Identical files are preserved; differing files block init, including with
`--force`. Plain init and manual-only syncing remain supported. For an existing
customized configuration, copy the two bundled assets into the library instead
of regenerating the config. See [the decision](../decisions/0014-optional-self-managed-guidance.md).

## `version`

Required. Must be `1`.

## `includes`

Optional. A list of configuration files to merge under this one, so several machines can share settings and each keep only its differences ([decision 0044](../decisions/0044-includes.md)). Starting with **0.19.0**; earlier versions reject the key.

```jsonc
// ~/dotfiles/skillsinc/shared.json, the same on every machine
{
  "version": 1,
  "sources": {
    "library": { "path": "~/src/library" },
    "old": { "path": "~/src/old" },
  },
  "destinations": { "claude": {}, "agents": {} },
  "routes": [
    {
      "name": "main",
      "sources": ["library"],
      "destinations": ["claude", "agents"],
    },
    {
      "name": "servers",
      "sources": ["library"],
      "destinations": ["claude"],
      "include": ["mcp/*"],
    },
  ],
}
```

```jsonc
// ~/.config/skillsinc/config.json, this machine
{
  "version": 1,
  "includes": ["~/dotfiles/skillsinc/shared.json"],
  "sources": {
    "library": { "disabled": ["skills/draft"] }, // keeps the shared path
    "local": { "path": "~/src/local" }, // added
    "old": null, // removed
  },
  "routes": [
    { "name": "servers", "include": ["mcp/github"] }, // changes the shared route
    { "sources": ["local"], "destinations": ["claude"] }, // added
  ],
}
```

Files merge in the order listed and the file holding `includes` comes last. A later file wins:

| Value                                                                         | How a later file changes it                                                                                                    |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| Objects: `sources`, `destinations`, `profiles`, each entry, `layout`, `when`… | Merged key by key. What the later file does not name stays                                                                     |
| Text, numbers, `true`/`false`, and lists such as `include` or `disabled`      | Replaced whole. A list is never appended to, so repeat the shared items you want to keep                                       |
| Any of the above, set to `null`                                               | Removed, as if the included file never had it. `null` with nothing to remove is an error                                       |
| A source's `path`, `github`, or `git`                                         | Replaces an inherited location of another type; `path` also drops `ref`, `subdirectory`, and `refresh`. Everything else stays  |
| `routes`                                                                      | Added after the included ones, except that a route with the [`name`](#routes) of an included route is merged into it, in place |

- **Order of routes does not matter** to what is delivered; it only decides the order in reports.
- **Drop a shared route** with `{ "name": "servers", "enabled": false }`. Items only it delivered are removed from destinations other routes reach. A destination nothing else reaches is left alone; remove it with `"claude": null` to have its managed files deleted. An unnamed shared route cannot be changed from another file, so name the ones that may need it.
- **Removing a source that a route still uses is an error**, so a route never loses a source unnoticed.
- **Paths** in an included file, and in `includes` itself, resolve against the file they are written in, as does a `git` location that is a local path. `~` is this machine's home directory. If that file is reached through a link, its folder is the one holding the link.
- **Included files** are complete configuration files: JSONC with their own `"version": 1`, and may have `includes` too. `project` is not allowed in them. A file reached twice is merged once, at its first place; files that include each other are an error.
- **Any problem stops the run** before anything is planned: a missing, unreadable, empty, or invalid included file never counts as one that shares nothing. A value may not replace an object, or the other way round.
- **Nothing is written** to an included file, a destination whose sync would change one is blocked, and the merged result is never saved. `sync` adds `$schema` only to the file you run, and the settings window edits only that file's own values.
- **State** belongs to the file you run, so moving settings into an included file changes nothing on disk.
- **Secrets** still come from this machine's [`secrets.json`](#mcp-server-secrets).

`skillsinc plan` starts with the merged result: every file, every source, destination, profile, and route with the number of the file it came from, which properties another file set, and what was removed. `sync` names only the included files unless you pass `--verbose`.

```text
Configuration files, later ones override earlier ones:
  [1] /home/me/dotfiles/skillsinc/shared.json
  [2] /home/me/.config/skillsinc/config.json
  sources:
    library [1]; [2] sets disabled
    local [2]
  destinations:
    claude [1]
    agents [1]
  routes:
    main [1]: library -> claude, agents
    servers [1]: library -> claude; [2] sets include
    routes[2] [2]: local -> claude
  removed:
    sources.old by [2]
```

For editor support in the shared file, set its `$schema` to a path that reaches a `config.schema.json`, or to `https://raw.githubusercontent.com/mikejhill/skillsinc/main/src/skillsinc/config.schema.json`.

## `project`

Optional. A directory, relative to the file, that makes this a [project configuration](projects.md) rooted there. A file at `<root>/.config/skillsinc/config.json` is already a project configuration for `<root>` and needs no key. Starting with 0.6.0.

## `sources.<name>`

| Key        | Required | Default                                                                                        | Meaning                                                                                          |
| ---------- | -------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `path`     | one of   | —                                                                                              | Library directory                                                                                |
| `github`   | one of   | —                                                                                              | GitHub repository `owner/repo`; see [remote sources](#remote-sources)                            |
| `git`      | one of   | —                                                                                              | Any Git URL; see [remote sources](#remote-sources)                                               |
| `exclude`  | no       | see [below](#what-is-left-out)                                                                 | File and directory names never read, at any depth; replaces the defaults                         |
| `allow`    | no       | `[]`                                                                                           | Paths inside items to deliver although they would be [left out](#let-single-files-in-with-allow) |
| `include`  | no       | `["*/*"]`                                                                                      | Resource selectors this source offers; others are left out                                       |
| `disabled` | no       | `[]`                                                                                           | Resource selectors suppressed across every route from this source                                |
| `rename`   | no       | `{}`                                                                                           | New item names by exact selector; see below                                                      |
| `secrets`  | no       | `true` for `path`, `false` for `github`/`git`                                                  | Let MCP servers use [this machine's secrets](#mcp-server-secrets)                                |
| `layout`   | no       | `skills`, `instructions`, `agents`, `prompts`, `mcp`, `resources`, `hooks`, `files`, `plugins` | Object mapping a kind (or `plugins`) to its subdirectory                                         |
| `format`   | no       | `"library"`                                                                                    | `"apm"` reads the directory as one [APM package](#apm-packages)                                  |
| `mcp`      | no       | `true` for `path`, `false` for `github`/`git`                                                  | Format `apm` only: sync the package's MCP servers                                                |

A missing kind directory means the library has none of that kind. Each `plugins/<plugin>/` directory is expanded into the kinds above ([decision 0005](../decisions/0005-plugins-expand-into-kinds.md)); a plugin manifest that names a different plugin or relocates `skills`, `agents`, `commands`, or `mcpServers` fails the source, as does a missing library directory. A route can also [copy a plugin whole](#copy-whole-plugins). Plugins in Claude Code's layout and in the open [Agent Plugins](https://agent-plugins.org) 1.x format are both read; see [harness profiles](harness-profiles.md#plugins).

An invalid item fails only itself ([decision 0022](../decisions/0022-item-errors-and-renames.md)): a skill without `SKILL.md` or `description`, invalid frontmatter, an unsafe name, two files with the same name, an item name used by both the library and a plugin, an MCP server file that is not a JSON object with exactly one of `command` or `url`, or a hook file without `"version": 1` and a `hooks` object of event arrays, or two `files` entries whose names differ only in letter case. Every destination a route sends that item to is blocked and lists every such item; other destinations sync normally. Leave it out with `include`, a route `exclude`, or `disabled`, or fix it in the library.

A skill whose frontmatter `name` differs from its directory is accepted, as the Agent Skills client guide recommends. The directory stays the item's name, and the copy's `name` line is rewritten to match, so every harness sees one name; `plan --verbose` notes each correction.

An error scanning a nested skill directory also fails the whole source. Its
destinations stay unchanged, so an unreadable asset directory is never treated
as an intentional removal of its files.

### What is left out

Without an `exclude`, SkillSinc asks two separate questions ([decision 0041](../decisions/0041-dotfiles-inside-items.md), **changed after 0.16.0**; earlier versions drop every dotfile):

- **Is it an item?** Hidden names, `INTENT.md`, `*.intent.md`, `__pycache__`, and `*.pyc` never are, so a skill in `skills/.draft/` is not synced.
- **Is it delivered with its item?** Everything in a skill, a `files` folder, or a copied plugin is, dotfiles included, except:

| Left out         | Names, at any depth unless noted                                                                                                                                                                                                                                                                                                                                                                             |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Likely secrets   | `.env`, `.env.*` (but `.env.example`, `.env.sample`, `.env.template`, and `.env.dist` are delivered), `.envrc`, `.netrc`, `.pypirc`, `.pgpass`, `.git-credentials`, `.aws`, `.gnupg`, `.ssh`                                                                                                                                                                                                                 |
| Version control  | `.git`, `.hg`, `.svn`, `.jj`, `.bzr`                                                                                                                                                                                                                                                                                                                                                                         |
| Local state      | `.venv`, `.direnv`, `.tox`, `.nox`, `.eggs`, `.cache`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.hypothesis`, `.ipynb_checkpoints`, `.coverage`, `.coverage.*`, `.gradle`, `.terraform`, `.pnpm-store`, `.parcel-cache`, `.turbo`, `.next`, `.nuxt`, `__pycache__`, `*.pyc`, `.DS_Store`, `._*`, `.AppleDouble`, `.Spotlight-V100`, `.Trashes`, `.directory`, `.*.sw[op]`, `.tmp`, `.*.skillsinc-tmp` |
| Authoring notes  | `INTENT.md` and `*.intent.md` at the top of the item; in a copied plugin, also beside its skills, agents, and commands                                                                                                                                                                                                                                                                                       |
| Repository files | Top-level dotfiles of an [APM package](#apm-packages) that is itself one skill or plugin                                                                                                                                                                                                                                                                                                                     |

`skillsinc plan --verbose` lists the files left out of each item; likely secrets are named without it too. The list judges names, not contents, so keep tokens out of files such as `.npmrc`.

Setting `exclude` replaces **all** of these defaults with your own names, applied to items and their contents alike. `"exclude": [".*", "INTENT.md", "*.intent.md", "__pycache__", "*.pyc"]` restores the behavior of 0.16.0 and earlier.

#### Let single files in with `allow`

Starting with **0.18.0**, `allow` delivers paths that would be left out, while the defaults (or your `exclude`) keep applying to everything else ([decision 0042](../decisions/0042-allow-paths-inside-items.md)):

```jsonc
"library": {
  "path": "~/library",
  "allow": [
    "skills/deploy/fixtures/.env", // one file
    "skills/deploy/examples/.aws", // a folder; what is in it is still judged
    "plugins/kit/skills/lint/.cache/rules.json", // a file in a folder that stays out
    "**/.envrc", // every item
  ],
},
```

- A pattern is a path in the library: `skills/`, `files/`, or `plugins/`, the item's folder name (before any `rename`), and the path inside it. The kind is always written this way, whatever `layout` says. Letter case matters.
- `*` matches within one name and `**` spans folders. Neither matches a leading dot, so `skills/deploy/**` lets in an `INTENT.md` but no `.env` or `.git`: write the dot yourself, as in `skills/deploy/**/.env`. Nor does `**` enter a folder that stays out, unless the pattern names that folder first, as in `skills/deploy/.cache/**/rules.json`.
- It never turns a hidden name into an item, so `skills/.draft/` stays out.
- A pattern that lets nothing in prints a warning, because the file moved, the pattern has a typo, or the file is delivered anyway.

### Remote sources

Starting with **0.5.0**, a source can name a Git repository instead of a local directory ([decision 0019](../decisions/0019-remote-git-sources.md)). Give exactly one of `path`, `github`, or `git`:

```jsonc
"sources": {
  "public": { "github": "mikejhill/agent-skills" },
  "team": {
    "github": "acme/agent-library",     // public or private
    "ref": "main",                      // branch, tag, or full commit SHA
    "subdirectory": "library",          // the library inside the repository
    "refresh": "15m",                   // check the remote at most this often
  },
  "gitlab": { "git": "https://gitlab.com/acme/skills.git" },
}
```

| Key            | Default             | Meaning                                                                    |
| -------------- | ------------------- | -------------------------------------------------------------------------- |
| `ref`          | the remote's `HEAD` | Branch, tag, `refs/...` name, or full 40-character commit SHA              |
| `subdirectory` | repository root     | Relative path, using `/`, of the library inside the repository             |
| `refresh`      | every run           | Shortest time between remote checks, such as `15m` or `1h` (at least `1m`) |

`layout`, `exclude`, `include`, and `disabled` apply inside the checkout as for a local library. Remote sources need `git` on `PATH`. A repository containing symbolic links is refused, because a link could point at a file outside the checkout; the previous checkout keeps serving.

**Cost.** A refresh runs one `git ls-remote` for the ref: one HTTPS round trip of a few kilobytes, well within any host's limits even every five minutes. If the commit is unchanged, nothing is downloaded or rewritten. A new commit is fetched shallowly (`--depth 1`), checked out next to the previous checkout (kept for an hour so a concurrent run can finish reading it), into a cache under `$XDG_STATE_HOME/skillsinc/remotes/`, which keeps earlier objects, so only changed files travel. A full commit SHA in `ref` never contacts the remote once cached. `refresh` skips even the `ls-remote` until the interval has passed; a failed refresh is retried on the next run regardless.

**Authentication.** SkillSinc never prompts, so scheduled runs fail fast instead of hanging. For `github` sources it uses the first of `GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token` (when the GitHub CLI is signed in), passed to Git through its environment, never on a command line or in the cache. Otherwise, and for `git` sources, Git's own credential helper (Git Credential Manager, the macOS keychain, `gh auth setup-git`) or SSH keys apply; an SSH key needs no passphrase or must be loaded in an agent the scheduler can reach. A token needs read access to the repository's contents (a fine-grained token with "Contents: read", or a classic token with `repo` for private repositories). A `git` URL may not carry credentials or a user name (`https://TOKEN@host` included); an SSH login such as `git@host:` is fine. On Windows, Task Scheduler runs see saved user variables only: save a token with `setx GH_TOKEN …`, or rely on `gh` or Git Credential Manager.

**Failures.** A failed refresh never deletes anything. When a checkout is cached, the source is read from that last good commit and the run continues; the report prints a `warning:` line (JSON: `source_warnings`) and the run exits 1, so the scheduler's last result and the sync log show the problem. Without any cached checkout, the source fails like a missing directory and its destinations stay unchanged. On Windows, a rename in the cache that is refused because another program, such as a security scanner, has the new files open is retried for about ten seconds before it counts as a failure. `skillsinc status` shows each remote's commit, last check, last success, consecutive failures, and the last error with a remedy. GitHub reports a private repository the credentials cannot see as "repository not found"; SkillSinc treats that as an authentication problem.

Deleting `$XDG_STATE_HOME/skillsinc/remotes/` is safe; the next run fetches again. Versions through 0.4.x reject `github` and `git`.

### APM packages

Starting with **0.12.0**, `"format": "apm"` reads a source as one [APM](https://github.com/microsoft/apm) package instead of a SkillSinc library ([decision 0030](../decisions/0030-apm-sources.md)). It works with `path`, `github`, and `git`; nothing runs the `apm` CLI.

```jsonc
"sources": {
  "sample": { "github": "microsoft/apm-sample-package", "format": "apm" },
  "tools": {
    "github": "acme/agent-tools",
    "format": "apm",
    "mcp": true,       // sync the servers in apm.yml (they run on harness start)
    "secrets": true,   // let ${VAR} in them read this machine's secrets
  },
}
```

SkillSinc picks the package shape APM would, and reads only that one:

| Shape                                                       | Read as                                                  |
| ----------------------------------------------------------- | -------------------------------------------------------- |
| `plugin.json` or `.claude-plugin/plugin.json`               | One plugin, unless `apm.yml` has `.apm/` or dependencies |
| `SKILL.md` at the root                                      | One skill, named by `apm.yml` `name` or else the folder  |
| `skills/<name>/SKILL.md`                                    | Skills                                                   |
| `.apm/skills`, `instructions`, `agents`, `prompts`, `hooks` | Those kinds                                              |
| `apm.yml` with dependencies only                            | MCP servers only                                         |
| `hooks/*.json` only                                         | Hooks                                                    |

- **`apm.yml`.** Optional, except for a package of MCP servers only. A manifest that is not a YAML mapping, uses anchors or aliases, repeats a top-level key, or lacks a quoted `name` or `version` fails the source. Unknown keys, a version that is not semantic, and `dependencies.apm` print `warning:` lines without failing the run: dependencies are not resolved, so add each as its own source. `scripts`, `targets`, `devDependencies`, `lsp`, and other settings are ignored and never run.
- **MCP servers.** Each `dependencies.mcp` entry with `registry: false` becomes an MCP server named by the last `/` part of `name`: `stdio` gives `command`, `args`, and `env`; `http`, `streamable-http`, and `sse` give `type`, `url`, and `headers`. Registry entries are skipped. `${VAR}`, `${env:VAR}`, and `<VAR>` become `${secret:VAR}` ([secrets](#mcp-server-secrets)), which requires `secrets: true`; the value comes from the secrets file or `SKILLSINC_SECRET_VAR`, not from `VAR`. A server with `${input:...}` or another placeholder, or whose `command` or `args` names a file in the package, is skipped. With `mcp` false, every server in the package is skipped, including a plugin's `.mcp.json`.
- **Hooks.** APM hook files in Claude Code's shape become Copilot CLI hook files (one entry per command, same event names, Claude's 600-second default timeout); `"version": 1` files are kept as written. A hook that runs a script by a path inside the package (`./scripts/x.sh`) or through `${CLAUDE_PLUGIN_ROOT}` is skipped, because scripts are not copied. A hook for an output-reading event (`PostToolUse` and similar) is lossy on Copilot CLI, which reads script output differently.
- `include`, `disabled`, `rename`, `exclude`, `ref`, `subdirectory`, and `refresh` work as for any source; `layout` is refused.

## `destinations.<name>`

| Key       | Required               | Default                   | Meaning                                |
| --------- | ---------------------- | ------------------------- | -------------------------------------- |
| `profile` | no                     | the destination name      | One of `skillsinc harnesses`           |
| `path`    | for `generic`, `files` | the profile's user folder | Directory the harness reads            |
| `enabled` | no                     | `true`                    | `false` skips the destination entirely |

Destinations may not share or nest directories, with one exception: a `files` destination may sit inside another destination, such as `~/.agents/context` inside `~/.agents` ([decision 0037](../decisions/0037-files-kind-and-profile.md)). If the outer destination would write a path inside it, that destination is blocked and the plan names the path. Profile defaults honour `CLAUDE_CONFIG_DIR`, `COPILOT_HOME`, `CODEX_HOME`, and `APPDATA`.

### Deliver folders with the `files` profile

Starting with **0.14.0**, a library's `files/` folder holds content no harness reads by itself: context folders for a tool such as `skill-context`, templates, or snippets. Each entry is one item, `files/<name>`: a folder (every file under it) or a single file. A destination with `"profile": "files"` copies each item byte for byte to `<path>/<name>`, owns it, and removes it when the item leaves the library or is disabled:

```jsonc
"destinations": {
  "agents": {},
  "context": { "profile": "files", "path": "~/.agents/context" },
},
"routes": [
  { "sources": ["acme"], "destinations": ["context"], "include": ["files/*"] },
],
```

Harness profiles refuse `files` items; `generic` copies them to `files/<name>`. Dotfiles inside a folder are copied; [secrets, caches, and authoring notes](#what-is-left-out) are not. Put each library's files under its own name (`files/acme/`), because two sources writing one path with different content block the destination. To replace one organization item with your own, list its selector in that source's `disabled` (`"disabled": ["files/acme-java"]`) and ship yours from another source. [`examples/organization-library`](../../examples/organization-library) shows a complete organization library: hooks for Claude Code, Copilot CLI, and Codex, an always-on instruction, and context folders.

### Links and junctions

SkillSinc writes copies and records what it owns; it does not link harness folders to the library. A link would let a harness write into the library (a skill's `.venv` or `uv.lock` would land in the source), and two destinations reached through one linked folder would each claim the other's files. Planning therefore refuses to write through a symbolic link or junction below a destination's `path`. The destination's `path` itself may be a link or junction: SkillSinc follows it and checks the resolved folder against its sources. To share one folder between harnesses, point the destination at the folder the link leads to, or rely on harnesses that read another's folder (VS Code and Copilot read `~/.agents/skills`). Copies reach harnesses on the next sync, so a scheduled sync bounds the delay; a skill that builds a `.venv` builds one per destination.

## `routes[]`

| Key            | Required | Default    | Meaning                                                                            |
| -------------- | -------- | ---------- | ---------------------------------------------------------------------------------- |
| `sources`      | yes      | —          | Source names                                                                       |
| `destinations` | yes      | —          | Destination names                                                                  |
| `include`      | no       | `["*/*"]`  | `kind/name` glob patterns to select                                                |
| `exclude`      | no       | `[]`       | `kind/name` glob patterns to drop after `include`                                  |
| `allow_lossy`  | no       | `false`    | Accept conversions that drop fields or change activation                           |
| `plugins`      | no       | `"expand"` | `"copy"` delivers plugins as [whole folders](#copy-whole-plugins)                  |
| `profiles`     | no       | `[]`       | [Sync profiles](#profiles) this route belongs to; empty applies on every run       |
| `name`         | no       | —          | Unique name, so a file that [includes](#includes) this one can change the route    |
| `enabled`      | no       | `true`     | `false` switches the route off; a destination only such routes reach is left alone |

Plugin items match both `kind/name` and `plugins/<plugin>/kind/name`, so `"include": ["plugins/kit/*"]` selects one whole plugin and `"exclude": ["plugins/kit/*"]` drops it. Because a plugin item is also a plain item, `"include": ["agents/*"]` selects plugin agents too; add `"exclude": ["plugins/*/*/*"]` to a route that should carry library items only. Anything a plugin holds that SkillSinc does not sync (hooks, LSP servers, scripts, runtime manifest keys) is a loss on each of its items, so syncing part of a plugin needs `"allow_lossy": true`, unless the route copies it.

Some harnesses also read another profile's folder: Copilot CLI and VS Code read `~/.agents/skills`, and VS Code also reads `~/.claude/skills` and `~/.copilot/{skills,instructions,agents}`. When both destinations are at their default paths, `copilot` skips skills an `agents` destination receives, and `vscode` skips instructions and agents a `copilot` destination receives, so each harness loads one copy. Any other item one harness would load from two destinations prints a `warning:` line in `plan` and `sync`; it does not block ([decision 0009](../decisions/0009-one-copy-per-harness.md)).

An item reaching a destination through several routes is distributed once; it is lossy-allowed if any of those routes allows it. Two items that render to the same path, or the same JSON entry, with different content block the destination.

### Copy whole plugins

By default a plugin is expanded into skills, agents, prompts, and MCP servers, converted for each harness. A route with `"plugins": "copy"` delivers each selected plugin's folder unchanged instead, hooks and scripts included ([decision 0039](../decisions/0039-copied-plugins-and-agent-plugins.md), **requires 0.15.0 or later**). Use it for a plugin whose value is code, such as a Claude Code mod:

```jsonc
"routes": [
  { "sources": ["library"], "destinations": ["claude", "agents"] },
  { "sources": ["library"], "destinations": ["claude"],
    "include": ["plugins/my-mod"], "plugins": "copy" },
],
```

| Destination                            | Copied to           | Loaded by                                                                                   |
| -------------------------------------- | ------------------- | ------------------------------------------------------------------------------------------- |
| `claude`                               | `skills/<plugin>/`  | Claude Code, in every session; needs `.claude-plugin/plugin.json`                           |
| `files`                                | `<path>/<plugin>/`  | Any harness you point at the folder; see below                                              |
| `generic`                              | `plugins/<plugin>/` | Nothing by itself                                                                           |
| `copilot`, `vscode`, `codex`, `agents` | refused             | These harnesses load no plugin from a fixed folder; expand it, or use a `files` destination |

- **Selectors.** `plugins/<plugin>` names the folder, and `plugins/<plugin>/*` matches it too. Other items a copying route selects are delivered as usual; it never expands a plugin.
- **One form per destination.** If one route copies a plugin to a destination and another would expand it there, only the copy is delivered.
- **Contents.** Everything except [what is left out](#what-is-left-out) of any item. Plugin manifests, `.mcp.json`, and `.lsp.json` are always copied, whatever `exclude` says. Files a plugin writes into its own folder are not SkillSinc's and stay.
- **Skipped plugins.** A folder without a plugin manifest, or named like a Windows device (`CON`), is skipped, and so is one whose manifest or server file uses `${secret:NAME}`, because nothing would fill it in.
- **Name clashes.** A plugin and a skill with the same name block a `claude` destination, because both need `skills/<name>/`.
- **Relocated components.** A manifest that moves `skills`, `agents`, `commands`, or `mcpServers` cannot be expanded but can be copied. Every other route from that source stays blocked until it excludes `plugins/<plugin>/*`.
- **Trust.** A copied plugin runs its code in the harness. Copy only from sources you trust, above all remote ones that update by themselves.

SkillSinc never edits the settings that point a harness at a `files` destination. Set them once yourself:

- **Claude Code:** add the folder to `CLAUDE_CODE_PLUGIN_DIRS` under `env` in `~/.claude/settings.json`, or start it with `--plugin-dir`. A plugin loaded this way hides one of the same name in `~/.claude/skills`, and so does one installed from a marketplace.
- **VS Code:** add each plugin's folder to `chat.pluginLocations` (experimental).
- **Copilot CLI:** pass `--plugin-dir` at each start.

### Select specific resources

Starting with **0.6.0**, `sources.<name>.include` limits a source to the resources it names, so you can take a few skills from a larger library, such as a public GitHub repository, without syncing the rest ([decision 0020](../decisions/0020-source-selection-and-state.md)):

```jsonc
"sources": {
  "community": {
    "github": "acme/agent-skills",
    "include": ["skills/code-review", "skills/release-notes", "plugins/kit/*/*"],
  },
}
```

Selectors use the same grammar as `disabled`: case-sensitive `kind/name` or `plugins/plugin/kind/name`, with glob patterns in any part. Everything the source holds is still read and validated, but resources left out behave exactly like resources deleted from the library: they are never delivered, and anything SkillSinc delivered from them before is removed on the next sync (edited output is released instead, as below). Widening the list delivers them again.

A selector that matches nothing prints `warning: sources.<name>.include: '<selector>' matches no item in the source`, so a typo or an upstream rename is visible in `plan` and `sync`. The catch-all `*/*` (the default) never warns, so a placeholder source that holds nothing yet, such as a folder with only `.gitkeep`, reads silently. An empty list is a configuration error. Precedence: the source's `include` decides what the source offers, routes then select from that, and `disabled` overrides both.

### Rename resources

Starting with **0.7.0**, `sources.<name>.rename` gives items new names, which resolves a collision between two sources or between a library and one of its plugins:

```jsonc
"sources": {
  "team": {
    "github": "example/team-skills",
    "rename": { "skills/code-review": "team-code-review", "plugins/kit/agents/reviewer": "kit-reviewer" }
  }
}
```

Keys are exact selectors (`kind/name` or `plugins/plugin/kind/name`, no wildcards); values are item names (letters, digits, `.`, `_`, `-`; not ending in `.`, and not a Windows device name such as `CON` or `NUL`). A rename that changes only letter case is refused, because case-insensitive file systems cannot tell the two apart. A renamed item takes the new name everywhere: its output paths, its `kind/name` for `include`, `disabled`, and route filters, and the `name` field of a skill, instruction, agent, or prompt that has one. MCP servers and hooks keep their content and change only their key or file name. Renaming onto a name another item uses, or naming one item with two keys, blocks the destinations that receive either item. A key that matches nothing prints a warning. Renaming an item that was already delivered removes the old copy and writes the new one, like any rename in the library.

## `profiles`

Starting with **0.9.0**, one configuration can hold several named profiles, so one file replicated across machines syncs a different segment on each ([decision 0024](../decisions/0024-sync-profiles.md)). A profile is a name that routes opt into; it selects content by selecting routes.

```jsonc
"profiles": {
  "work": { "description": "Work machine only", "when": { "host": ["X1*"] } },
  "windows": { "when": { "os": ["windows"] } },
  "experiments": { "default": false },
},
"routes": [
  // No profiles: applies on every machine and every run
  { "sources": ["library"], "destinations": ["claude", "agents"] },
  { "sources": ["work-skills"], "destinations": ["claude"], "profiles": ["work"] },
  { "sources": ["library"], "destinations": ["vscode"], "profiles": ["windows"] },
  { "sources": ["lab"], "destinations": ["claude"], "profiles": ["experiments"] },
],
```

| Key           | Default | Meaning                                                                            |
| ------------- | ------- | ---------------------------------------------------------------------------------- |
| `description` | —       | Shown by `skillsinc profiles`                                                      |
| `default`     | `true`  | `false` applies the profile only when selected by name (below)                     |
| `when`        | —       | Apply by default only where every listed condition holds; omit to apply everywhere |

`when` takes any of:

| Key    | Matches when                                                                                              |
| ------ | --------------------------------------------------------------------------------------------------------- |
| `host` | Any glob matches the host name, case-insensitively, either the full name or the part before the first `.` |
| `os`   | The system is one of `windows`, `macos`, `linux`                                                          |
| `env`  | Every variable matches: a value glob, `true` (set and non-empty), or `false` (unset or empty)             |

**Which profiles are active**, first match wins:

1. `--profile NAME` on `plan`, `sync`, or `profiles` (repeatable, comma-separated, globs such as `'*'`). An unknown name is an error.
2. `SKILLSINC_PROFILES=work,home` in the environment: a per-machine choice kept out of the shared file. Names this configuration does not define print a warning, so one variable can serve several configurations.
3. Each profile's `default` and `when`.

Either explicit choice replaces the defaults and ignores `when`; an empty `--profile ""` is an error rather than a fallback. On Windows, `env` variable names ignore case. Scheduled jobs see only the variables listed in [scheduling](scheduling.md#environment), so `schedule install` warns when a profile's `env` condition reads any other variable; set `SKILLSINC_PROFILES` on that machine instead. Run `skillsinc profiles` to see each profile, whether it is active on this machine, and why. `SKILLSINC_HOSTNAME` overrides the host name `when` sees.

**What an inactive profile does.** Its routes are dropped from the run. A destination that receives something from an active route is planned as usual, so anything an inactive route delivered there before is removed on that sync, exactly like narrowing a route's `include`. A destination that only inactive routes reach is left alone, like `"enabled": false`: it is neither written nor destroyed, so a machine never touches harness folders outside its profiles. `--destination` naming such a destination is an error. Sources that no active route reads are not read or fetched.

A narrower `--profile` on a one-off run therefore removes the other profiles' items from shared destinations until the next run with the full set (a scheduled sync restores them). Preview with `skillsinc plan --profile NAME` first.

A configuration without `profiles` behaves exactly as before. Versions before 0.9.0 reject the `profiles` keys, so upgrade every machine that shares the file before adding them.

## MCP server secrets

Starting with **0.11.0**, a library MCP server can refer to values that stay on each machine instead of in the library ([decision 0029](../decisions/0029-mcp-secrets-and-import.md)). Write `${secret:NAME}` anywhere in a string, alone or inside a longer one:

```json
{
  "type": "http",
  "url": "https://ha.example.net/${secret:HOME_ASSISTANT_PATH}"
}
```

```json
{
  "command": "npx",
  "args": ["-y", "some-mcp"],
  "env": { "API_KEY": "${secret:SOME_API_KEY}" }
}
```

Each machine supplies the values in `secrets.json` beside its user configuration (`~/.config/skillsinc/secrets.json`, or the file `$SKILLSINC_SECRETS` names), a JSONC object of names to strings:

```jsonc
// Never commit this file.
{
  "HOME_ASSISTANT_PATH": "private_...",
  "SOME_API_KEY": "...",
}
```

A name missing from the file is read from the environment variable `SKILLSINC_SECRET_<NAME>`, upper-cased with `.` and `-` turned into `_` (`${secret:ha.token}` reads `SKILLSINC_SECRET_HA_TOKEN`; case-insensitive on Windows). Other environment variables are never read, so a library cannot ask for arbitrary credentials. SkillSinc replaces every reference before converting the server, so Claude Code, Copilot CLI, VS Code, and Codex all receive the plain value. Names use letters, digits, `_`, `.`, and `-`. A reference may not appear in `type`. VS Code's own `${env:...}` and `${input:...}` are left for VS Code.

Only trusted sources may use secrets: a local `path` source by default, a Git remote only with `"secrets": true` on that source, since a server's URL or command could send the value anywhere. Secrets are never resolved for a [project configuration](projects.md), whose harness files (`.mcp.json`, `.vscode/mcp.json`) are usually committed; there a reference is an item error.

If a reference cannot be resolved on a machine, that server is an item error there: every destination it is routed to is blocked and unchanged until the secret is added, and other destinations sync. Plans, reports, history, and error messages never show a value. The `generic` profile copies the library file as written, so exports keep the references. Keep `secrets.json` out of any repository and out of folders you replicate to machines that should not have it. Versions before 0.11.0 copy `${secret:...}` as literal text, so upgrade every machine before using references.

### Import a server from a harness

`skillsinc mcp import` copies a server you added in a harness into a source library:

```sh
skillsinc mcp import home-assistant --from claude --into private --secret url
```

| Option                  | Meaning                                                                                                                                                                                                   |
| ----------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--from DESTINATION`    | Required. A configured destination; its profile says which file to read (`~/.claude.json`, `mcp-config.json`, VS Code's `mcp.json`, or Codex's `config.toml`)                                             |
| `--into SOURCE`         | The local source to write `mcp/<name>.json` into; required when there is more than one. Remote sources are refused                                                                                        |
| `--secret FIELD[=NAME]` | Repeatable. Moves a text field (`url`, `env.API_KEY`, `headers.Authorization`, `args.2`) into `secrets.json` and writes `${secret:NAME}` in its place. Default name: `HOME_ASSISTANT_URL` for `url` above |
| `--as NAME`             | Name the library definition differently                                                                                                                                                                   |
| `--force`               | Replace an existing definition                                                                                                                                                                            |
| `--dry-run`             | Print the definition and the secrets it would store; write nothing                                                                                                                                        |

The harness entry is translated back into the library format: Codex's `http_headers`, `enabled_tools`, `enabled = false`, and timeouts become `headers`, `tools`, `enabled`, and `startupTimeoutSec`/`toolTimeoutSec`, and fields only one harness understands go under `profiles.<profile>`. A Claude Code server added with `--scope local` is found in its project's entry in `~/.claude.json`; when several projects define it, run the import from the project folder you mean. Import changes neither the configuration nor the harness. It checks the definition as a sync would, and refuses: a missing library root (it is never created), a link or junction anywhere from the root to the file, a path outside the root, a secrets file inside any configured library, `--secret` where the reference could not be resolved (a project configuration, a source with `"secrets": false`, or `type`), one field named twice, one secret name for two values, and replacing a different stored value (unless `--force`). Definitions and the secrets file are replaced atomically; the secrets file is restricted to its owner (an owner-only ACL on Windows) before any value is written, and a lock beside it serializes concurrent writers. Afterwards, route `mcp/<name>` to the destinations that should have it, run `skillsinc plan`, then `skillsinc sync --adopt -d <destination>` to take over the existing entry. On every other machine, add the secret to that machine's `secrets.json` before its next sync.

## Removing things

### Disable resources while preserving their sources

Starting with **0.4.0**, set `sources.<name>.disabled` to suppress individual skills, instructions, agents, prompts, MCP servers, resources, hooks, or files items across every route from that source:

```json
{
  "sources": {
    "library": {
      "path": "~/my-agent-library",
      "disabled": [
        "skills/old-skill",
        "instructions/old-rule",
        "resources/old-resource"
      ]
    }
  }
}
```

This is a source entry within a complete configuration; keep its destinations and routes. Selectors are case-sensitive `kind/name`, `plugins/plugin/kind/name`, or `plugins/plugin` for a copied plugin. Kinds are `skills`, `instructions`, `agents`, `prompts`, `mcp`, `resources`, `hooks`, `files`, or `*`; names and plugin names accept glob patterns. Use logical item names, without `.md`, `.instructions.md`, or `.json` extensions. `skills/review` also matches a plugin's skill named `review`; use `plugins/kit/skills/review` to limit it to that plugin. Invalid selectors or non-string lists fail configuration validation.

Precedence is explicit: route `include` selects items; that route's `exclude` drops them; any remaining match from another route can still select them. A source's `disabled` list then overrides **all** routes, including explicit includes and `allow_lossy`. It affects only that named source. Remove a selector to enable the item again. Source files are never edited, moved, or deleted. Disabled items are still read and validated with their source; a broken source still blocks cleanup.

Run `skillsinc plan --verbose` or `skillsinc plan --json` before syncing. Selected disabled items appear under `skipped` with the reason `disabled by sources.<name>.disabled`; proposed removals and ownership releases appear in `changes`. Planning does not apply them. Disabling stops future emission; cleanup happens only on an explicit or already scheduled sync. Unedited managed files, blocks, and JSON/TOML entries are removed. Edited output whose whole managed unit is retired is preserved and released from ownership (`forget`). If a shared block or entry still contains enabled resources, disabling must not overwrite edits to that unit: the destination is blocked for review instead. Since **0.7.0** this guard covers only the files a disabled item would write (such as `CLAUDE.md`, `AGENTS.md`, `settings.json`, or an MCP config file), even when route filters also exclude that item; edits elsewhere, such as a `uv.lock` a skill rewrites, get the ordinary `overwrites local edits` repair. Earlier versions blocked every overwrite of edits in the destination. Unmanaged content is preserved. Re-enabling does not authorize overwriting released local edits: review any ownership conflict before adopting or restoring source content.

Setting a whole destination's `enabled` to `false` instead freezes it, including cleanup: previously generated content can remain active in its harness. To remove redundant generated content, keep the destination enabled, disable the source resource, inspect the plan, and sync only the intended destinations. Existing scheduled syncs also use the changed configuration; pause them separately before editing if cleanup must wait.

Preserved edited output can also remain active in its harness after a `forget` action. Disabling source emission cannot guarantee deactivation while preserving such live local edits. Review retained files, blocks, or entries and move or remove their local content deliberately after saving it elsewhere when deactivation is required.

Versions through 0.3.x reject the new `disabled` key. Upgrade before adding it. On older versions, use `routes[].exclude` on every applicable route to suppress an item without deleting its source. Before downgrading, translate disabled selectors into exclusions on every applicable route, then remove the new key; simply dropping the key would re-enable those resources.

### Remove distributed output

- Remove an item from a route (or the library): the next sync deletes its
  unedited managed files, blocks, and entries. Locally edited content is left
  in place and released from ownership; review the plan for `forget` actions.
- Leave an item out of a source's `include`: same as removing it from the library.
- Delete a destination from the configuration (starting with **0.6.0**): the
  next full `sync` removes everything SkillSinc owns there, as if every item
  had been removed, then forgets the destination's manifest. The plan lists it
  as `<name> (removed from configuration)`. `--destination` runs leave removed
  destinations alone.
- Set `"enabled": false`: the destination is left exactly as it is.
- Point a destination at a new `path`: the plan refuses until you delete the old manifest named in the error, which releases the old files without deleting them.

Folders are removed only when they become empty. A skill folder that also holds files SkillSinc did not write, such as a `.venv` or cache a skill's script created, keeps those files and the folder; delete them by hand if you no longer want them. Released (`forget`) files stay active in the harness until you delete or restore them, because SkillSinc no longer owns them.

SkillSinc keeps state like Terraform: each destination's manifest records what
SkillSinc owns and which configuration file last synced it, and every sync
reconciles that state with the configuration. Only manifests recorded by the
configuration file being synced are destroyed when their destination
disappears; another existing configuration's manifests are left alone. A
manifest with no known owner (written before 0.6.0 and never synced since, or
recorded by a configuration file that no longer exists) prints a warning and is
never touched; sync once with the configuration that owns it, or delete the
named manifest to release its files. A removed destination whose folder is now a configured source is blocked, never
cleaned. Renaming a destination that keeps its
path blocks the old name's cleanup instead of deleting files the new name
needs: rename `<old>.json` in the manifests folder to `<new>.json`, as the
error explains.

SkillSinc has no automatic backup or rollback. Before adopting existing content
or editing routes, copy any files you may want to restore and keep the source
library under version control. To recover a prior library version, stop the
scheduled sync with `skillsinc schedule remove`, restore the intended source
version, inspect `skillsinc plan`, and sync when the result is correct. A
destination edit to content that is still routed is overwritten by the source;
copy that edit into the library first if you intend to keep it.

To uninstall the tool, remove the scheduled job while the executable is still
available, then use the package manager that installed it:

```bash
skillsinc schedule remove
uv tool uninstall skillsinc
```

The package manager does not remove your library, configuration, manifests, or
distributed content. Keep ownership records if you intend to reinstall or resume
management; removing them makes existing output unmanaged. Older releases may
not understand a newer configuration or manifest: preserve both before a
downgrade, use documentation for that version, and preview before syncing.

## Migrating from TOML

Builds before 0.1.0 read `config.toml`. SkillSinc now refuses a `.toml` file, and names it when `config.json` is missing but `config.toml` sits beside it. The keys are unchanged; only the syntax moves:

| TOML                                     | JSONC                                          |
| ---------------------------------------- | ---------------------------------------------- |
| `version = 1`                            | `"version": 1,`                                |
| `[sources.library]` + `path = "..."`     | `"sources": { "library": { "path": "..." } }`  |
| `[sources.x.layout]` + `skills = "pkgs"` | `"x": { ..., "layout": { "skills": "pkgs" } }` |
| `[destinations.claude]` (empty table)    | `"destinations": { "claude": {} }`             |
| `[[routes]]` (one per route)             | `"routes": [ { ... }, { ... } ]`               |
| `# comment`                              | `// comment`                                   |

Alternatively, run `skillsinc init` to write a fresh `config.json` beside it, then copy your sources, destinations, and routes into it. Delete `config.toml` afterwards.
