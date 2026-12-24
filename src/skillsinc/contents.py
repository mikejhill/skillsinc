"""Decide which files inside an item are delivered (decision 0041).

Finding items and copying them are separate questions. A source's ``exclude``
answers the first by name; the defaults here answer the second, so a skill's
own dotfiles arrive while secrets, version control, and caches do not. A
source's ``allow`` lets single paths through again (decision 0042).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Final

from skillsinc.models import Withheld

# Every pattern below is compared with a name's lower-case spelling, because
# Windows and macOS treat ``.ENV`` as ``.env``.
SENSITIVE: Final = (
    ".env",
    ".env.*",
    ".envrc",
    ".netrc",
    ".pypirc",
    ".pgpass",
    ".git-credentials",
    ".aws",
    ".gnupg",
    ".ssh",
)
"""Names that usually hold credentials; reported even without ``--verbose``."""
SETTINGS_TEMPLATES: Final = (
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
)
"""Names a ``SENSITIVE`` pattern matches that document settings instead."""
JUNK: Final = (
    # Version control
    ".git",
    ".hg",
    ".svn",
    ".jj",
    ".bzr",
    # Environments and tool caches
    ".venv",
    ".direnv",
    ".tox",
    ".nox",
    ".eggs",
    ".cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".hypothesis",
    ".ipynb_checkpoints",
    ".coverage",
    ".coverage.*",
    ".gradle",
    ".terraform",
    ".pnpm-store",
    ".parcel-cache",
    ".turbo",
    ".next",
    ".nuxt",
    "__pycache__",
    "*.pyc",
    # Operating system and editor leftovers
    ".ds_store",
    "._*",
    ".appledouble",
    ".spotlight-v100",
    ".trashes",
    ".directory",
    ".*.sw[op]",
    ".tmp",
    ".*.skillsinc-tmp",
)
"""Names that belong to one machine or checkout, never to an item."""
NOTES: Final = ("INTENT.md", "*.intent.md")
"""Authoring notes, dropped only where an author keeps them for the item itself."""

type NoteFolder = Callable[[PurePosixPath], bool]
"""Whether authoring notes directly in a folder, relative to the item, are dropped."""


def item_root(folder: PurePosixPath) -> bool:
    """Return True for the item's own folder."""
    return folder == PurePosixPath()


def plugin_folders(folder: PurePosixPath) -> bool:
    """Return True where a plugin keeps items: itself, its parts, and each skill."""
    parts = folder.parts
    return (
        not parts
        or (len(parts) == 1 and parts[0] in {"skills", "agents", "commands"})
        or (len(parts) == len(("skills", "<name>")) and parts[0] == "skills")
    )


class AllowList:
    """A source's ``allow`` patterns, remembering which ones let something in.

    A pattern is a path in the library, ``<kind>/<name>/<path inside the item>``.
    ``*`` stays within one name and ``**`` spans folders, and neither matches a
    name's leading dot, so a broad pattern cannot let a ``.env`` or ``.git`` in
    by accident.
    """

    def __init__(self, patterns: Iterable[str] = ()) -> None:
        self._patterns = {pattern: tuple(pattern.split("/")) for pattern in patterns}
        self._used: set[str] = set()

    @property
    def unused(self) -> tuple[str, ...]:
        """Return the patterns that let nothing in, in configuration order."""
        return tuple(name for name in self._patterns if name not in self._used)

    def permits(self, path: PurePosixPath) -> bool:
        """Return True, and remember it, if a pattern matches ``path``."""
        found = {
            name
            for name, pattern in self._patterns.items()
            if _matches_path(pattern, path.parts)
        }
        self._used |= found
        return bool(found)

    def reaches(self, folder: PurePosixPath) -> bool:
        """Return True if a pattern names ``folder`` on the way to something inside."""
        return any(
            pattern[length - 1] != "**"
            and _matches_path(pattern[:length], folder.parts)
            for pattern in self._patterns.values()
            for length in range(1, len(pattern))
        )


class Contents:
    """Judge the files and folders inside one item."""

    def __init__(
        self,
        exclude: tuple[str, ...] | None = None,
        *,
        location: str = "",
        allow: AllowList | None = None,
        notes: NoteFolder = item_root,
        shared_root: bool = False,
    ) -> None:
        """Use the user's ``exclude`` at every depth, or the defaults if None.

        ``allow`` overrides either one for paths below ``location``, the
        item's ``<kind>/<name>``.

        With ``shared_root`` the item is a whole package or repository, whose
        top-level dotfiles configure that repository and not the item.
        """
        self._exclude = exclude
        self._location = PurePosixPath(location)
        self._allow = allow or AllowList()
        self._notes = notes
        self._shared_root = shared_root

    def withhold(self, path: str, inside: Withheld | None = None) -> Withheld | None:
        """Return why ``path``, relative to the item, stays out, or None.

        ``inside`` is the withheld folder ``path`` is in, entered only because
        ``reaches`` said that something in it may be allowed.
        """
        found = self._judge(path)
        if found is None and inside is not None:
            found = replace(inside, path=path)
        if found is None or self._allow.permits(self._location / path):
            return None
        return found

    def reaches(self, folder: str) -> bool:
        """Return True if ``allow`` names something inside the withheld ``folder``."""
        return self._allow.reaches(self._location / folder)

    def _judge(self, path: str) -> Withheld | None:
        """Return why ``path`` stays out when nothing allows it, or None."""
        relative = PurePosixPath(path)
        name = relative.name
        if self._exclude is not None:
            return Withheld(path) if _matches(name, self._exclude) else None
        folded = name.lower()
        if _matches(folded, SENSITIVE) and folded not in SETTINGS_TEMPLATES:
            return Withheld(path, sensitive=True)
        top = item_root(relative.parent)
        if (
            _matches(folded, JUNK)
            or (self._notes(relative.parent) and _matches(name, NOTES))
            or (self._shared_root and top and name.startswith("."))
        ):
            return Withheld(path)
        return None


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def _matches_path(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    """Match whole paths; ``**`` spans any number of folders without a leading dot."""
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return _matches_path(rest, path) or (
            bool(path)
            and not path[0].startswith(".")
            and _matches_path(pattern, path[1:])
        )
    return (
        bool(path)
        and (head.startswith(".") or not path[0].startswith("."))
        and fnmatchcase(path[0], head)
        and _matches_path(rest, path[1:])
    )
