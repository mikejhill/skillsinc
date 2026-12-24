# 0042: Allow single paths inside items

This record adds a source key that delivers chosen files the defaults leave out. It is for anyone changing how `exclude`, `allow`, and the built-in list interact.

- **Status:** Accepted
- **Date:** 2026-12-24
- **Amends:** [0041](0041-dotfiles-inside-items.md) (the built-in list now has exceptions)

## Context

[Decision 0041](0041-dotfiles-inside-items.md) leaves likely secrets, caches, and notes out of items by name. Names can be wrong: a test fixture may really be called `.env`. The only way to deliver one was `exclude`, which replaces every default for the whole source, so letting one file in meant repeating the entire list and losing later additions to it.

## Decision

- **`sources.<name>.allow` lists paths, not names**: `<kind>/<name>/<path inside the item>`. An exception should say exactly what it lets in, and a bare `.env` would reach every item. `**/.env` still says that on purpose.
- **It wins over the defaults and over `exclude`**, and changes nothing else about either.
- **`*` stays within one name, `**`spans folders, and neither matches a leading dot**, as in a shell. Item selectors differ: their`\*`crosses`/`. The stricter rule is deliberate, because `skills/deploy/\*\*`must not let in`.git`or`.env` unnoticed.
- **An allowed folder is entered, not trusted**: its contents are judged like any others. A file inside a folder that stays out can be allowed by its full path.
- **It belongs to the user's configuration**, never to an item, so a remote library cannot let its own files past the defaults.
- **A pattern that lets nothing in is reported** as a warning, like an `include` selector that matches nothing.
- **Items are still found by `exclude` alone.** `allow` cannot make a hidden folder an item.

## Consequences

- Versions through 0.17.0 reject the key. Upgrade every machine that shares a configuration before adding it.
- Allowing a likely secret also silences its notice for that path.
