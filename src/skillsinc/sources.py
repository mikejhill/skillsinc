"""Read a library directory into customizations, failing loudly on ambiguity."""

from __future__ import annotations

import logging
import os
import re
import stat
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Final

from skillsinc.config import SourceConfig
from skillsinc.entries import JsonDocument
from skillsinc.exceptions import FrontmatterError, SourceError
from skillsinc.frontmatter import FrontmatterCodec
from skillsinc.models import (
    Asset,
    Customization,
    Document,
    Frontmatter,
    JsonValue,
    Kind,
    valid_name,
)
from skillsinc.remote import RemoteCache
from skillsinc.secrets import SecretStore

logger = logging.getLogger(__name__)

SUFFIXES: Final = {
    Kind.INSTRUCTION: ".instructions.md",
    Kind.AGENT: ".agent.md",
    Kind.PROMPT: ".prompt.md",
}
JSON_LABELS: Final = {Kind.MCP: "MCP server definition", Kind.HOOK: "hook file"}
MARKDOWN_KINDS: Final = frozenset({Kind.SKILL, *SUFFIXES})
UNREADABLE: Final = Document(frontmatter={}, body="", raw=b"")
"""The document of an item that could not be read (``Customization.error``)."""

# Claude Code plugin layout (decision 0003)
PLUGIN_MANIFEST: Final = ".claude-plugin"
PLUGIN_SERVERS: Final = ".mcp.json"
PLUGIN_PARTS: Final = {
    Kind.SKILL: "skills",
    Kind.AGENT: "agents",
    Kind.PROMPT: "commands",
}
PLUGIN_EXPANDED: Final = frozenset(
    {PLUGIN_MANIFEST, PLUGIN_SERVERS, *PLUGIN_PARTS.values()}
)
PLUGIN_RELOCATING: Final = ("skills", "agents", "commands", "mcpServers")
PLUGIN_METADATA: Final = frozenset(
    {
        "$schema",
        "name",
        "displayName",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "metadata",
        "icon",
        "documentationUrl",
        "supportUrl",
        "privacyPolicyUrl",
        "termsOfServiceUrl",
        "defaultEnabled",
    }
)
PLUGIN_HIDDEN: Final = frozenset({".lsp.json"})
PLUGIN_VARIABLE: Final = re.compile(
    r"\$(?:\{CLAUDE_PLUGIN_\w+\}|CLAUDE_PLUGIN_\w+|\{user_config\.[^}]*\})"
)


class SourceReader:
    """Read one library directory completely, or raise ``SourceError``."""

    def __init__(
        self,
        codec: FrontmatterCodec | None = None,
        remotes: RemoteCache | None = None,
        secrets: SecretStore | None = None,
    ) -> None:
        self._codec = codec or FrontmatterCodec()
        self._remotes = remotes
        self._secrets = secrets
        self._warnings: dict[str, str] = {}

    @property
    def warnings(self) -> dict[str, str]:
        """Return non-fatal problems by source, such as a remote served from cache."""
        return dict(self._warnings)

    def read(self, source: SourceConfig) -> tuple[Customization, ...]:
        """Return every customization in ``source``, sorted by selector.

        A missing kind directory means "none of that kind". A missing root or
        an unreadable directory fails the whole source, because a partial read
        would look like deletions. An item that is present but invalid is
        returned with ``error`` set instead, so only the destinations it is
        routed to are blocked. ``rename`` is applied before identities are
        checked for uniqueness. A remote source is read from its cached
        checkout, refreshed first when due.

        Raises:
            SourceError: If the library cannot be read completely and unambiguously.
        """
        source = self._locate(source)
        if not source.path.is_dir():
            msg = f"source '{source.name}': directory not found: {source.path}"
            raise SourceError(msg)

        items: list[Customization] = []
        try:
            for kind in Kind:
                directory = source.path / source.layout[kind]
                if not directory.is_dir():
                    continue
                if kind is Kind.SKILL:
                    items.extend(self._skills(source, directory))
                elif kind is Kind.MCP:
                    items.extend(
                        self._json_items(source, kind, directory, self._check_server)
                    )
                elif kind is Kind.HOOK:
                    items.extend(
                        self._json_items(source, kind, directory, self._check_hooks)
                    )
                elif kind is Kind.RESOURCE:
                    items.extend(self._resources(source, directory))
                else:
                    items.extend(self._documents(source, kind, directory))
            plugins = source.path / source.plugins
            if plugins.is_dir():
                items.extend(self._plugins(source, plugins))
        except (OSError, FrontmatterError) as err:
            msg = f"source '{source.name}': {err}"
            raise SourceError(msg) from err
        items = self._check_unique(self._renamed(source, items))
        logger.debug("Read %d items from source %s", len(items), source.name)
        return tuple(sorted(items, key=lambda item: item.selector))

    def _locate(self, source: SourceConfig) -> SourceConfig:
        """Point a remote source at its cached checkout; keep a local one.

        Raises:
            SourceError: If no remote cache is configured or no checkout exists.
        """
        self._warnings.pop(source.name, None)
        if source.remote is None:
            return source
        if self._remotes is None:
            msg = f"source '{source.name}': remote sources are not available here"
            raise SourceError(msg)
        checkout = self._remotes.checkout(source)
        if checkout.warning is not None:
            self._warnings[source.name] = checkout.warning
        return replace(source, path=checkout.path)

    # Kinds

    def _skills(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Read every ``<name>/SKILL.md`` package under ``directory``."""
        items: list[Customization] = []
        for package in sorted(directory.iterdir()):
            if not package.is_dir() or self._excluded(source, package.name):
                continue
            try:
                items.append(self._skill(source, package))
            except (SourceError, FrontmatterError) as err:
                items.append(
                    self._unreadable(source, Kind.SKILL, package.name, "SKILL.md", err)
                )
        return items

    def _skill(self, source: SourceConfig, package: Path) -> Customization:
        """Read one skill package, correcting a ``name`` that differs from its folder.

        The Agent Skills specification requires the frontmatter ``name`` to
        match the directory, and its client guide says to warn and load such
        a skill anyway. The directory stays the identity, and the copy's
        ``name`` is set to it so every harness sees one consistent name.

        Raises:
            SourceError: If the package cannot be used as a skill.
        """
        name = self._name(package.name, package)
        entry = package / "SKILL.md"
        if not entry.is_file():
            msg = f"skill directory has no SKILL.md: {package}"
            raise SourceError(msg)
        document = self._parse(entry)
        self._check_skill(document.frontmatter, entry)
        notes: tuple[str, ...] = ()
        declared = document.frontmatter.get("name")
        if declared is not None and declared != name:
            notes = (
                f"frontmatter name {declared!r} differs from directory name"
                f" '{name}', so the copy is named '{name}'",
            )
            document = self._codec.rename(document, name)
        assets = tuple(self._assets(source, package))
        return Customization(
            Kind.SKILL, name, source.name, document, "SKILL.md", assets, notes=notes
        )

    def _documents(
        self, source: SourceConfig, kind: Kind, directory: Path
    ) -> list[Customization]:
        """Read single-file customizations (``<name><suffix>`` or ``<name>.md``).

        Instructions may be grouped in subfolders, as Claude Code allows for
        rules; the folders only organize files, so names stay flat and two
        files with one name in different folders are an error.
        """
        items: dict[str, Customization] = {}
        if kind is Kind.INSTRUCTION:
            paths = self._nested_files(source, directory)
        else:
            paths = sorted(directory.iterdir())
        for path in paths:
            if not path.is_file() or self._excluded(source, path.name):
                continue
            stem = self._stem(path.name, SUFFIXES[kind])
            if stem is None:
                continue
            # Names differing only in case collide on case-insensitive systems
            key = stem.casefold()
            if key in items:
                error = SourceError(
                    f"two {kind} files define '{stem}' (ignoring letter case)"
                    f" in {directory}: {path}"
                )
                items[key] = self._unreadable(source, kind, stem, path.name, error)
                continue
            try:
                name = self._name(stem, path)
                document = self._parse(path)
                if kind is Kind.INSTRUCTION:
                    self._check_scope(document.frontmatter, path)
            except (SourceError, FrontmatterError) as err:
                items[key] = self._unreadable(source, kind, stem, path.name, err)
                continue
            items[key] = Customization(kind, name, source.name, document, path.name)
        return list(items.values())

    def _nested_files(self, source: SourceConfig, directory: Path) -> list[Path]:
        """Return the files under ``directory``, including its subfolders.

        Excluded folders, links, junctions, and the folders of other kinds
        (when the layout nests them here) are skipped. A directory that is
        the library root is read flat, so a layout of ``"."`` keeps reading
        only the files beside the other kinds.
        """
        if directory.resolve() == source.path.resolve():
            return sorted(directory.iterdir())
        reserved = {
            (source.path / folder).resolve()
            for kind, folder in source.layout.items()
            if kind is not Kind.INSTRUCTION
        }
        reserved.add((source.path / source.plugins).resolve())
        paths: list[Path] = []
        for root, directories, files in os.walk(directory, onerror=self._walk_error):
            directories[:] = sorted(
                name
                for name in directories
                if not self._excluded(source, name)
                and not self._linked(Path(root) / name)
                and (Path(root) / name).resolve() not in reserved
            )
            paths.extend(Path(root) / name for name in sorted(files))
        return paths

    @staticmethod
    def _linked(path: Path) -> bool:
        """Return True if ``path`` is a symbolic link or a Windows junction."""
        return path.is_symlink() or path.is_junction()

    @staticmethod
    def _check_scope(frontmatter: Frontmatter, path: Path) -> None:
        """Refuse an instruction scoped both the Copilot and the Claude way.

        Raises:
            SourceError: If it sets both ``applyTo`` and ``paths``, or a
                ``paths`` entry is not text.
        """
        if "applyTo" in frontmatter and "paths" in frontmatter:
            msg = f"{path}: set applyTo or paths, not both"
            raise SourceError(msg)
        value = frontmatter.get("paths")
        patterns = value if isinstance(value, list) else [value]
        if "paths" in frontmatter and not all(
            isinstance(pattern, str) for pattern in patterns
        ):
            msg = f"{path}: paths must be a glob or a list of globs"
            raise SourceError(msg)

    def _json_items(
        self,
        source: SourceConfig,
        kind: Kind,
        directory: Path,
        check: Callable[[Frontmatter, Path], None],
    ) -> list[Customization]:
        """Read JSON definitions (``<name>.json``, one item per file)."""
        items: list[Customization] = []
        for path in sorted(directory.iterdir()):
            if (
                not path.is_file()
                or self._excluded(source, path.name)
                or path.suffix != ".json"
            ):
                continue
            try:
                items.append(self._json_item(source, kind, path, check))
            except SourceError as err:
                items.append(self._unreadable(source, kind, path.stem, path.name, err))
        return items

    def _json_item(
        self,
        source: SourceConfig,
        kind: Kind,
        path: Path,
        check: Callable[[Frontmatter, Path], None],
    ) -> Customization:
        """Read one JSON definition.

        Raises:
            SourceError: If the file is not a valid definition of ``kind``.
        """
        name = self._name(path.stem, path)
        raw = path.read_bytes()
        try:
            value = JsonDocument.load(raw)
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{path}: invalid {JSON_LABELS[kind]} ({err})"
            raise SourceError(msg) from err
        if kind is Kind.MCP:
            value = self._resolve(source, value, path)
        check(value, path)
        document = Document(frontmatter=value, body="", raw=raw)
        return Customization(kind, name, source.name, document, path.name)

    def _resources(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Read reference files (``<name>.md``), kept byte for byte."""
        items: list[Customization] = []
        for path in sorted(directory.iterdir()):
            if (
                not path.is_file()
                or self._excluded(source, path.name)
                or path.suffix != ".md"
            ):
                continue
            try:
                name = self._name(path.stem, path)
            except SourceError as err:
                items.append(
                    self._unreadable(source, Kind.RESOURCE, path.stem, path.name, err)
                )
                continue
            document = Document(frontmatter={}, body="", raw=path.read_bytes())
            items.append(
                Customization(Kind.RESOURCE, name, source.name, document, path.name)
            )
        return items

    def _plugins(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Expand each ``<plugin>/`` into skills, agents, prompts, and MCP servers."""
        items: list[Customization] = []
        for root in sorted(directory.iterdir()):
            if not root.is_dir() or self._excluded(source, root.name):
                continue
            plugin = self._name(root.name, root)
            unsynced = self._manifest(plugin, root)
            unsynced.extend(self._unsynced(source, root))
            expanded: list[Customization] = []
            for kind, part in PLUGIN_PARTS.items():
                folder = root / part
                if not folder.is_dir():
                    continue
                if kind is Kind.SKILL:
                    expanded.extend(self._skills(source, folder))
                else:
                    expanded.extend(self._documents(source, kind, folder))
                    unsynced.extend(
                        f"{part}/{path.name}/"
                        for path in sorted(folder.iterdir(), key=lambda path: path.name)
                        if path.is_dir() and not self._excluded(source, path.name)
                    )
            servers = root / PLUGIN_SERVERS
            if servers.is_file():
                expanded.extend(self._plugin_servers(source, servers))
            if not expanded:
                logger.warning("plugin '%s' has nothing SkillSinc can sync", plugin)
            losses: tuple[str, ...] = ()
            if unsynced:
                parts = ", ".join(unsynced)
                losses = (f"plugin '{plugin}' also has {parts}, which is not synced",)
            items.extend(
                replace(
                    item,
                    plugin=plugin,
                    losses=losses,
                    refusal=self._plugin_refusal(item),
                )
                for item in expanded
            )
        return items

    def _plugin_servers(self, source: SourceConfig, path: Path) -> list[Customization]:
        """Read a plugin's ``.mcp.json``: an ``mcpServers`` map, or the bare map."""
        try:
            loaded = JsonDocument.load(path.read_bytes())
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{path}: invalid MCP server file ({err})"
            raise SourceError(msg) from err
        servers: JsonValue = loaded.get("mcpServers", loaded)
        if not isinstance(servers, dict):
            msg = f"{path}: 'mcpServers' must be a JSON object"
            raise SourceError(msg)
        items: list[Customization] = []
        for key, written in sorted(servers.items()):
            try:
                name = self._name(key, path)
                if not isinstance(written, dict):
                    msg = f"{path}: MCP server '{name}' must be a JSON object"
                    raise SourceError(msg)  # noqa: TRY301 — recorded per item below
                raw = JsonDocument.dump(written)
                server = self._resolve(source, written, path)
                self._check_server(server, path)
            except SourceError as err:
                items.append(
                    self._unreadable(source, Kind.MCP, key, f"{key}.json", err)
                )
                continue
            document = Document(frontmatter=server, body="", raw=raw)
            items.append(
                Customization(Kind.MCP, name, source.name, document, f"{name}.json")
            )
        return items

    # Internals

    def _resolve(
        self, source: SourceConfig, server: Frontmatter, path: Path
    ) -> Frontmatter:
        """Replace ``${secret:NAME}`` references with this machine's values.

        The item's ``raw`` bytes keep the references, so a verbatim copy (the
        ``generic`` profile) never holds a secret value. ``type`` may not hold
        a reference, because messages about an unusable transport quote it.

        Raises:
            SourceError: If a referenced secret is not available here, or the
                source is not trusted with secrets.
        """
        if self._secrets is None or not SecretStore.references(server):
            return server
        if SecretStore.references(server.get("type")):
            msg = f"{path}: 'type' cannot hold a secret reference"
            raise SourceError(msg)
        if not source.secrets:
            msg = (
                f"{path}: source '{source.name}' may not use secrets; set"
                f" sources.{source.name}.secrets to true if you trust it"
            )
            raise SourceError(msg)
        resolved = self._secrets.resolve(server, path)
        return resolved if isinstance(resolved, dict) else server

    def _parse(self, path: Path) -> Document:
        """Parse a Markdown file."""
        try:
            return self._codec.parse(path.read_bytes())
        except FrontmatterError as err:
            msg = f"{path}: {err}"
            raise FrontmatterError(msg) from err

    def _assets(self, source: SourceConfig, package: Path) -> list[Asset]:
        """Collect a skill's supporting files, skipping excluded names."""
        assets: list[Asset] = []
        for root, directories, files in os.walk(package, onerror=self._walk_error):
            directories[:] = sorted(
                name for name in directories if not self._excluded(source, name)
            )
            for file_name in sorted(files):
                path = Path(root) / file_name
                relative = path.relative_to(package).as_posix()
                if relative == "SKILL.md" or self._excluded(source, file_name):
                    continue
                mode = path.stat().st_mode
                executable = bool(mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
                assets.append(Asset(relative, path.read_bytes(), executable))
        return assets

    @staticmethod
    def _walk_error(error: OSError) -> None:
        """Fail the source instead of silently omitting an unreadable subtree."""
        raise error

    @staticmethod
    def _check_skill(frontmatter: Frontmatter, entry: Path) -> None:
        """Enforce the Agent Skills rules harnesses rely on for discovery."""
        description = frontmatter.get("description")
        if not isinstance(description, str) or not description.strip():
            msg = f"{entry}: skills need a description so harnesses can discover them"
            raise SourceError(msg)

    @staticmethod
    def _check_server(server: Frontmatter, path: Path) -> None:
        """Require exactly one launch method: a ``command`` or a ``url``."""
        methods = [
            key
            for key in ("command", "url")
            if isinstance(server.get(key), str) and str(server[key]).strip()
        ]
        if len(methods) != 1:
            msg = f"{path}: an MCP server needs either a 'command' or a 'url' string"
            raise SourceError(msg)
        problem = None
        if "enabled" in server and not isinstance(server["enabled"], bool):
            problem = "'enabled' must be true or false"
        for key in ("startupTimeoutSec", "toolTimeoutSec"):
            value = server.get(key)
            if key in server and (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or value <= 0
            ):
                problem = f"'{key}' must be a positive number of seconds"
        profiles = server.get("profiles")
        if "profiles" in server and not (
            isinstance(profiles, dict)
            and all(isinstance(value, dict) for value in profiles.values())
        ):
            problem = "'profiles' must map profile names to objects"
        if problem is not None:
            msg = f"{path}: {problem}"
            raise SourceError(msg)

    @staticmethod
    def _check_hooks(hooks: Frontmatter, path: Path) -> None:
        """Require a Copilot CLI hook file: version 1 and event arrays of objects."""
        version = hooks.get("version")
        events = hooks.get("hooks")
        if isinstance(version, bool) or version != 1 or not isinstance(events, dict):
            msg = f'{path}: a hook file needs "version": 1 and a "hooks" object'
            raise SourceError(msg)
        for event, entries in events.items():
            if not isinstance(entries, list) or not all(
                isinstance(entry, dict) for entry in entries
            ):
                msg = f"{path}: hook event '{event}' must be an array of objects"
                raise SourceError(msg)

    @staticmethod
    def _manifest(plugin: str, root: Path) -> list[str]:
        """Check the optional manifest; return the keys SkillSinc does not sync.

        Raises:
            SourceError: If the manifest is invalid, names another plugin, or
                moves components out of their standard folders.
        """
        path = root / PLUGIN_MANIFEST / "plugin.json"
        if not path.is_file():
            return []
        try:
            manifest = JsonDocument.load(path.read_bytes())
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{path}: invalid plugin manifest ({err})"
            raise SourceError(msg) from err
        declared = manifest.get("name")
        if declared is not None and declared != plugin:
            msg = (
                f"{path}: manifest name '{declared}' differs from"
                f" directory name '{plugin}'"
            )
            raise SourceError(msg)
        relocated = [key for key in PLUGIN_RELOCATING if key in manifest]
        if relocated:
            msg = (
                f"{path}: SkillSinc reads only the standard plugin layout;"
                f" move {', '.join(relocated)} into their default folders"
            )
            raise SourceError(msg)
        return [f"manifest key {key}" for key in manifest if key not in PLUGIN_METADATA]

    def _unsynced(self, source: SourceConfig, root: Path) -> list[str]:
        """Name the plugin's top-level parts that no kind carries."""
        found: list[str] = []
        for path in sorted(root.iterdir(), key=lambda path: path.name):
            name = path.name
            if name in PLUGIN_EXPANDED:
                continue
            if self._excluded(source, name) and name not in PLUGIN_HIDDEN:
                continue
            if path.is_dir():
                found.append(f"{name}/")
            elif name == "SKILL.md" or not (
                name.endswith(".md") or name.startswith("LICENSE")
            ):
                found.append(name)
        return found

    @staticmethod
    def _plugin_refusal(item: Customization) -> str | None:
        """Refuse items whose files rely on variables only an installed plugin resolves.

        Skill assets are scanned too: a script copied out of the plugin would
        find nothing at ``${CLAUDE_PLUGIN_ROOT}``.
        """
        contents = [item.document.raw, *(asset.content for asset in item.assets)]
        found = sorted(
            {
                match.group(0)
                for content in contents
                for match in PLUGIN_VARIABLE.finditer(
                    content.decode("utf-8", errors="replace")
                )
            }
        )
        if not found:
            return None
        return f"refers to {', '.join(found)}, which only an installed plugin resolves"

    @staticmethod
    def _check_unique(items: list[Customization]) -> list[Customization]:
        """Mark items that share an identity, from the library or its plugins.

        When several items define one identity, each carries an error naming
        them all, so routing any of them blocks the destination.
        """
        found: dict[str, list[Customization]] = defaultdict(list)
        for item in items:
            found[item.selector].append(item)
        unique: list[Customization] = []
        for selector, group in found.items():
            if len(group) == 1:
                unique.append(group[0])
                continue
            origins = sorted(
                (
                    f"plugin '{item.plugin}'"
                    if item.plugin is not None
                    else "the library"
                )
                + (
                    f" (renamed by {item.renamed_by})"
                    if item.renamed_by is not None
                    else ""
                )
                for item in group
            )
            error = f"{selector} is defined by {' and '.join(origins)}"
            # Every colliding item stays, so a route that selected any of them
            # (by plain or plugin selector) is blocked instead of cleaned up
            unique.extend(replace(item, error=error) for item in group)
        return unique

    def _renamed(
        self, source: SourceConfig, items: list[Customization]
    ) -> list[Customization]:
        """Apply ``sources.<name>.rename``, matching any of an item's selectors.

        A renamed item gets the new name everywhere: its output paths, and
        the ``name`` field of a Markdown item's frontmatter when it has one.
        """
        if not source.rename:
            return items
        renamed: list[Customization] = []
        for item in items:
            keys = sorted(key for key in item.selectors if key in source.rename)
            if not keys:
                renamed.append(item)
                continue
            if len(keys) > 1:
                error = f"renamed by both {' and '.join(keys)}; keep one"
                renamed.append(replace(item, error=error, renamed_by=keys[0]))
                continue
            new = source.rename[keys[0]]
            if new != item.name and new.casefold() == item.name.casefold():
                error = (
                    f"rename to '{new}' changes only letter case, which"
                    " case-insensitive file systems cannot tell apart;"
                    " pick another name"
                )
                renamed.append(replace(item, error=error, renamed_by=keys[0]))
                continue
            renamed.append(self._rename(item, keys[0], new))
        return renamed

    def _rename(self, item: Customization, key: str, name: str) -> Customization:
        """Return ``item`` named ``name``."""
        document = item.document
        if item.kind in MARKDOWN_KINDS:
            document = self._codec.rename(document, name)
        file_name = item.file_name
        if file_name.startswith(item.name) and item.kind is not Kind.SKILL:
            file_name = name + file_name.removeprefix(item.name)
        note = f"renamed from '{item.name}' by sources.{item.source}.rename"
        return replace(
            item,
            name=name,
            document=document,
            file_name=file_name,
            notes=(*item.notes, note),
            renamed_by=key,
        )

    @staticmethod
    def _unreadable(
        source: SourceConfig, kind: Kind, name: str, file_name: str, error: Exception
    ) -> Customization:
        """Return a placeholder for an item that is present but cannot be used."""
        return Customization(
            kind, name, source.name, UNREADABLE, file_name, error=str(error)
        )

    @staticmethod
    def _excluded(source: SourceConfig, name: str) -> bool:
        """Return True if ``name`` matches one of the source's exclude patterns."""
        return any(fnmatchcase(name, pattern) for pattern in source.exclude)

    @staticmethod
    def _stem(file_name: str, suffix: str) -> str | None:
        """Return the item name for a file, or None if it is not Markdown."""
        if file_name.endswith(suffix):
            return file_name.removesuffix(suffix)
        if file_name.endswith(".md"):
            return file_name.removesuffix(".md")
        return None

    @staticmethod
    def _name(name: str, path: Path) -> str:
        """Validate an item name so it is safe to use as a path segment."""
        if not valid_name(name):
            msg = f"invalid customization name '{name}': {path}"
            raise SourceError(msg)
        return name
