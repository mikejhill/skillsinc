"""Compare a destination's desired content with its files and ownership records."""

from __future__ import annotations

import os
import stat
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from skillsinc.blocks import ManagedBlock
from skillsinc.entries import EntryFile, JsonDocument, Removal, Setting
from skillsinc.exceptions import ConflictError
from skillsinc.manifest import Manifest, OwnedBlock
from skillsinc.models import Digest, EntryOutput, FileOutput
from skillsinc.paths import DiskSpelling, destination_file
from skillsinc.plan import Action, Change

UNMANAGED = "exists but is not managed by SkillSinc; review it, then rerun with --adopt"
EDITED = "edited since SkillSinc wrote it, so it is left in place and released"
BOTH = (
    "wanted in more than one form (whole file, managed block, config entries);"
    " route it one way"
)
EXECUTABLE = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
ALL_PATHS: frozenset[str] = frozenset({"\0"})
"""``protect_edits`` value that protects every path in the destination."""


class DestinationDiff:
    """Produce preconditioned changes for one destination directory."""

    def __init__(
        self,
        root: Path,
        manifest: Manifest,
        *,
        adopt: bool,
        outside: frozenset[str] = frozenset[str](),
        protect_edits: frozenset[str] = frozenset[str](),
    ) -> None:
        self._root = root
        self._manifest = manifest
        self._adopt = adopt
        self._outside = outside
        self._protect_edits = protect_edits
        self._disk = DiskSpelling()
        self._blocks = ManagedBlock()
        self._former: dict[str, list[str]] = defaultdict(list)
        self._changes: list[Change] = []
        self._errors: list[str] = []

    def compare(
        self,
        files: Mapping[str, FileOutput],
        blocks: Mapping[str, Sequence[tuple[str, str]]],
        entries: Mapping[str, Sequence[EntryOutput]] | None = None,
    ) -> tuple[tuple[Change, ...], tuple[str, ...]]:
        """Return ``(changes, errors)``; any error blocks the whole destination."""
        wanted = entries or {}
        overlap = sorted(
            (set(files) & set(blocks))
            | (set(files) & set(wanted))
            | (set(blocks) & set(wanted))
        )
        if overlap:
            return (), tuple(f"{path}: {BOTH}" for path in overlap)
        removed = sorted(set(self._manifest.files) - set(files))
        for path in removed:
            self._former[path.casefold()].append(path)
        for path in sorted(files):
            self._guarded(path, lambda p=path: self._desired_file(files[p]))
        respelled = {path for change in self._changes for path in change.respells}
        for path in removed:
            if path not in respelled:
                self._guarded(path, lambda p=path: self._removed_file(p))
        for path in sorted(set(blocks) | set(self._manifest.blocks)):
            sections = sorted(blocks.get(path, ()))
            self._guarded(path, lambda p=path, s=sections: self._block(p, s))
        for path in sorted(set(wanted) | set(self._manifest.entries)):
            outputs = {output.entry: output for output in wanted.get(path, ())}
            self._guarded(path, lambda p=path, o=outputs: self._entries(p, o))
        return tuple(self._changes), tuple(self._errors)

    # Files

    def _desired_file(self, output: FileOutput) -> None:
        """Plan a file that should exist with ``output``'s content."""
        path = output.path
        current = self._read(path)
        former = tuple(
            other
            for other in self._former.get(path.casefold(), ())
            if self._same_entry(path, other)
        )
        if former:
            self._respelled_file(output, current, former)
            return
        owned = self._manifest.files.get(path)
        wanted = Digest.of(output.content)
        if current is None:
            note = "restores a deleted managed file" if owned is not None else ""
            self._add(Action.CREATE, output, None, note)
            return

        found = Digest.of(current)
        matches = found == wanted and not self._mode_differs(output)
        if owned is None:
            if not self._adopt:
                same = " (identical content)" if found == wanted else ""
                self._errors.append(f"{path}: {UNMANAGED}{same}")
                return
            action = Action.TRACK if matches else Action.ADOPT
            self._add(action, output, found, "")
        elif not matches:
            note = "overwrites local edits" if found not in {owned, wanted} else ""
            if note and self._refuse_edited_update(path, path):
                return
            self._add(Action.UPDATE, output, found, note)
        elif owned != wanted:
            self._add(Action.TRACK, output, found, "")

    def _respelled_file(
        self, output: FileOutput, current: bytes | None, former: tuple[str, ...]
    ) -> None:
        """Plan a file whose path changed only in letter case since it was written.

        ``former`` names it as it is owned now. Handling both spellings in one
        change matters: deleting the old one would delete the new one too.
        """
        path = output.path
        note = f"renames {', '.join(former)}"
        if current is None:
            self._add(Action.CREATE, output, None, note, former)
            return
        found = Digest.of(current)
        wanted = Digest.of(output.content)
        owned = {
            self._manifest.files[name]
            for name in (path, *former)
            if name in self._manifest.files
        }
        if found not in {*owned, wanted}:
            if self._refuse_edited_update(path, path):
                return
            note += " and overwrites local edits"
        matches = found == wanted and not self._mode_differs(output)
        action = (
            Action.TRACK
            if matches and self._disk.path(self._root, path) == path
            else Action.UPDATE
        )
        self._add(action, output, found, note, former)

    def _removed_file(self, path: str) -> None:
        """Plan an owned file that is no longer desired."""
        current = self._read(path)
        if current is None:
            self._changes.append(Change(Action.FORGET, path, None, note="already gone"))
            return
        found = Digest.of(current)
        if found == self._manifest.files[path]:
            self._changes.append(Change(Action.DELETE, path, found))
            return
        self._changes.append(Change(Action.FORGET, path, found, note=EDITED))

    # Blocks

    def _block(self, path: str, sections: Sequence[tuple[str, str]]) -> None:
        """Plan the managed block inside ``path``."""
        raw = self._read(path)
        text = raw.decode("utf-8") if raw is not None else None
        existing = self._blocks.extract(text) if text is not None else None
        owned = self._manifest.blocks.get(path)
        expected = Digest.of(raw) if raw is not None else None

        if not sections:
            self._removed_block(path, text, existing, expected)
            return
        if existing is not None and owned is None and not self._adopt:
            self._errors.append(f"{path}: managed block {UNMANAGED}")
            return

        block = ManagedBlock.build(sections)
        digest = Digest.of(block.encode())
        created = raw is None or (owned is not None and owned.created_file)
        updated = self._blocks.splice(text, block)
        if updated == text:
            if owned != OwnedBlock(digest, created):
                self._block_change(
                    Action.TRACK, path, expected, None, digest, created=created
                )
            return
        action = Action.CREATE if raw is None else Action.UPDATE
        note = ""
        if owned is None:
            action = Action.ADOPT if existing is not None else action
        elif existing is None:
            note = "restores a deleted managed block"
        elif Digest.of(existing.encode()) != owned.digest:
            if self._refuse_edited_update(path, path):
                return
            note = "overwrites local edits to the block"
        self._block_change(
            action, path, expected, updated, digest, created=created, note=note
        )

    def _removed_block(
        self, path: str, text: str | None, existing: str | None, expected: str | None
    ) -> None:
        """Plan removal of an owned block that no longer has sections."""
        owned = self._manifest.blocks[path]
        if text is None or existing is None:
            self._changes.append(
                Change(Action.FORGET, path, expected, block=True, note="already gone")
            )
            return
        if Digest.of(existing.encode()) != owned.digest:
            self._changes.append(
                Change(Action.FORGET, path, expected, block=True, note=EDITED)
            )
            return
        remaining = self._blocks.splice(text, None)
        if not remaining.strip() and owned.created_file:
            self._changes.append(Change(Action.DELETE, path, expected, block=True))
            return
        self._block_change(
            Action.UPDATE, path, expected, remaining, None, created=False
        )

    def _block_change(  # noqa: PLR0913 — every field is part of the change record
        self,
        action: Action,
        path: str,
        expected: str | None,
        content: str | None,
        digest: str | None,
        *,
        created: bool,
        note: str = "",
    ) -> None:
        """Record a block change."""
        self._changes.append(
            Change(
                action,
                path,
                expected,
                content=content.encode() if content is not None else None,
                owned_digest=digest,
                block=True,
                created_file=created,
                note=note,
            )
        )

    # Entries

    def _entries(self, path: str, outputs: Mapping[str, EntryOutput]) -> None:
        """Plan keyed entries inside a shared JSON or TOML file, one change per entry.

        Every entry change to one file expects the file's current bytes and
        carries the bytes after all of them, so the applier writes the file
        once and refuses the whole set if the file drifted. Removals are
        applied after sets, so an emptied file is never deleted and recreated.
        """
        document = EntryFile.open(path, self._read(path))
        expected = Digest.of(document.raw) if document.raw is not None else None
        owned = self._manifest.entries.get(path)
        created = owned.created_file if owned else document.raw is None
        recorded = owned.keys if owned else {}
        planned: list[tuple[Action, str, str | None, str]] = []
        sets: list[Setting] = []
        removals: list[Removal] = []
        for entry in sorted(outputs):
            output = outputs[entry]
            decided = self._desired_entry(document, output, recorded.get(entry))
            if decided is None:
                continue
            action, note = decided
            planned.append((action, entry, JsonDocument.digest(output.value), note))
            if action is not Action.TRACK:
                sets.append((output.container, output.key, output.value))
        for entry in sorted(set(recorded) - set(outputs)):
            action, note = self._removed_entry(document, path, entry)
            planned.append((action, entry, None, note))
            if action is Action.DELETE:
                container, _, key = entry.partition("/")
                removals.append((container, key))
        content = (
            document.edit(sets, removals, prune=created) if sets or removals else None
        )
        for action, entry, digest, note in planned:
            writes = action not in {Action.TRACK, Action.FORGET}
            self._changes.append(
                Change(
                    action,
                    path,
                    expected,
                    content=content if writes else None,
                    owned_digest=digest,
                    entry=entry,
                    created_file=created and action is not Action.FORGET,
                    note=note,
                )
            )

    def _desired_entry(
        self, document: EntryFile, output: EntryOutput, owned: str | None
    ) -> tuple[Action, str] | None:
        """Return the action and note for an entry that should hold ``output.value``."""
        found = document.digest(output.container, output.key)
        wanted = JsonDocument.digest(output.value)
        if found is None:
            return Action.CREATE, (
                "restores a deleted managed entry" if owned is not None else ""
            )
        if owned is None:
            if not self._adopt:
                same = " (identical content)" if found == wanted else ""
                self._errors.append(
                    f"{output.path}: entry {output.entry} {UNMANAGED}{same}"
                )
                return None
            return (Action.TRACK if found == wanted else Action.ADOPT), ""
        if found != wanted:
            edited = found != owned
            blocked = edited and self._refuse_edited_update(
                output.path, f"{output.path}: entry {output.entry}"
            )
            return (
                None
                if blocked
                else (Action.UPDATE, "overwrites local edits" if edited else "")
            )
        if owned != wanted:
            return Action.TRACK, ""
        return None

    def _removed_entry(
        self, document: EntryFile, path: str, entry: str
    ) -> tuple[Action, str]:
        """Return the action and note for an owned entry that is no longer desired."""
        container, _, key = entry.partition("/")
        found = document.digest(container, key)
        if found is None:
            return Action.FORGET, "already gone"
        if found != self._manifest.entries[path].keys[entry]:
            return Action.FORGET, EDITED
        return Action.DELETE, ""

    # Internals

    def _refuse_edited_update(self, path: str, where: str) -> bool:
        """Block an overwrite of owned edits in a file a disabled item wrote to.

        ``protect_edits`` holds the paths disabled items would render to, so
        edits elsewhere get the ordinary overwrite.
        """
        if not self._protected(path):
            return False
        self._errors.append(
            f"{where}: local edits would be overwritten while disabling resources"
            " that share this file; preserve the edits in the source or restore"
            " the managed output first"
        )
        return True

    def _same_entry(self, path: str, other: str) -> bool:
        """Return True if two spellings of a path name one directory entry.

        Two hard links to one file are two entries, though the file is the
        same. Where neither spelling exists there is nothing to tell apart.

        Raises:
            ConflictError: If ``other`` is no longer a plain file.
        """
        self._check_path(other)
        first = self._disk.path(self._root, path)
        second = self._disk.path(self._root, other)
        if first is None or second is None:
            return not any(
                os.path.lexists(destination_file(self._root, name))
                for name in (path, other)
            )
        return first == second

    def _protected(self, path: str) -> bool:
        """Return True if ``protect_edits`` holds ``path`` in any spelling.

        An item may have been renamed since it wrote the file. Another letter
        case counts only where the disk ignores it.
        """
        if path in self._protect_edits or self._protect_edits == ALL_PATHS:
            return True
        others = [
            other
            for other in self._protect_edits
            if other.casefold() == path.casefold()
        ]
        if not others:
            # The usual case, and it needs no permission to list folders
            return False
        spelled = self._disk.path(self._root, path)
        return spelled is not None and any(
            self._disk.path(self._root, other) == spelled for other in others
        )

    def _add(
        self,
        action: Action,
        output: FileOutput,
        expected: str | None,
        note: str,
        respells: tuple[str, ...] = (),
    ) -> None:
        """Record a whole-file change."""
        self._changes.append(
            Change(
                action,
                output.path,
                expected,
                content=output.content,
                owned_digest=Digest.of(output.content),
                executable=output.executable,
                respells=respells,
                note=note,
            )
        )

    def _mode_differs(self, output: FileOutput) -> bool:
        """Return True if the file's executable flag differs from ``output``'s."""
        if sys.platform == "win32":
            return False
        mode = destination_file(self._root, output.path).stat().st_mode
        return bool(mode & EXECUTABLE) != output.executable

    def _guarded(self, path: str, step: Callable[[], None]) -> None:
        """Run ``step`` for ``path``, converting conflicts into blocking errors."""
        try:
            self._check_path(path)
            step()
        except ConflictError as err:
            self._errors.append(f"{path}: {err}")
        except (OSError, UnicodeDecodeError) as err:
            self._errors.append(f"{path}: cannot read ({err})")

    def _check_path(self, path: str) -> None:
        """Refuse paths that escape the root or pass through links or junctions.

        The only exceptions are the profile's own files beside the root, such
        as ``../.claude.json``, which must themselves not be links.
        """
        target = destination_file(self._root, path)
        relative = Path(path)
        beside = path in self._outside and relative.parts[:1] == ("..",)
        if relative.anchor or (".." in relative.parts and not beside):
            msg = "path escapes the destination directory"
            raise ConflictError(msg)
        current = self._root.parent if beside else self._root
        for part in relative.parts[1:] if beside else relative.parts:
            current /= part
            if current.is_symlink() or current.is_junction():
                msg = (
                    f"refusing to write through a link or junction at {current};"
                    " point the destination's path at the link's target, or"
                    " replace the link with a folder"
                )
                raise ConflictError(msg)
        if target.is_dir():
            msg = "a directory exists where a file is expected"
            raise ConflictError(msg)

    def _read(self, path: str) -> bytes | None:
        """Return the current bytes at ``path``, or None if absent."""
        target = destination_file(self._root, path)
        if not target.is_file():
            return None
        return target.read_bytes()
