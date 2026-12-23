"""Common behaviour for harness profiles."""

from __future__ import annotations

import itertools
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar, Final

from skillsinc.frontmatter import FrontmatterCodec
from skillsinc.models import (
    Customization,
    EntryOutput,
    FileOutput,
    Frontmatter,
    FrontmatterValue,
    JsonValue,
    Kind,
    LossPolicy,
    Rendering,
    Support,
)
from skillsinc.paths import Environment

VSCODE_VARIABLE: Final = re.compile(r"\$\{[A-Za-z]+(?::[^}]*)?\}")
GLOBAL_GLOBS: Final = frozenset({"**", "**/*", "*"})
# Claude Code's name for an instruction's scope; the library's own is applyTo
SCOPE_ALIAS: Final = "paths"
# Claude Code's budget of expanded patterns per rule
EXPANSION_LIMIT: Final = 1000
CLAUDE_ARGUMENTS: Final = re.compile(r"\$(?:ARGUMENTS\b|\d)")
CLAUDE_SHELL: Final = re.compile(r"!`[^`]*`")
PLUGIN_AGENT_POLICY: Final = LossPolicy(carried=frozenset({"name", "description"}))
PLUGIN_COMMAND_POLICY: Final = LossPolicy(
    carried=frozenset({"description", "argument-hint"})
)
SERVER_FIELDS: Final = frozenset({"type", "command", "args", "env", "url", "headers"})
# Harness-neutral server options SkillSinc maps per profile instead of copying
SERVER_OPTIONS: Final = frozenset(
    {"enabled", "startupTimeoutSec", "toolTimeoutSec", "profiles"}
)
SERVER_TIMEOUTS: Final = ("startupTimeoutSec", "toolTimeoutSec")
FILES_HINT: Final = (
    "route files items to a destination with the files profile, which copies"
    " them to its path"
)
PLUGIN_HINT: Final = (
    'expand it with "plugins": "expand", or copy it to a files destination and'
    " point the harness at that folder"
)
LOCAL_TYPES: Final = frozenset({"stdio", "local"})
REMOTE_TYPES: Final = frozenset({"http", "sse"})


def expand_braces(glob: str, limit: int = EXPANSION_LIMIT) -> list[str]:
    """Expand ``{a,b}`` alternatives in ``glob``, as Claude Code does.

    Braces and commas inside a ``[...]`` character class are literal. An
    unmatched brace, or one with no comma, is left as written, and so is a
    glob that would expand into more than ``limit`` patterns.
    """
    expanded = _expand(glob, limit)
    return [glob] if expanded is None else expanded


def _expand(glob: str, limit: int) -> list[str] | None:
    """Expand the first brace group of ``glob`` recursively; None past ``limit``."""
    group = _brace_group(glob)
    if group is None:
        return [glob]
    head, tail = glob[: group[0]], glob[group[-1] + 1 :]
    results: list[str] = []
    for left, right in itertools.pairwise(group):
        part = _expand(head + glob[left + 1 : right] + tail, limit)
        if part is None:
            return None
        results.extend(part)
        if len(results) > limit:
            return None
    return results


def _brace_group(glob: str) -> list[int] | None:
    """Return the first ``{a,b}`` group's brace and comma offsets, or None."""
    depth = 0
    bounds: list[int] = []
    index = 0
    while index < len(glob):
        char = glob[index]
        close = glob.find("]", index + 2) if char == "[" else -1
        if close != -1:
            index = close + 1
            continue
        if char == "{":
            if depth == 0:
                bounds = [index]
            depth += 1
        elif char == "}" and depth > 0:
            depth -= 1
            if depth == 0 and len(bounds) > 1:
                return [*bounds, index]
        elif char == "," and depth == 1:
            bounds.append(index)
        index += 1
    return None


@dataclass(frozen=True, slots=True)
class ServerParts:
    """A library MCP server split into harness fields and SkillSinc options.

    ``overrides`` is the server's ``profiles.<profile>`` object, written as-is
    after conversion; ``losses`` names options the profile cannot express.
    """

    fields: dict[str, JsonValue]
    overrides: dict[str, JsonValue]
    losses: list[str]


class Profile(ABC):
    """How one harness discovers customizations under a destination directory."""

    name: ClassVar[str]
    summary: ClassVar[str]
    support: ClassVar[Mapping[Kind, Support]]
    outside: ClassVar[frozenset[str]] = frozenset[str]()
    """Files beside the root (``../<name>``) this profile may write entries into."""
    harness: ClassVar[str] = ""
    """The application that reads this destination, or empty for shared folders."""
    also_reads: ClassVar[Mapping[str, frozenset[Kind]]] = dict[str, frozenset[Kind]]()
    """Kinds the harness also loads from other profiles' default directories."""
    covered_by: ClassVar[Mapping[str, frozenset[Kind]]] = dict[str, frozenset[Kind]]()
    """Kinds left out when another profile's default directory receives them."""
    project_folder: ClassVar[str] = ""
    """The folder the harness reads in a project, or empty if it has none."""
    project_also_reads: ClassVar[Mapping[str, frozenset[Kind]] | None] = None
    """``also_reads`` in a project, when it differs from the user level."""
    project_covered_by: ClassVar[Mapping[str, frozenset[Kind]] | None] = None
    """``covered_by`` in a project, when it differs from the user level."""

    def __init__(self, project: Path | None = None) -> None:
        self._codec = FrontmatterCodec()
        self.project = project
        """The project root this profile writes into, or None for the user level."""

    def scoped(self, project: Path | None) -> Profile:
        """Return this profile for ``project``, or for the user level when None."""
        return type(self)(project)

    def default_path(self, environment: Environment) -> Path | None:
        """Return the directory the harness reads at this profile's scope."""
        if self.project is None:
            return self.user_path(environment)
        if not self.project_folder:
            return None
        return self.project / self.project_folder

    @abstractmethod
    def user_path(self, environment: Environment) -> Path | None:
        """Return the harness's user-level directory, or None if it has none."""

    def reads(self) -> Mapping[str, frozenset[Kind]]:
        """Return ``also_reads`` for this profile's scope."""
        if self.project is not None and self.project_also_reads is not None:
            return self.project_also_reads
        return self.also_reads

    def reads_with(self, environment: Environment) -> Mapping[str, frozenset[Kind]]:
        """Return ``reads()`` after the harness's own settings, where it has any."""
        del environment
        return self.reads()

    def covering(self) -> Mapping[str, frozenset[Kind]]:
        """Return ``covered_by`` for this profile's scope."""
        if self.project is not None and self.project_covered_by is not None:
            return self.project_covered_by
        return self.covered_by

    @abstractmethod
    def render(self, item: Customization) -> Rendering:
        """Translate ``item`` into this harness's native files."""

    def locate(self, path: str, root: Path, environment: Environment) -> str:
        """Return where an entry file named ``path`` lives relative to ``root``."""
        del root, environment
        return path

    # Shared conversions

    @staticmethod
    def copy_skill(item: Customization, directory: str = "skills") -> Rendering:
        """Copy a skill package verbatim into ``directory/<name>/``."""
        root = f"{directory}/{item.name}"
        files = [FileOutput(f"{root}/SKILL.md", item.document.raw)]
        files.extend(
            FileOutput(f"{root}/{asset.path}", asset.content, asset.executable)
            for asset in item.assets
        )
        return Rendering(files=tuple(files))

    @staticmethod
    def copy_files(item: Customization, directory: str = "") -> Rendering:
        """Copy a ``files`` item byte for byte to ``<directory>/<name>``."""
        prefix = f"{directory}/" if directory else ""
        return Rendering(
            files=tuple(
                FileOutput(f"{prefix}{asset.path}", asset.content, asset.executable)
                for asset in item.assets
            )
        )

    @classmethod
    def copy_plugin(cls, item: Customization, directory: str = "") -> Rendering:
        """Copy a plugin's folder to ``<directory>/<plugin>``, owned by it alone."""
        folder = f"{directory}/{item.name}" if directory else item.name
        return replace(cls.copy_files(item, directory), folder=folder)

    @staticmethod
    def copy_file(item: Customization, path: str) -> Rendering:
        """Copy a single-file customization verbatim to ``path``."""
        return Rendering(files=(FileOutput(path, item.document.raw),))

    def rewrite(
        self,
        item: Customization,
        path: str,
        frontmatter: dict[str, FrontmatterValue],
        losses: list[str],
    ) -> Rendering:
        """Build a one-file rendering with rewritten frontmatter."""
        content = self._codec.render(frontmatter, item.document.body)
        return Rendering(files=(FileOutput(path, content),), losses=tuple(losses))

    def agent(self, item: Customization, path: str) -> Rendering:
        """Copy a library agent; convert a Claude Code plugin agent to ``path``.

        A plugin agent keeps only its name and description.
        """
        if item.plugin is None:
            return self.copy_file(item, path)
        source = item.document.frontmatter
        frontmatter: dict[str, FrontmatterValue] = {
            key: source[key] for key in ("name", "description") if key in source
        }
        losses = PLUGIN_AGENT_POLICY.losses(source)
        return self.rewrite(item, path, frontmatter, losses)

    def prompt(self, item: Customization, path: str) -> Rendering:
        """Copy a library prompt; convert a Claude Code plugin command to ``path``."""
        if item.plugin is None:
            return self.copy_file(item, path)
        source = item.document.frontmatter
        frontmatter: dict[str, FrontmatterValue] = {
            key: source[key]
            for key in ("description", "argument-hint")
            if key in source
        }
        losses = PLUGIN_COMMAND_POLICY.losses(source)
        found = sorted(set(CLAUDE_ARGUMENTS.findall(item.document.body)))
        if found:
            losses.append(f"uses Claude Code argument placeholders: {', '.join(found)}")
        if CLAUDE_SHELL.search(item.document.body):
            losses.append(
                "runs shell commands with !`...`, which only Claude Code executes"
            )
        return self.rewrite(item, path, frontmatter, losses)

    @staticmethod
    def apply_to(frontmatter: Frontmatter) -> list[str] | None:
        """Return an instruction's globs, or None when it applies everywhere.

        The scope is Copilot's ``applyTo`` (a comma-separated string or a
        list) or Claude Code's ``paths`` (a list; a string is one pattern,
        since Claude patterns may hold commas inside braces).
        """
        if "applyTo" in frontmatter:
            value = frontmatter["applyTo"]
            if value is None:
                return None
            raw = value if isinstance(value, list) else str(value).split(",")
        else:
            value = frontmatter.get("paths")
            if value is None:
                return None
            raw = value if isinstance(value, list) else [value]
        globs = [str(glob).strip() for glob in raw if str(glob).strip()]
        if not globs or set(globs) <= GLOBAL_GLOBS:
            return None
        return globs

    @staticmethod
    def has_scope(frontmatter: Frontmatter) -> bool:
        """Return True if an instruction sets ``applyTo`` or ``paths``."""
        return "applyTo" in frontmatter or SCOPE_ALIAS in frontmatter

    def instruction(
        self, item: Customization, path: str, unscoped: str | None = None
    ) -> Rendering:
        """Copy an instructions file, turning Claude's ``paths`` into ``applyTo``.

        Copilot and VS Code read only ``applyTo``, a comma-separated string, so
        a library file scoped the Claude way is rewritten; other files are
        copied byte for byte. A pattern holding a comma cannot be expressed
        in ``applyTo``, so brace alternatives (``*.{ts,tsx}``) are expanded
        into separate patterns first; any other comma is reported as a loss.
        ``unscoped`` is the loss to report when the result has no ``applyTo``.
        """
        source = item.document.frontmatter
        if SCOPE_ALIAS not in source or "applyTo" in source:
            copied = self.copy_file(item, path)
            if unscoped is None or "applyTo" in source:
                return copied
            return Rendering(files=copied.files, losses=(unscoped,))
        globs = [
            expanded
            for glob in self.apply_to(source) or ["**"]
            for expanded in expand_braces(glob)
        ]
        kept = [glob for glob in globs if "," not in glob]
        losses = [
            f"drops paths pattern {glob!r}: applyTo cannot hold a comma"
            for glob in globs
            if "," in glob
        ]
        frontmatter: dict[str, FrontmatterValue] = {
            ("applyTo" if key == SCOPE_ALIAS else key): (
                ",".join(kept) if key == SCOPE_ALIAS else value
            )
            for key, value in source.items()
        }
        if not kept:
            del frontmatter["applyTo"]
            if unscoped is not None:
                losses.append(unscoped)
        return self.rewrite(item, path, frontmatter, losses)

    @staticmethod
    def variable_losses(body: str) -> list[str]:
        """Report VS Code ``${...}`` variables, which other harnesses do not expand."""
        found = sorted(set(VSCODE_VARIABLE.findall(body)))
        if not found:
            return []
        return [f"uses VS Code variables other harnesses ignore: {', '.join(found)}"]

    def server_parts(
        self, item: Customization, handled: frozenset[str] = frozenset()
    ) -> ServerParts | Rendering:
        """Split a server into fields, this profile's overrides, and option losses.

        ``handled`` names options the caller maps itself. A disabled server is
        refused where the harness has no per-server switch, so it stays off.
        """
        source = item.document.frontmatter
        if source.get("enabled") is False and "enabled" not in handled:
            harness = self.harness or self.name
            return Rendering.refuse(
                f"is disabled (enabled: false) and {harness} has no per-server"
                " switch, so it is left out"
            )
        losses: list[str] = []
        timeouts = [
            key for key in SERVER_TIMEOUTS if key in source and key not in handled
        ]
        if timeouts:
            losses.append(f"drops per-server timeouts: {', '.join(timeouts)}")
        profiles = source.get("profiles")
        own = profiles.get(self.name) if isinstance(profiles, dict) else None
        return ServerParts(
            fields={
                key: value for key, value in source.items() if key not in SERVER_OPTIONS
            },
            overrides=dict(own) if isinstance(own, dict) else {},
            losses=losses,
        )

    def server_entry(self, item: Customization, path: str, container: str) -> Rendering:
        """Convert an MCP server into an entry with an explicit transport ``type``.

        Fields outside the common ``mcpServers`` shape are dropped and reported;
        a ``url`` server without a ``type`` is written as ``http`` and reported,
        because it could equally be ``sse``. This profile's ``profiles`` entry
        is applied last, unchecked.
        """
        parts = self.server_parts(item)
        if isinstance(parts, Rendering):
            return parts
        source = parts.fields
        transport = source.get("type")
        if transport is not None and not isinstance(transport, str):
            return Rendering.refuse("type must be a string")
        losses = parts.losses
        if "command" in source:
            if transport is not None and transport not in LOCAL_TYPES:
                return Rendering.refuse(
                    f"type '{transport}' does not fit a server with a command"
                )
            transport = "stdio"
        elif transport is None:
            transport = "http"
            losses.append("has no type, so it is written as an http server")
        elif transport not in REMOTE_TYPES:
            return Rendering.refuse(
                f"type '{transport}' is not a remote transport (http or sse)"
            )
        server: dict[str, JsonValue] = {"type": transport}
        server.update(
            (key, value)
            for key, value in source.items()
            if key in SERVER_FIELDS and key != "type"
        )
        dropped = [key for key in source if key not in SERVER_FIELDS]
        if dropped:
            losses.append(f"drops server fields: {', '.join(dropped)}")
        server.update(parts.overrides)
        entry = EntryOutput(path, container, item.name, server)
        return Rendering(entries=(entry,), losses=tuple(losses))

    def library_server(self, entry: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """Return the library definition of a server found in this harness as ``entry``.

        Fields of the common ``mcpServers`` shape are kept; any other field goes
        into ``profiles.<this profile>``, so syncing the definition back gives
        this harness the same entry.
        """
        server = {key: value for key, value in entry.items() if key in SERVER_FIELDS}
        extra = {key: value for key, value in entry.items() if key not in SERVER_FIELDS}
        if extra:
            server["profiles"] = {self.name: extra}
        return server

    @classmethod
    def refuse_kind(cls, item: Customization, hint: str = "") -> Rendering:
        """Return the standard refusal for a kind this profile cannot hold.

        A ``files`` item always gets the hint to use a files destination, and a
        copied plugin the ways to deliver it instead.
        """
        if item.kind is Kind.FILES and not hint:
            hint = FILES_HINT
        if item.kind is Kind.PLUGIN and not hint:
            hint = PLUGIN_HINT
        reason = f"the {cls.name} profile has no location for {item.kind}"
        return Rendering.refuse(f"{reason}; {hint}" if hint else reason)
