# 0028: Claude-scoped and nested instructions

Status: Accepted

## Context

Library instructions use Copilot's format: `<name>.instructions.md` directly under `instructions/`, scoped by `applyTo`. Claude Code rules are scoped by a `paths` list and may sit in subfolders of `rules/`. A library rule written the Claude way lost its `paths`: SkillSinc reported "drops frontmatter: paths" and the rule became always loaded, which `allow_lossy` let through. A subfolder of `instructions/` was skipped without a warning.

## Decision

- **`paths` is accepted as an instruction's scope.** `claude` writes it as `paths`. `copilot` and `vscode` rewrite it to a comma-separated `applyTo`; brace alternatives are expanded first (`*.{ts,tsx}` becomes `*.ts,*.tsx`), and a pattern that still holds a comma is a loss. `codex` turns it into advisory text, as it does `applyTo`. An instruction that sets both `applyTo` and `paths` is an item error, since neither can be chosen safely.
- **Subfolders of `instructions/` are read.** Folders only organize the library. The item name stays the file stem, so selectors, `rename`, and every harness's output are unchanged, and one name in two folders is an item error. Excluded and hidden folders, links, junctions, and other kinds' folders are skipped, and a `layout.instructions` of `"."` stays flat, so the walk never reads skills or agents as instructions or leaves the library. Duplicate names are compared ignoring letter case, since the flat outputs would collide on case-insensitive file systems. Agents and prompts stay flat, because a subfolder there already means a plugin part.

Mirroring folders into item names (`instructions/python/setup`) was rejected: names would hold `/`, which selectors, `rename`, and the flat layouts of Copilot, VS Code, and Codex cannot carry, and Claude Code loads a rule the same way in any folder.

## Consequences

Libraries that already use `applyTo` and flat folders behave exactly as before. A library that relied on a subfolder being ignored now distributes its contents; exclude the folder to keep the old behavior. Older clients still drop `paths` and skip subfolders.
