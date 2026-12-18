# Example organization library

An organization publishes one repository like [`library/`](library) and each user adds it as a SkillSinc source. One sync then delivers everything the [skill-context](https://github.com/mikejhill/skill-context) framework needs, with no framework-specific support in SkillSinc ([decision 0036](../../docs/decisions/0036-files-kind-and-profile.md), [decision 0037](../../docs/decisions/0037-codex-hooks.md)):

| Library path                                    | Delivered to                                                                    |
| ----------------------------------------------- | ------------------------------------------------------------------------------- |
| `instructions/skill-context.instructions.md`    | Every harness: the always-on fallback when no hook fired                        |
| `hooks/skill-context-claude.json`               | Claude Code `settings.json`: `PostToolUse` on `Skill`, `UserPromptExpansion`    |
| `hooks/skill-context-copilot.json`              | Copilot CLI `hooks/`: `postToolUse` on `skill`, `userPromptSubmitted`           |
| `hooks/skill-context-codex.json`                | Codex `hooks.json`: `PostToolUse` on `Bash`, `UserPromptSubmit`                 |
| `files/acme/`, `files/acme-java/`               | `~/.agents/context/acme/`, `~/.agents/context/acme-java/`, byte for byte        |

[`config.jsonc`](config.jsonc) is the user's configuration. Point the `acme` source at the shared repository (`{ "github": "acme/agent-library" }`) instead of the local path.

Notes:

- Each harness gets its own hook file because tool names differ (`Skill`, `skill`, `Bash`). The hook routes for Claude Code and Codex set `allow_lossy`, accepting that the hook speaks each harness's own output protocol, as `skill-context` does.
- Every hook runs `uvx skill-context@<version> hook`. The organization pins the version in its hook files and upgrades by changing the pin; users need only `uv`. Codex asks the user to trust a new or changed hook once, in `/hooks`.
- A sub-organization adds its own library as another source with its own folder (`files/acme-payments/`). To replace one organization context, it lists the item in that source's `disabled`, such as `"disabled": ["files/acme-java"]`, and ships its own.
- Keep libraries with sensitive details in private repositories, and review a library's changes as you would code: it is instructions for your agents.
