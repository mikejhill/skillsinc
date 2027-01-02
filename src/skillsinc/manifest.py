"""Ownership manifests: what SkillSinc wrote to each destination, and its digest."""

from __future__ import annotations

import json
import os
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from typing import TextIO

from skillsinc.exceptions import ConfigurationError
from skillsinc.paths import absolute

MANIFEST_VERSION: Final = 2
READABLE_VERSIONS: Final = frozenset({1, MANIFEST_VERSION})


@dataclass(frozen=True, slots=True)
class OwnedBlock:
    """A managed block SkillSinc owns inside a shared file."""

    digest: str
    created_file: bool


@dataclass(slots=True)
class OwnedEntries:
    """Keyed entries SkillSinc owns in a shared config file (mutated while applying)."""

    created_file: bool
    keys: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class Manifest:
    """Files and blocks SkillSinc owns in one destination (mutated while applying)."""

    destination: str
    root: str
    files: dict[str, str] = field(default_factory=dict)
    blocks: dict[str, OwnedBlock] = field(default_factory=dict)
    entries: dict[str, OwnedEntries] = field(default_factory=dict)
    folders: list[str] = field(default_factory=list)
    """Folders among ``files`` that hold a copied plugin, sorted."""
    config: str = ""
    """The configuration file that last synced this destination, if recorded."""

    @property
    def empty(self) -> bool:
        """Return True if SkillSinc owns nothing in this destination."""
        return not (self.files or self.blocks or self.entries)

    def inside(self, folder: str) -> list[str]:
        """Return the owned files in ``folder``."""
        return [path for path in self.files if path.startswith(f"{folder}/")]

    def to_json(self) -> str:
        """Serialize to stable, human-readable JSON."""
        data: dict[str, object] = {
            "version": MANIFEST_VERSION,
            "destination": self.destination,
            "root": self.root,
        }
        if self.config:
            data["config"] = self.config
        if self.folders:
            data["folders"] = self.folders
        data |= {
            "files": dict(sorted(self.files.items())),
            "blocks": {
                path: {"digest": block.digest, "created_file": block.created_file}
                for path, block in sorted(self.blocks.items())
            },
            "entries": {
                path: {
                    "created_file": owned.created_file,
                    "keys": dict(sorted(owned.keys.items())),
                }
                for path, owned in sorted(self.entries.items())
            },
        }
        return json.dumps(data, indent=2) + "\n"


@dataclass(frozen=True, slots=True)
class Ownership:
    """One applied change to what SkillSinc owns; a None digest releases it."""

    path: str
    digest: str | None
    block: bool = False
    entry: str = ""
    created_file: bool = False

    def apply(self, manifest: Manifest) -> None:
        """Record this change in ``manifest``."""
        if self.entry:
            owned = manifest.entries.setdefault(
                self.path, OwnedEntries(self.created_file)
            )
            if self.digest is None:
                owned.keys.pop(self.entry, None)
            else:
                owned.keys[self.entry] = self.digest
            if not owned.keys:
                manifest.entries.pop(self.path)
            return
        if self.block:
            if self.digest is None:
                manifest.blocks.pop(self.path, None)
            else:
                manifest.blocks[self.path] = OwnedBlock(self.digest, self.created_file)
            return
        if self.digest is None:
            manifest.files.pop(self.path, None)
        else:
            manifest.files[self.path] = self.digest

    @staticmethod
    def parse(data: object) -> Ownership:
        """Return the change a journal line recorded.

        Raises:
            ValueError: If ``data`` is not a recorded change.
        """
        if not isinstance(data, dict):
            msg = "expected an object"
            raise ValueError(msg)  # noqa: TRY004 — callers handle ValueError only
        digest = data["digest"]
        return Ownership(
            str(data["path"]),
            None if digest is None else str(digest),
            bool(data["block"]),
            str(data["entry"]),
            bool(data["created_file"]),
        )


class Journal:
    """Changes applied since the manifest was last saved, one JSON line each.

    Each line is one applied step. Appending a line costs the same however
    large the manifest is, so a run
    that writes thousands of files stays linear while an interrupted run still
    loses track of nothing it wrote. Saving the manifest folds the journal in.
    """

    def __init__(self, manifest: Manifest, stream: TextIO) -> None:
        self._manifest = manifest
        self._stream = stream

    def record(self, step: Sequence[Ownership]) -> None:
        """Apply one step's changes to the manifest and append them as one line.

        A step is everything one write did, such as every entry of a shared
        file, so an interruption keeps all of it or none of it.
        """
        line = json.dumps([asdict(ownership) for ownership in step]) + "\n"
        for ownership in step:
            ownership.apply(self._manifest)
        self._stream.write(line)
        self._stream.flush()


class ManifestStore:
    """Load and atomically save manifests under the state directory.

    With a ``base`` (a project root), paths inside it are recorded relative to
    it, so the project's state stays valid when the project is moved or
    renamed; they are absolute again once loaded.
    """

    def __init__(self, directory: Path, base: Path | None = None) -> None:
        self._directory = directory
        self._base = base

    def path(self, destination: str) -> Path:
        """Return the manifest file for ``destination``."""
        return self._directory / "manifests" / f"{destination}.json"

    def journal_path(self, destination: str) -> Path:
        """Return the journal of changes not yet saved into the manifest."""
        return self._directory / "manifests" / f"{destination}.journal"

    def names(self) -> list[str]:
        """Return every destination with a saved manifest or journal, sorted."""
        directory = self._directory / "manifests"
        if not directory.is_dir():
            return []
        return sorted(
            {
                path.stem
                for path in directory.iterdir()
                if path.suffix in {".json", ".journal"} and path.is_file()
            }
        )

    def recorded(self, destination: str) -> Manifest:
        """Return the manifest for ``destination`` at the root it records.

        Raises:
            ConfigurationError: If the manifest or journal is corrupt.
        """
        return self._load(destination, None)

    def load(self, destination: str, root: Path) -> Manifest:
        """Return the manifest for ``destination``, empty if none exists.

        Changes a run journaled but never saved, because it was interrupted,
        are replayed on top.

        Raises:
            ConfigurationError: If the manifest or journal is corrupt, or the
                manifest belongs to another path.
        """
        manifest = self._load(destination, str(root))
        # Roots recorded relative to a project come back without ``..``
        if absolute(Path(manifest.root)) != absolute(root):
            path = self.path(destination)
            moved = path if path.is_file() else self.journal_path(destination)
            msg = (
                f"destination '{destination}' moved from {manifest.root} to {root}."
                f" SkillSinc still tracks files in the old location; delete {moved}"
                " to release them, then sync again"
            )
            raise ConfigurationError(msg)
        return manifest

    def remove(self, destination: str) -> None:
        """Delete a destination's manifest and journal, releasing nothing else."""
        self.path(destination).unlink(missing_ok=True)
        self.journal_path(destination).unlink(missing_ok=True)

    def save(self, manifest: Manifest) -> None:
        """Atomically replace the manifest file, then drop the folded-in journal."""
        path = self.path(manifest.destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_suffix(".json.tmp")
        stored = replace(
            manifest,
            root=self._relative(manifest.root),
            config=self._relative(manifest.config, resolved=True),
        )
        staging.write_text(stored.to_json(), encoding="utf-8")
        staging.replace(path)
        self.journal_path(manifest.destination).unlink(missing_ok=True)

    @contextmanager
    def journal(self, manifest: Manifest) -> Generator[Journal]:
        """Open the journal for appending changes to ``manifest`` as they apply.

        A line cut short by an interruption is dropped first, so new lines
        never run into it.
        """
        path = self.journal_path(manifest.destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and not path.read_bytes().endswith(b"\n"):
            os.truncate(path, path.read_bytes().rfind(b"\n") + 1)
        if not path.is_file() or not path.stat().st_size:
            header = {"root": self._relative(manifest.root)}
            if manifest.config:
                header["config"] = self._relative(manifest.config, resolved=True)
            path.write_text(json.dumps(header) + "\n", encoding="utf-8")
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            yield Journal(manifest, stream)

    # Internals

    def _relative(self, path: str, *, resolved: bool = False) -> str:
        """Return ``path`` relative to the base when inside it, using ``/``.

        A ``resolved`` path (the configuration's) is compared with the
        resolved base, as it was resolved itself.
        """
        if self._base is None or not path:
            return path
        base = self._base.resolve() if resolved else self._base
        candidate = Path(path)
        if not candidate.is_absolute() or not candidate.is_relative_to(base):
            return path
        return candidate.relative_to(base).as_posix() or "."

    def _absolute(self, path: str, *, resolved: bool = False) -> str:
        """Return a recorded ``path`` made absolute against the base."""
        if self._base is None or not path or Path(path).is_absolute():
            return path
        base = self._base.resolve() if resolved else self._base
        return os.path.normpath(base / path)

    def _load(self, destination: str, root: str | None) -> Manifest:
        """Read the saved manifest and replay its journal; empty at ``root``."""
        path = self.path(destination)
        manifest = Manifest(destination, root or "")
        saved = path.is_file()
        if saved:
            try:
                data: object = json.loads(path.read_text(encoding="utf-8"))
                manifest = self._parse(destination, data)
                manifest.root = self._absolute(manifest.root)
                manifest.config = self._absolute(manifest.config, resolved=True)
            except (OSError, ValueError, KeyError, TypeError) as err:
                msg = f"ownership manifest is unreadable: {path} ({err})"
                raise ConfigurationError(msg) from err
        self._replay(manifest, saved=saved)
        return manifest

    def _replay(self, manifest: Manifest, *, saved: bool) -> None:
        """Apply journaled changes to ``manifest``; a cut-short last line is ignored.

        The first line names the destination root, which must match a saved
        manifest's.

        Raises:
            ConfigurationError: If a complete line is not what was recorded.
        """
        path = self.journal_path(manifest.destination)
        if not path.is_file():
            return
        try:
            lines = path.read_text(encoding="utf-8").split("\n")[:-1]
            if not lines:
                return
            header: object = json.loads(lines[0])
            if not isinstance(header, dict) or not isinstance(header.get("root"), str):
                msg = "the first line does not name the destination root"
                raise ValueError(msg)  # noqa: TRY004, TRY301 — reported below
            root = self._absolute(header["root"])
            if saved and root != manifest.root:
                msg = f"it is for {root}, the manifest for {manifest.root}"
                raise ValueError(msg)  # noqa: TRY301 — reported below
            manifest.root = root
            if isinstance(header.get("config"), str):
                manifest.config = self._absolute(header["config"], resolved=True)
            for line in lines[1:]:
                step: object = json.loads(line)
                if not isinstance(step, list):
                    msg = "expected a list of changes"
                    raise ValueError(msg)  # noqa: TRY004, TRY301 — reported below
                for data in step:
                    Ownership.parse(data).apply(manifest)
        except (OSError, ValueError, KeyError) as err:
            msg = f"ownership journal is unreadable: {path} ({err})"
            raise ConfigurationError(msg) from err

    @staticmethod
    def _parse(destination: str, data: object) -> Manifest:
        """Convert decoded JSON into a ``Manifest``."""
        if not isinstance(data, dict) or data.get("version") not in READABLE_VERSIONS:
            msg = "unsupported manifest version"
            raise ValueError(msg)
        files = data["files"]
        blocks = data["blocks"]
        entries = data.get("entries", {})
        if not all(isinstance(value, dict) for value in (files, blocks, entries)):
            msg = "files, blocks, and entries must be objects"
            raise TypeError(msg)
        folders = data.get("folders", [])
        if not isinstance(folders, list):
            msg = "folders must be a list"
            raise TypeError(msg)
        config = data.get("config", "")
        if not isinstance(config, str):
            msg = "config must be a string"
            raise TypeError(msg)
        return Manifest(
            destination=destination,
            root=str(data["root"]),
            config=config,
            folders=[str(folder) for folder in folders],
            files={str(path): str(digest) for path, digest in files.items()},
            blocks={
                str(path): OwnedBlock(str(entry["digest"]), bool(entry["created_file"]))
                for path, entry in blocks.items()
            },
            entries={
                str(path): OwnedEntries(
                    bool(entry["created_file"]),
                    {str(key): str(digest) for key, digest in entry["keys"].items()},
                )
                for path, entry in entries.items()
            },
        )
