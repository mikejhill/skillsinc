# 0037: The `files` kind and the `files` profile

This record adds a generic kind for folders and files that SkillSinc copies without understanding, and a profile that places them in any directory. It is for anyone delivering content that no harness reads natively, such as skill context files, templates, or snippets.

- **Status:** Accepted; amended by [decision 0039](0039-copied-plugins-and-agent-plugins.md)
- **Date:** 2026-12-18

## Context

An organization wants one shared library to deliver everything its users' agents need: skills, instructions, hooks, and folders of context files that a separate tool (`skill-context`) injects when a matching skill loads. The context files live at `~/.agents/context/<name>/` (and `<repo>/.agents/context/` in a project), as folders with a `CONTEXT.md` plus supporting files, or as single Markdown files.

No existing kind fits:

- `resources` ([decision 0003](0003-resources-and-claude-imports.md)) holds single `.md` files only, and the `claude` profile imports every resource into `CLAUDE.md`, which loads it on every prompt.
- A `context` kind would tie SkillSinc to one framework's file layout, which is not a standard (Mike, 2026-12-17). A generic copy kind is acceptable.

Two more constraints come from where the files go. `~/.agents/context` lies inside `~/.agents`, which an `agents` destination already owns, and destinations could not nest. And sub-organizations must be able to swap one organization context for their own without forking the library.

## Decision

- **Library format.** Each entry in `files/` is one item, selector `files/<name>`: a folder (`files/acme/`, every file under it) or a single file (`files/notes.md`). The name is the entry's full name, extension included, and follows the usual path-safe rule. Bytes and the executable bit are copied exactly; nothing is parsed. The source's `exclude` patterns (hidden files, `INTENT.md`, `*.intent.md`, and so on) apply at every depth. Two names differing only in letter case are an item error. A folder with nothing left to copy is skipped with that reason. `layout.files` renames the folder; `rename` renames the item and moves every file under the new name.
- **`files` profile.** A destination with `"profile": "files"` places each item at `<path>/<name>`: a folder's files under `<path>/<name>/`, a single file at `<path>/<name>`. It has no default path, at the user level or in a project, so `path` is required. It refuses every other kind. Files are owned, reconciled, and removed like any other output, so dropping or disabling an item removes its files, and local edits are released rather than overwritten.
- **Other profiles.** `generic` copies items verbatim in the library layout, at `files/<name>`, like every other kind. Every harness profile (`claude`, `copilot`, `vscode`, `codex`, `agents`) refuses the kind with a hint to route it to a `files` destination.
- **Nested destinations.** A `files` destination may sit inside another destination's directory (`~/.agents/context` inside `~/.agents`). No other destination may nest, and two destinations still may not share a directory. The planner blocks the outer destination if it would write, or still owns, any path inside the inner one or a file at one of the inner root's parent folders, naming the path and the inner destination; the inner destination syncs normally. Removing either destination from the configuration destroys its output as usual, unless the one that stays owns a path inside the removed one's root.
- **Collisions.** Two sources delivering the same `<name>` to one `files` destination with different content block that destination, as any two items writing one path do. So does a file at a path another item needs as a folder (`files/acme` as a file from one source, `files/acme/` from another), in every profile. Libraries should therefore put their files under their own name (`files/acme/`, `files/acme-payments/`).
- **Overrides.** An organization publishes each context, or each related group, as its own item (`files/acme-java`). A sub-organization's or user's configuration lists that selector in the source's `disabled` and ships its own item instead. No `replaces` field or other framework metadata is read.

## Consequences

- SkillSinc stays unaware of skill context: the same kind delivers templates, editor snippets, or dotfile-like folders.
- An organization library is an ordinary library: hooks, the fallback instruction, and `files/` reach every user from one source. [`examples/organization-library`](../../examples/organization-library) is the reference, and an end-to-end test syncs it.
- A project configuration routes `files/*` into `<repo>/.agents/context` with a `files` destination; there is no default, because the folder is a convention of the consuming tool.
- The overlap rule now has one exception. A future profile that needs to nest gets its own decision.
