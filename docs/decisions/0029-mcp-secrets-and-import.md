# 0029: Machine-local secrets in MCP servers, and importing servers from a harness

Status: Accepted

## Context

SkillSinc already writes library MCP servers (`mcp/<name>.json`) into Claude Code, Copilot CLI, VS Code, and Codex ([decision 0002](0002-mcp-server-entries.md), [decision 0010](0010-mcp-server-options.md)). Two things kept people from moving their servers into a shared library:

- **Secrets.** A Home Assistant server is a URL whose path is a token; others need an API key in `env` or an `Authorization` header. The library is a Git repository, so those values would be committed. The harnesses cannot fill them in for us consistently: Claude Code and Copilot CLI expand `${VAR}` in some fields, VS Code has `${input:...}` and `${env:...}`, and Codex expands nothing ([harness profiles](../guides/harness-profiles.md)). None of them expands a variable inside a URL.
- **Getting servers in.** A server added with `claude mcp add` exists only in that machine's `~/.claude.json`. Moving it into the library meant copying JSON by hand, translating Codex keys back, and then running `sync --adopt`.

## Decision

- **`${secret:NAME}` references.** Any string in a library MCP server (including `profiles.<profile>` overrides and plugin `.mcp.json` servers) may contain `${secret:NAME}`, alone or inside a longer string (`Bearer ${secret:TOKEN}`). SkillSinc replaces each reference while reading the source, before any profile sees the server, so every harness gets the same plain value and Codex's "does not expand variables" loss does not apply. Names use letters, digits, `_`, `.`, and `-`, starting with a letter or `_`. The `secret:` prefix keeps the syntax apart from VS Code's `${env:...}` and `${input:...}`, which are still passed through for VS Code to expand.
- **Where values live.** Each machine looks a name up in its secrets file, then in the environment variable `SKILLSINC_SECRET_<NAME>` (upper case, `.` and `-` as `_`; case-insensitive on Windows). No other variable is read, so a library cannot pull arbitrary credentials such as cloud keys out of the environment. The file is `secrets.json` (JSONC) beside the user configuration (`~/.config/skillsinc/secrets.json`), or the path in `$SKILLSINC_SECRETS`. It maps names to strings. SkillSinc writes it atomically through an owner-only temporary file (mode 0600, or an owner-only ACL set with `icacls` on Windows). It is never part of a source.
- **Who may use them.** A local source may; a Git remote may only with `sources.<name>.secrets: true`, because a server's URL or command can send a value to any host. A project configuration never resolves references, because its harness files (`.mcp.json`, `.vscode/mcp.json`, `.codex/config.toml`) are usually committed. `type` may not hold a reference, since transport errors quote it. In each refused case the server is an item error.
- **Fail closed per item.** A reference that cannot be resolved (unknown name, invalid name, unreadable or malformed secrets file) makes that server an item error ([decision 0022](0022-item-errors-and-renames.md)): each destination it is routed to is blocked and left unchanged, and other destinations sync. A server is never written with an empty value or with the reference text.
- **Values are never shown.** Error messages name the secret and the file, never a value. Plans, JSON reports, and history already show only paths and actions. The manifest keeps the digest of the resolved entry, so changing a secret on one machine is an ordinary update there. The `generic` profile copies the library file byte for byte, so an export keeps the references.
- **`skillsinc mcp import NAME --from DESTINATION`.** Reads one server from the harness file of a configured destination and writes `mcp/<name>.json` into a local source (`--into`, required when there are several). The server is translated back into the library format by the destination's profile: Claude Code and VS Code keep the common fields and put the rest under `profiles.<profile>`; Copilot CLI is copied as written; Codex maps `http_headers`, `enabled_tools`, `enabled = false`, and the timeouts back to library fields and puts other keys under `profiles.codex`. For Claude Code, a server found only in a project's local scope (`projects.<folder>.mcpServers` in `~/.claude.json`) is imported from there. `--secret FIELD[=NAME]` (repeatable; `url`, `env.API_KEY`, `headers.Authorization`, `args.2`) moves a text field into the secrets file and writes the reference in its place; the default name is the server and field in upper case (`HOME_ASSISTANT_URL`). `--as` renames, `--force` replaces an existing definition, `--dry-run` writes nothing. Remote sources are refused, because their checkout is a cache. Import does not create a missing library root (on an unmounted drive that would make the next sync see an empty library and remove its output), writes nowhere outside the root or through a link or junction, refuses one secret name for two values, and does not replace a different stored value without `--force`.
- **Import does not route or adopt.** Routing stays an explicit configuration edit, and the existing harness entry is taken over by the next `sync --adopt`, which shows in the plan first. Import never edits the configuration or the manifest.

Rejected alternatives:

- Relying on each harness's own expansion: Codex has none, and no harness expands a URL.
- An OS keychain (Windows Credential Manager, macOS Keychain) as the store: a new dependency and a platform matrix for a first version. The lookup sits behind one class, so a keychain can be added as another provider later.
- Keeping secrets in the configuration file: a configuration is often replicated between machines or shared; a separate file can be kept out of that.

## Consequences

- One library definition serves every machine, and each machine supplies its own token. A machine that lacks a secret blocks only the destinations that would receive that server until it is added or the route is narrowed with a sync profile.
- Resolved values are written in plain text into harness files (`~/.claude.json`, `config.toml`), as the harnesses themselves store them.
- A secret already committed to a library stays in that repository's history; rotate it after moving it to the secrets file.
- Versions before this release read `${secret:NAME}` as literal text and would write it into harness files; upgrade every machine before using references.
