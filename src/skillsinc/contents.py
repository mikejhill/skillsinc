"""Decide which files inside an item are delivered (decision 0041).

Finding items and copying them are separate questions. A source's ``exclude``
answers the first by name; the defaults here answer the second, so a skill's
own dotfiles arrive while secrets, version control, and caches do not.
"""

from __future__ import annotations

from collections.abc import Callable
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


class Contents:
    """Judge the files and folders inside one item."""

    def __init__(
        self,
        exclude: tuple[str, ...] | None = None,
        *,
        notes: NoteFolder = item_root,
        shared_root: bool = False,
    ) -> None:
        """Use the user's ``exclude`` at every depth, or the defaults if None.

        With ``shared_root`` the item is a whole package or repository, whose
        top-level dotfiles configure that repository and not the item.
        """
        self._exclude = exclude
        self._notes = notes
        self._shared_root = shared_root

    def withhold(self, path: str) -> Withheld | None:
        """Return why ``path``, relative to the item, stays out, or None."""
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
