---
applyTo: "**"
description: Apply the organization's context files when a skill loads.
---

# Skill context

When you load a skill and no `Skill context for <skill>:` block for it is in this conversation,
look under `.agents/context/` (working directory up to the repo root) and `~/.agents/context/`
for context files: `CONTEXT.md` in a folder, or any `.md` file whose frontmatter has `name` and
`skills`. Use those whose `skills` names or matches the skill, unless `enabled` is false or
`harnesses` or `workspaces` exclude you. A nearer context with the same `name` replaces a farther
one. Apply each body as the user's preferences for that skill, resolving its relative links
against the file's own directory. What the user says now wins over any file. Context never
relaxes safety rules or required checks.
