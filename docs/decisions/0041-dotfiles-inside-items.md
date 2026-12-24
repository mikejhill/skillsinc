# 0041: Dotfiles inside items are delivered

This record separates finding items from copying their contents, so an item's own dotfiles reach every destination. It is for anyone changing what SkillSinc leaves out of a skill, a `files` folder, or a copied plugin.

- **Status:** Accepted
- **Date:** 2026-12-24
- **Amends:** [0037](0037-files-kind-and-profile.md) and [0039](0039-copied-plugins-and-agent-plugins.md) (what `exclude` drops by default)

## Context

A source's `exclude` answered two questions with one list of names: which files and folders are items, and which files inside an item are copied. The default `.*` suits the first and broke the second. A skill could not ship a `.gitignore` template, a `.github/` folder, or a script's `.npmrc`, and a plugin copied "unchanged" was not. Nothing reported the loss, against the principle of making losses visible.

A library author cannot fix this, because `exclude` belongs to each user's configuration.

## Options

| Option                                      | Why not                                                                                       |
| ------------------------------------------- | --------------------------------------------------------------------------------------------- |
| Only report dropped files                   | Items still arrive incomplete                                                                 |
| Opt in per source                           | Authors cannot rely on it                                                                     |
| Let an item declare its dotfiles            | Ties portable skills to SkillSinc                                                             |
| Follow the library's `.gitignore`           | Not every library is a Git repository, and results would differ with a machine's Git settings |
| **Deliver, except names known to be wrong** | Chosen                                                                                        |

## Decision

- **Finding items is unchanged.** Hidden names, `INTENT.md`, `*.intent.md`, `__pycache__`, and `*.pyc` are never items, so `skills/.draft/` stays private.
- **Inside an item, dotfiles are delivered**, for every kind that holds a folder and every destination. A built-in list (`contents.py`) keeps out likely secrets, version control, environments, caches, and operating system leftovers, at any depth and ignoring letter case. Names that document settings (`.env.example`, `.env.sample`, `.env.template`, `.env.dist`) are delivered.
- **Authoring notes are dropped only where they describe the item**: at its top, and in a copied plugin also in `skills/`, `agents/`, `commands/`, and each `skills/<name>/`. `assets/INTENT.md` is content.
- **A package that is itself one item** (an APM package with a root `SKILL.md` or plugin manifest) keeps its top-level dotfiles out, because they configure its repository.
- **An `exclude` in the configuration means what it always did**: it replaces every default, for items and their contents, by name at any depth.
- **Withheld files are visible.** `plan` and `sync` list them per item with `--verbose` and in `--json` (`destinations[].withheld`). Likely secrets are named without `--verbose` too, since a missing `.env` is either a leak avoided or a broken item.

## Consequences

- An upgrade delivers files that were left out before, also from remote sources. If such a file already exists at the destination and SkillSinc does not own it, the destination is blocked until `--adopt`, as for any unmanaged file. The release notes must say so.
- Notes nested deeper in a `files` folder (`files/acme/jira/INTENT.md`) are now delivered. Keep them at the item's top, or set `exclude`.
- The list needs upkeep, and it judges names, not contents: a token in a `.npmrc` is delivered.
- A delivered `.gitignore` affects only its own folder and below, as it already does in the library.
