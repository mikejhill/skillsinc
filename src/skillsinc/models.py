"""Value objects shared by sources, profiles, planning, and reporting."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

NAME_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")


def valid_name(name: str) -> bool:
    """Return True if ``name`` is an item name: safe as a path segment anywhere."""
    return NAME_PATTERN.match(name) is not None


type FrontmatterValue = (
    str
    | int
    | float
    | bool
    | list[FrontmatterValue]
    | dict[str, FrontmatterValue]
    | None
)
type Frontmatter = Mapping[str, FrontmatterValue]
type JsonValue = FrontmatterValue


class Kind(StrEnum):
    """Customization kinds, named after their library directories."""

    SKILL = "skills"
    INSTRUCTION = "instructions"
    AGENT = "agents"
    PROMPT = "prompts"
    MCP = "mcp"
    RESOURCE = "resources"
    HOOK = "hooks"
    FILES = "files"
    PLUGIN = "plugins"


class Support(StrEnum):
    """How faithfully a profile can represent a kind."""

    EXACT = "exact"
    CONVERTED = "converted"
    UNSUPPORTED = "unsupported"


class Digest:
    """Content hashing used for ownership and drift detection."""

    @staticmethod
    def of(content: bytes) -> str:
        """Return the SHA-256 hex digest of ``content``."""
        return hashlib.sha256(content).hexdigest()


@dataclass(frozen=True, slots=True)
class Asset:
    """A supporting file inside a skill directory."""

    path: str
    content: bytes
    executable: bool = False


@dataclass(frozen=True, slots=True)
class Withheld:
    """A file or folder inside an item that is not delivered.

    ``path`` is relative to the item; a folder's ends with ``/``. ``sensitive``
    marks a name that usually holds credentials.
    """

    path: str
    sensitive: bool = False


@dataclass(frozen=True, slots=True)
class Document:
    """A Markdown file split into YAML frontmatter and body.

    MCP server and hook definitions are JSON files: ``frontmatter`` holds the
    parsed object and ``body`` is empty. A resource is copied as written, so
    only ``raw`` is set. A ``files`` item or a copied plugin keeps its bytes in
    its assets, so its document is empty.
    """

    frontmatter: Frontmatter
    body: str
    raw: bytes


@dataclass(frozen=True, slots=True)
class Customization:
    """One authored customization read from a source library.

    Items expanded from a plugin name it in ``plugin``; ``losses`` lists plugin
    parts no kind carries, and ``refusal`` explains why no profile can use it.
    ``error`` marks an item that could not be read: every destination it is
    routed to is blocked, and other destinations sync normally. ``notes`` are
    accepted adjustments, such as a corrected skill name, reported with the
    plan. ``renamed_by`` is the ``sources.<name>.rename`` key that renamed it.
    ``unexpanded``, on a copied plugin, is why its parts could not be read as
    items: only routes that copy the plugin can deliver it. ``withheld`` lists
    what the item's folder holds that is not delivered.
    """

    kind: Kind
    name: str
    source: str
    document: Document
    file_name: str
    assets: tuple[Asset, ...] = ()
    plugin: str | None = None
    losses: tuple[str, ...] = ()
    refusal: str | None = None
    error: str | None = None
    notes: tuple[str, ...] = ()
    renamed_by: str | None = None
    unexpanded: str | None = None
    withheld: tuple[Withheld, ...] = ()

    @property
    def selector(self) -> str:
        """Return the ``kind/name`` identity used by route filters."""
        return f"{self.kind}/{self.name}"

    @property
    def selectors(self) -> tuple[str, ...]:
        """Return every identity route filters match, including the plugin path."""
        if self.plugin is None:
            return (self.selector,)
        return (self.selector, f"plugins/{self.plugin}/{self.selector}")


@dataclass(frozen=True, slots=True)
class FileOutput:
    """A complete file a profile wants at a destination-relative path."""

    path: str
    content: bytes
    executable: bool = False


@dataclass(frozen=True, slots=True)
class BlockOutput:
    """A section a profile wants inside a shared Markdown file's managed block."""

    path: str
    text: str


@dataclass(frozen=True, slots=True)
class EntryOutput:
    """A keyed value a profile wants inside a container of a shared config file.

    With ``merge``, the value is a list that other items may extend: the planner
    concatenates every item's list for the key instead of reporting a clash.
    """

    path: str
    container: str
    key: str
    value: JsonValue
    merge: bool = False

    @property
    def entry(self) -> str:
        """Return the ``container/key`` identity recorded in the manifest."""
        return f"{self.container}/{self.key}"


@dataclass(frozen=True, slots=True)
class Rendering:
    """A profile's translation of one customization."""

    files: tuple[FileOutput, ...] = ()
    blocks: tuple[BlockOutput, ...] = ()
    entries: tuple[EntryOutput, ...] = ()
    losses: tuple[str, ...] = ()
    unsupported: str | None = None
    identity: str | None = None
    """A name the harness must see only once per destination, such as a subagent's."""
    folder: str | None = None
    """A folder no other item may write into, such as a copied plugin's."""

    @classmethod
    def refuse(cls, reason: str) -> Rendering:
        """Return a rendering stating the profile cannot represent the item."""
        return cls(unsupported=reason)


@dataclass(frozen=True, slots=True)
class LossPolicy:
    """Frontmatter fields a converter carries, ignores, or reports as lost."""

    carried: frozenset[str]
    ignored: frozenset[str] = field(default_factory=frozenset)

    def losses(self, frontmatter: Frontmatter) -> list[str]:
        """Return a loss message naming fields that are neither carried nor ignored."""
        known = self.carried | self.ignored
        dropped = [key for key in frontmatter if key not in known]
        if not dropped:
            return []
        return [f"drops frontmatter: {', '.join(dropped)}"]
