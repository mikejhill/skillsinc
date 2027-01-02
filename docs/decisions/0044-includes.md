# 0044: Included configuration files

This record adds a top-level key that merges other configuration files under the current one. It is for anyone changing how configuration is read, or adding a key that files should be able to override.

- **Status:** Accepted
- **Date:** 2027-01-01
- **Amends:** [0011](0011-jsonc-configuration.md) (`null` now has one meaning)

## Context

[Sync profiles](0024-sync-profiles.md) let one file serve several machines, but every difference then sits in the shared file, along with each machine's private paths. People who keep shared settings in a dotfiles repository want the reverse: a shared file, and a small file per machine with only what differs. Generating the file from a template would need a build step, and edits to the output would be lost.

A merge can lose things, and SkillSinc deletes the output of a destination that leaves the configuration, so a mistake here costs more than in most tools.

## Decision

- **`includes` is a list of files, merged weakest first, with the current file last.** Merging happens in memory on every run.
- **One rule for objects: merge key by key; replace everything else whole; `null` removes.** This is JSON Merge Patch (RFC 7396), so there is no second grammar for deleting. `null` that removes nothing stays an error, which keeps typos loud.
- **A source's location is one choice.** `path`, `github`, and `git` exclude each other, so naming one drops an inherited other. Without this, changing a remote to a local path would take a `null` for each old key.
- **Routes get an optional `name`.** Routes are a list, and matching them by position or content breaks when the shared file changes. A named route merges into the included one; any other is appended. Order never affects what is delivered.
- **Routes get `enabled`.** A list has no key to set to `null`. A destination only disabled routes reach is frozen, like one only inactive profiles reach, so switching off a route never empties a harness folder.
- **Dangling names are errors.** Removing a source that an enabled route uses fails instead of narrowing the route.
- **An included file is a whole configuration file**: it needs `version`, so an empty or truncated file is refused instead of merging as nothing. `project` is refused, since an include must not move a configuration's state.
- **Each layer is checked for shape before it merges.** A value where an object belongs would erase what earlier files set, and a later file could hide it from validation.
- **A destination may not change a file the run reads.** A retired destination could own the folder an included file sits in, so such a plan is blocked.
- **Disabling a route equals removing it** where other routes still deliver: local edits to a block they share are overwritten, and `plan` says so. Only `disabled` on a source blocks that.
- **Relative paths belong to the file they are written in.** A file reached twice merges once, at its first place, so shared bases do not double routes or undo overrides.
- **The file being run owns the state.** Manifests, history, and one-time upgrades are keyed to it, and included files are never written.
- **`plan` prints the merge** with the file behind each value. `sync` prints one line, because a scheduled run would repeat the rest in every log entry.

## Alternatives considered

- **Appending lists.** A machine could then add to a shared `disabled` but never take from it, and the same key would mean different things in one file and in two.
- **Routes as an object.** It would match the other sections but break every existing file or need two forms forever.
- **Warning about an unreadable include and going on.** The rest of the configuration would lack destinations, and the sync would delete their output.

## Consequences

- Earlier versions reject `includes`, `name`, and `enabled` on routes. Upgrade each machine before its file uses them.
- Taking a value out of a shared file makes a `null` for it elsewhere an error until that line is removed.
- The editor schema checks that entries are complete only in files without `includes`, because elsewhere they may be overrides.
