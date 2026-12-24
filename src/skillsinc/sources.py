"""Read a library directory into customizations, failing loudly on ambiguity."""

from __future__ import annotations

import errno
import json
import logging
import os
import posixpath
import re
import stat
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Final

from skillsinc.apm import (
    LOCKFILE,
    MANIFEST,
    ApmHooks,
    ApmManifest,
    ApmServer,
    package_files,
)
from skillsinc.config import SourceConfig, creatable
from skillsinc.contents import AllowList, Contents, Exceptions, plugin_folders
from skillsinc.entries import JsonDocument
from skillsinc.exceptions import (
    FrontmatterError,
    RelocatedPluginError,
    SourceError,
)
from skillsinc.frontmatter import FrontmatterCodec
from skillsinc.models import (
    Asset,
    Customization,
    Document,
    Frontmatter,
    JsonValue,
    Kind,
    Withheld,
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

# APM packages (decision 0030)
APM_ROOT: Final = ".apm"
APM_KINDS: Final = (Kind.SKILL, Kind.INSTRUCTION, Kind.AGENT, Kind.PROMPT)
APM_LAYOUT: Final = {kind: f"{APM_ROOT}/{kind.value}" for kind in Kind}
APM_FILES: Final = frozenset({MANIFEST, LOCKFILE})
APM_PLUGIN: Final = "plugin.json"

# Agent Plugins, the open format (https://agent-plugins.org, decision 0039)
PORTABLE_MANIFEST: Final = "plugin.json"
PORTABLE_SCHEMA: Final = "https://agent-plugins.org/schemas/1."
PORTABLE_SERVERS: Final = "mcp.json"
PORTABLE_TRANSPORT: Final = "streamable-http"
PORTABLE_VARIABLE: Final = re.compile(
    r"\$(?:\{PLUGIN_(?:ROOT|DATA)\}|PLUGIN_(?:ROOT|DATA)\b)"
)

# Copied plugins (decision 0039): any of these marks a folder as a plugin
PLUGIN_MANIFESTS: Final = (
    PORTABLE_MANIFEST,
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".cursor-plugin/plugin.json",
    ".plugin/plugin.json",
    ".github/plugin/plugin.json",
)
PLUGIN_SERVER_FILES: Final = (PLUGIN_SERVERS, PORTABLE_SERVERS)
ABSENT_ERRORS: Final = frozenset({errno.ENOENT, errno.ENOTDIR})
"""What a missing path reports; a link that loops is an error, not an absence."""
JSON_ESCAPE: Final = re.compile(r"\\u([0-9a-fA-F]{4})")
# How a manifest may start a path inside its own plugin
PLUGIN_ROOT_PREFIX: Final = re.compile(r"^\$\{\w*PLUGIN_ROOT\}/+")
# Copied even if the source's ``exclude`` drops them
PLUGIN_ESSENTIAL: Final = (*PLUGIN_MANIFESTS, PLUGIN_SERVERS, *sorted(PLUGIN_HIDDEN))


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
        self._notices: dict[str, tuple[str, ...]] = {}
        self._allowed: dict[str, AllowList] = {}

    @property
    def warnings(self) -> dict[str, str]:
        """Return non-fatal problems by source, such as a remote served from cache."""
        return dict(self._warnings)

    @property
    def notices(self) -> dict[str, tuple[str, ...]]:
        """Return advisory messages by source that never fail a run.

        A source's ``allow`` pattern that lets nothing in produces one.
        An APM package's manifest produces them: unresolved dependencies,
        unknown keys, or a version that is not semantic.
        """
        return dict(self._notices)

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

        try:
            if source.format == "apm":
                items = self._apm(source)
            else:
                items = self._library(source)
        except (OSError, FrontmatterError) as err:
            msg = f"source '{source.name}': {err}"
            raise SourceError(msg) from err
        unused = tuple(
            f"allow pattern '{pattern}' lets nothing in: no file that would be"
            " left out matches it"
            for pattern in self._allow(source).unused
        )
        if unused:
            self._notices[source.name] = (
                *self._notices.get(source.name, ()),
                *unused,
            )
        items = self._renamed(source, items)
        if source.format == "apm":
            items = self._without_duplicate_skips(items)
        items = self._check_unique(items)
        logger.debug("Read %d items from source %s", len(items), source.name)
        return tuple(sorted(items, key=lambda item: item.selector))

    def _locate(self, source: SourceConfig) -> SourceConfig:
        """Point a remote source at its cached checkout; keep a local one.

        Raises:
            SourceError: If no remote cache is configured or no checkout exists.
        """
        self._warnings.pop(source.name, None)
        self._notices.pop(source.name, None)
        self._allowed.pop(source.name, None)
        if source.remote is None:
            return source
        if self._remotes is None:
            msg = f"source '{source.name}': remote sources are not available here"
            raise SourceError(msg)
        checkout = self._remotes.checkout(source)
        if checkout.warning is not None:
            self._warnings[source.name] = checkout.warning
        return replace(source, path=checkout.path)

    def _allow(self, source: SourceConfig) -> AllowList:
        """Return the ``allow`` patterns this read of ``source`` keeps track of."""
        return self._allowed.setdefault(source.name, AllowList(source.allow))

    def _library(self, source: SourceConfig) -> list[Customization]:
        """Read a SkillSinc library: one directory per kind, plus plugins."""
        items: list[Customization] = []
        for kind in Kind:
            if kind is Kind.PLUGIN:
                continue
            directory = source.path / source.layout[kind]
            if _probe(directory, folder=True):
                items.extend(self._kind(source, kind, directory))
        plugins = source.path / source.plugins
        if _probe(plugins, folder=True):
            items.extend(self._plugins(source, plugins))
        return items

    def _kind(
        self, source: SourceConfig, kind: Kind, directory: Path
    ) -> list[Customization]:
        """Read every item of ``kind`` in ``directory``."""
        if kind is Kind.SKILL:
            return self._skills(source, directory)
        if kind is Kind.MCP:
            return self._json_items(source, kind, directory, self.check_server)
        if kind is Kind.HOOK:
            return self._json_items(source, kind, directory, self._check_hooks)
        if kind is Kind.RESOURCE:
            return self._resources(source, directory)
        if kind is Kind.FILES:
            return self._files(source, directory)
        return self._documents(source, kind, directory)

    # APM packages (decision 0030)

    def _apm(self, source: SourceConfig) -> list[Customization]:
        """Read one APM package: its primitives and its manifest's MCP servers.

        Raises:
            SourceError: If the manifest is invalid or the directory holds no
                package shape APM recognizes.
        """
        path = source.path / MANIFEST
        try:
            manifest = ApmManifest.load(path) if _probe(path, folder=False) else None
            items = self._apm_primitives(source, manifest)
        except SourceError as err:
            msg = f"source '{source.name}': {err}"
            raise SourceError(msg) from err
        if manifest is not None:
            if manifest.notices:
                self._notices[source.name] = manifest.notices
            items.extend(self._apm_servers(source, manifest, path))
        if not source.mcp:
            reason = self._mcp_off(source)
            items = [
                replace(item, refusal=reason, error=None)
                if item.kind is Kind.MCP and item.refusal is None
                else item
                for item in items
            ]
        return items

    @staticmethod
    def _without_duplicate_skips(items: list[Customization]) -> list[Customization]:
        """Drop skipped MCP placeholders whose name another item already has.

        A skipped server syncs nothing, so it must not turn a name it shares
        with another entry into a collision that blocks destinations.
        """
        kept: list[Customization] = []
        taken = {item.selector for item in items if item.refusal is None}
        for item in items:
            skipped = item.kind is Kind.MCP and item.refusal is not None
            if skipped and item.selector in taken:
                continue
            if skipped:
                taken.add(item.selector)
            kept.append(item)
        return kept

    def _apm_primitives(
        self, source: SourceConfig, manifest: ApmManifest | None
    ) -> list[Customization]:
        """Read the package shape APM would pick, in APM's order of precedence.

        A manifest with an ``.apm/`` folder or dependencies outranks a plugin
        manifest. Then a root ``SKILL.md``, ``skills/<name>/SKILL.md``,
        ``.apm/<kind>/``, and ``hooks/`` are tried in turn.

        Raises:
            SourceError: If no shape matches and the manifest declares nothing.
        """
        root = source.path
        apm = root / APM_ROOT
        eligible = manifest is not None and (
            _probe(apm, folder=True) or manifest.declares_dependencies
        )
        plugin = next(
            (
                path
                for path in (root / APM_PLUGIN, root / PLUGIN_MANIFEST / APM_PLUGIN)
                if _probe(path, folder=False)
            ),
            None,
        )
        skills = root / "skills"
        if plugin is not None and not eligible:
            return self._plugin(
                source, root, self._apm_plugin_name(source, plugin), plugin
            )
        if _probe(root / "SKILL.md", folder=False):
            return [self._apm_skill(source, manifest)]
        if _probe(skills, folder=True) and any(
            _probe(package / "SKILL.md", folder=False)
            and not source.skips(package.name)
            for package in skills.iterdir()
        ):
            return self._skills(source, skills, bundled=True)
        if _probe(apm, folder=True):
            return self._apm_layout(source, apm)
        if eligible:
            # APM picks the manifest's package over a sibling hooks/ folder
            return []
        if _probe(root / "hooks", folder=True) and any(
            path.suffix == ".json"
            and _probe(path, folder=False)
            and not source.skips(path.name)
            for path in (root / "hooks").iterdir()
        ):
            return self._apm_hooks(source, root / "hooks")
        msg = (
            f"{root} is not an APM package: it has no .apm/, SKILL.md, plugin.json,"
            " skills/, or hooks/, and no apm.yml dependencies"
        )
        raise SourceError(msg)

    def _apm_layout(self, source: SourceConfig, apm: Path) -> list[Customization]:
        """Read the ``.apm/<kind>/`` folders of skills, instructions, and the rest."""
        laid_out = replace(source, layout=APM_LAYOUT)
        items: list[Customization] = []
        for kind in APM_KINDS:
            directory = apm / kind.value
            if _probe(directory, folder=True):
                items.extend(self._kind(laid_out, kind, directory))
        hooks = apm / Kind.HOOK.value
        if _probe(hooks, folder=True):
            items.extend(self._apm_hooks(source, hooks))
        return items

    def _apm_skill(
        self, source: SourceConfig, manifest: ApmManifest | None
    ) -> Customization:
        """Read a package that is one skill: a ``SKILL.md`` at its root.

        The skill is named after the manifest's ``name``, or else the
        package's folder (the repository or ``subdirectory`` for a remote).
        """
        declared = manifest.name if manifest is not None else None
        name = declared if declared is not None and valid_name(declared) else None
        name = name or self._apm_folder(source)
        try:
            return self._skill(
                source,
                source.path,
                name,
                APM_FILES,
                location=f"{Kind.SKILL}/{name}",
            )
        except (SourceError, FrontmatterError) as err:
            return self._unreadable(source, Kind.SKILL, name, "SKILL.md", err)

    @staticmethod
    def _apm_folder(source: SourceConfig) -> str:
        """Return the name of the folder a package was read from."""
        remote = source.remote
        if remote is None:
            return source.path.name
        if remote.subdirectory:
            return remote.subdirectory.rsplit("/", 1)[-1]
        tail = str(re.split(r"[/:\\]", remote.label.rstrip("/\\"))[-1])
        return tail.removesuffix(".git")

    def _apm_plugin_name(self, source: SourceConfig, manifest: Path) -> str:
        """Return a plugin package's name: its manifest's, or else its folder's."""
        try:
            declared = JsonDocument.load(manifest.read_bytes()).get("name")
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{manifest}: invalid plugin manifest ({err})"
            raise SourceError(msg) from err
        if isinstance(declared, str) and valid_name(declared):
            return declared
        return self._name(self._apm_folder(source), manifest)

    def _apm_hooks(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Read APM hook files (``<name>.json``) in Claude or Copilot shape."""
        items: list[Customization] = []
        for path in sorted(directory.iterdir()):
            if (
                source.skips(path.name)
                or not _probe(path, folder=False)
                or path.suffix != ".json"
            ):
                continue
            try:
                items.append(self._apm_hook(source, path))
            except SourceError as err:
                items.append(
                    self._unreadable(source, Kind.HOOK, path.stem, path.name, err)
                )
        return items

    def _apm_hook(self, source: SourceConfig, path: Path) -> Customization:
        """Read one APM hook file as a Copilot CLI hook file.

        Raises:
            SourceError: If the file is not a valid hook file.
        """
        name = self._name(path.stem, path)
        raw = path.read_bytes()
        try:
            value = JsonDocument.load(raw)
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{path}: invalid hook file ({err})"
            raise SourceError(msg) from err
        hooks = ApmHooks.convert(value, path)
        self._check_hooks(hooks.hooks, path)
        if hooks.converted:
            raw = JsonDocument.dump(hooks.hooks)
        refusal = hooks.refusal((path.parent, source.path))
        if refusal is None and hooks.empty:
            refusal = "has no command hooks SkillSinc can carry"
        return Customization(
            Kind.HOOK,
            name,
            source.name,
            Document(frontmatter=hooks.hooks, body="", raw=raw),
            path.name,
            losses=tuple(hooks.losses),
            refusal=refusal,
        )

    def _apm_servers(
        self, source: SourceConfig, manifest: ApmManifest, path: Path
    ) -> list[Customization]:
        """Turn ``dependencies.mcp`` entries into MCP items."""
        items: list[Customization] = []
        for entry in manifest.servers:
            label = ApmServer.label(entry)
            if not source.mcp:
                # Not converted, so a server that is off never touches secrets
                off = self._mcp_off(source)
                items.append(
                    Customization(
                        Kind.MCP,
                        label,
                        source.name,
                        UNREADABLE,
                        f"{label}.json",
                        refusal=off,
                    )
                )
                continue
            try:
                items.append(self._apm_server(source, entry, path))
            except SourceError as err:
                items.append(
                    self._unreadable(source, Kind.MCP, label, f"{label}.json", err)
                )
        return items

    def _apm_server(
        self, source: SourceConfig, entry: object, path: Path
    ) -> Customization:
        """Return one ``dependencies.mcp`` entry as an MCP item.

        Raises:
            SourceError: If the entry is invalid or its secrets are unavailable.
        """
        converted = ApmServer.convert(entry, path, secrets=source.secrets)
        name = self._name(converted.name, path)
        launch = converted.server or {}
        files = package_files(
            [text for key in ("command", "args") for text in _texts(launch.get(key))],
            (source.path,),
        )
        if files:
            converted = replace(
                converted,
                server=None,
                refusal=(
                    f"runs {', '.join(files)} from inside its package; SkillSinc"
                    " does not copy package files"
                ),
            )
        if converted.server is None:
            return Customization(
                Kind.MCP,
                name,
                source.name,
                UNREADABLE,
                f"{name}.json",
                refusal=converted.refusal,
            )
        raw = JsonDocument.dump(converted.server)
        server = self._resolve(source, converted.server, path)
        self.check_server(server, path)
        document = Document(frontmatter=server, body="", raw=raw)
        return Customization(
            Kind.MCP,
            name,
            source.name,
            document,
            f"{name}.json",
            losses=converted.losses,
        )

    @staticmethod
    def _mcp_off(source: SourceConfig) -> str:
        return (
            f"sources.{source.name}.mcp is false; set it to true to sync this"
            " package's MCP servers, which run when a harness starts"
        )

    # Kinds

    def _skills(
        self,
        source: SourceConfig,
        directory: Path,
        *,
        bundled: bool = False,
        location: str = Kind.SKILL.value,
    ) -> list[Customization]:
        """Read every ``<name>/SKILL.md`` package under ``directory``.

        ``location`` is where ``allow`` patterns find these skills.
        """
        items: list[Customization] = []
        for package in sorted(directory.iterdir()):
            if source.skips(package.name) or not _probe(package, folder=True):
                continue
            if bundled and not _probe(package / "SKILL.md", folder=False):
                # An APM skill bundle may keep shared folders beside its skills
                continue
            try:
                items.append(
                    self._skill(source, package, location=f"{location}/{package.name}")
                )
            except (SourceError, FrontmatterError) as err:
                items.append(
                    self._unreadable(source, Kind.SKILL, package.name, "SKILL.md", err)
                )
        return items

    def _skill(
        self,
        source: SourceConfig,
        package: Path,
        name: str | None = None,
        ignored: frozenset[str] = frozenset(),
        *,
        location: str,
    ) -> Customization:
        """Read one skill package, correcting a ``name`` that differs from its folder.

        The Agent Skills specification requires the frontmatter ``name`` to
        match the directory, and its client guide says to warn and load such
        a skill anyway. The directory stays the identity, and the copy's
        ``name`` is set to it so every harness sees one consistent name.

        ``name`` overrides the directory name, and ``ignored`` lists files
        beside ``SKILL.md`` that are not copied (an APM manifest).
        ``location`` is where ``allow`` patterns find the skill.

        Raises:
            SourceError: If the package cannot be used as a skill.
        """
        name = self._name(name or package.name, package)
        entry = package / "SKILL.md"
        if not _probe(entry, folder=False):
            msg = f"skill directory has no SKILL.md: {package}"
            raise SourceError(msg)
        document = self._parse(entry)
        self._check_skill(document.frontmatter, entry)
        notes: tuple[str, ...] = ()
        declared = document.frontmatter.get("name")
        if declared is not None and declared != name:
            notes = (
                f"frontmatter name {declared!r} differs from"
                f" {'directory' if name == package.name else 'package'} name"
                f" '{name}', so the copy is named '{name}'",
            )
            document = self._codec.rename(document, name)
        contents = Contents(
            source.exclude,
            exceptions=Exceptions(self._allow(source), location, ignored),
            shared_root=package == source.path,
        )
        found, withheld = self._assets(package, contents)
        assets = tuple(asset for asset in found if asset.path not in ignored)
        return Customization(
            Kind.SKILL,
            name,
            source.name,
            document,
            "SKILL.md",
            assets,
            notes=notes,
            withheld=withheld,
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
            if source.skips(path.name) or not _probe(path, folder=False):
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
                if not source.skips(name)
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
                source.skips(path.name)
                or not _probe(path, folder=False)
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
                source.skips(path.name)
                or not _probe(path, folder=False)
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

    def _files(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Read ``files/<name>`` items: a folder or a single file, kept byte for byte.

        Each item's assets are paths relative to where it lands, so a file is
        one asset named ``<name>`` and a folder's assets sit under ``<name>/``.
        Excluded names are skipped at every depth. Names that differ only in
        letter case collide, as they would on a case-insensitive destination.
        """
        items: dict[str, Customization] = {}
        for path in sorted(directory.iterdir()):
            if source.skips(path.name):
                continue
            folder = _probe(path, folder=True)
            if not folder and not _probe(path, folder=False):
                continue
            key = path.name.casefold()
            if key in items:
                error = SourceError(
                    f"two files items are named '{path.name}' (ignoring letter"
                    f" case) in {directory}: {path}"
                )
                items[key] = self._unreadable(
                    source, Kind.FILES, path.name, path.name, error
                )
                continue
            withheld: tuple[Withheld, ...] = ()
            try:
                name = self._name(path.name, path)
                if folder:
                    contents = Contents(
                        source.exclude,
                        exceptions=Exceptions(
                            self._allow(source), f"{Kind.FILES}/{name}"
                        ),
                    )
                    found, withheld = self._assets(path, contents, entry=None)
                    assets = tuple(
                        replace(asset, path=f"{name}/{asset.path}") for asset in found
                    )
                else:
                    assets = (self._asset(path, name),)
            except SourceError as err:
                items[key] = self._unreadable(
                    source, Kind.FILES, path.name, path.name, err
                )
                continue
            refusal = None if assets else "is an empty folder: nothing to copy"
            items[key] = Customization(
                Kind.FILES,
                name,
                source.name,
                Document(frontmatter={}, body="", raw=b""),
                name,
                assets,
                refusal=refusal,
                withheld=withheld,
            )
        return list(items.values())

    def _plugins(self, source: SourceConfig, directory: Path) -> list[Customization]:
        """Read each ``<plugin>/`` folder's items."""
        items: list[Customization] = []
        for root in sorted(directory.iterdir()):
            if source.skips(root.name) or not _probe(root, folder=True):
                continue
            items.extend(self._plugin(source, root, self._name(root.name, root)))
        return items

    def _plugin(
        self,
        source: SourceConfig,
        root: Path,
        plugin: str,
        manifest: Path | None = None,
    ) -> list[Customization]:
        """Read one plugin: its expanded items, and its folder if a route copies it.

        ``manifest`` is the plugin manifest, ``.claude-plugin/plugin.json``
        unless an APM package keeps it at its root.

        Raises:
            SourceError: If the plugin cannot be read unambiguously. One that
                only relocates components can still be copied.
        """
        if not source.copies:
            return self._expanded(source, root, plugin, manifest)
        folder = self._folder(source, root, plugin)
        try:
            return [folder, *self._expanded(source, root, plugin, manifest)]
        except RelocatedPluginError as err:
            return [replace(folder, unexpanded=str(err))]

    def _folder(self, source: SourceConfig, root: Path, plugin: str) -> Customization:
        """Return a plugin's whole folder as one item, kept byte for byte.

        Withheld names stay out, except the files a harness needs to load the
        plugin at all.
        """
        contents = Contents(
            source.exclude,
            exceptions=Exceptions(
                self._allow(source), f"{Kind.PLUGIN}/{plugin}", PLUGIN_ESSENTIAL
            ),
            notes=plugin_folders,
            shared_root=root == source.path,
        )
        found, withheld = self._assets(root, contents, entry=None)
        assets = {asset.path: asset for asset in found}
        for path in PLUGIN_ESSENTIAL:
            if path not in assets and _probe(root / path, folder=False):
                # Windows and macOS also find ``Plugin.json`` by this name
                for other in [key for key in assets if key.casefold() == path]:
                    del assets[other]
                assets[path] = self._asset(root / path, path)
        return Customization(
            Kind.PLUGIN,
            plugin,
            source.name,
            UNREADABLE,
            plugin,
            tuple(
                replace(asset, path=f"{plugin}/{path}")
                for path, asset in sorted(assets.items())
            ),
            plugin=plugin,
            refusal=self._folder_refusal(source, plugin, assets),
            withheld=self._still_withheld(root, contents, withheld, assets),
        )

    def _still_withheld(
        self,
        root: Path,
        contents: Contents,
        withheld: tuple[Withheld, ...],
        assets: Mapping[str, Asset],
    ) -> tuple[Withheld, ...]:
        """Drop what was copied after all; list a partly copied folder's other files.

        Paths are compared ignoring letter case, as a restored file may be
        spelled differently on disk.
        """
        copied = {path.casefold() for path in assets}
        remaining: list[Withheld] = []
        for item in withheld:
            folder = item.path.casefold()
            if not item.path.endswith("/"):
                if folder not in copied:
                    remaining.append(item)
                continue
            if not any(path.startswith(folder) for path in copied):
                remaining.append(item)
                continue
            for parent, _, files in os.walk(root / item.path, onerror=self._walk_error):
                for name in files:
                    path = (Path(parent) / name).relative_to(root).as_posix()
                    if path.casefold() not in copied:
                        found = contents.withhold(path)
                        remaining.append(found or replace(item, path=path))
        return tuple(sorted(remaining, key=lambda item: item.path))

    def _folder_refusal(
        self, source: SourceConfig, plugin: str, assets: Mapping[str, Asset]
    ) -> str | None:
        """Return why a plugin's folder cannot be copied, or None if it can.

        File names are compared ignoring letter case, as some harness's file
        system may, so an odd spelling cannot slip past a check.
        """
        if not creatable(plugin):
            return "has a name Windows cannot use for a folder; rename the plugin"
        manifests = [path for path in assets if path.casefold() in PLUGIN_MANIFESTS]
        if not manifests:
            return (
                "has no plugin manifest (such as .claude-plugin/plugin.json or"
                " plugin.json), so no harness would load the copied folder"
            )
        contents = {path: _lenient(assets[path].content) for path in manifests}
        named = {
            posixpath.normpath(
                PLUGIN_ROOT_PREFIX.sub("", name.replace("\\", "/"))
            ).casefold()
            for data in contents.values()
            for name in _texts(data.get("mcpServers"))
        }
        servers = [
            path for path in assets if path.casefold() in {*PLUGIN_SERVER_FILES, *named}
        ]
        contents.update((path, _lenient(assets[path].content)) for path in servers)
        for path, data in contents.items():
            if SecretStore.references(data):
                return (
                    f"uses ${{secret:NAME}} in {path}, which SkillSinc fills in"
                    ' only for expanded plugins; use "plugins": "expand"'
                )
            if (
                source.format == "apm"
                and not source.mcp
                and (path in servers or "mcpServers" in data)
            ):
                return self._mcp_off(source)
        return None

    def _expanded(
        self, source: SourceConfig, root: Path, plugin: str, manifest: Path | None
    ) -> list[Customization]:
        """Expand one plugin into skills, agents, prompts, and MCP servers.

        A root ``plugin.json`` in the open Agent Plugins format is read as a
        manifest too, and its servers come from ``mcp.json``.
        """
        portable = self._portable(root)
        unsynced = self._unsynced_parts(source, root, plugin, manifest)
        expanded: list[Customization] = []
        for kind, part in PLUGIN_PARTS.items():
            folder = root / part
            if not _probe(folder, folder=True):
                continue
            if kind is Kind.SKILL:
                location = f"{Kind.PLUGIN}/{plugin}/{part}"
                expanded.extend(
                    self._skills(source, folder, bundled=portable, location=location)
                )
            else:
                expanded.extend(self._documents(source, kind, folder))
                unsynced.extend(
                    f"{part}/{path.name}/"
                    for path in sorted(folder.iterdir(), key=lambda path: path.name)
                    if not source.skips(path.name) and _probe(path, folder=True)
                )
        expanded.extend(self._plugin_mcp(source, root, unsynced, portable=portable))
        if not expanded and not source.copies:
            logger.warning("plugin '%s' has nothing SkillSinc can sync", plugin)
        losses: tuple[str, ...] = ()
        if unsynced:
            parts = ", ".join(unsynced)
            losses = (f"plugin '{plugin}' also has {parts}, which is not synced",)
        return [
            replace(
                item,
                plugin=plugin,
                losses=(*item.losses, *losses),
                refusal=item.refusal or self._plugin_refusal(item, portable=portable),
            )
            for item in expanded
        ]

    def _unsynced_parts(
        self, source: SourceConfig, root: Path, plugin: str, manifest: Path | None
    ) -> list[str]:
        """Check a plugin's manifests; return the keys and files no kind carries."""
        known = frozenset() if manifest is None else frozenset({APM_PLUGIN, *APM_FILES})
        own = manifest or root / PLUGIN_MANIFEST / APM_PLUGIN
        if not self._portable(root):
            return [
                *self._manifest(plugin, own),
                *self._unsynced(source, root, known),
            ]
        portable = root / PORTABLE_MANIFEST
        known |= {PORTABLE_MANIFEST, PORTABLE_SERVERS}
        return [
            *(self._manifest(plugin, own) if own != portable else ()),
            *self._manifest(plugin, portable, portable=True),
            *self._unsynced(source, root, known),
        ]

    def _plugin_mcp(
        self, source: SourceConfig, root: Path, unsynced: list[str], *, portable: bool
    ) -> list[Customization]:
        """Read a plugin's MCP servers, adding a file it ignores to ``unsynced``."""
        servers = root / PLUGIN_SERVERS
        open_servers = root / PORTABLE_SERVERS
        if portable and _probe(open_servers, folder=False):
            # The open format's servers win; a vendor copy may repeat them
            names = self._server_names(open_servers)
            if (
                _probe(servers, folder=False)
                and not self._server_names(servers) <= names
            ):
                unsynced.append(PLUGIN_SERVERS)
            servers = open_servers
        if not _probe(servers, folder=False):
            return []
        if source.format != "apm" or source.mcp:
            return self._plugin_servers(source, servers, portable=portable)
        # Never parsed, so a broken server file cannot block the plugin
        return self._plugin_server_names(source, servers)

    @staticmethod
    def _portable(root: Path) -> bool:
        """Return True if ``root`` has an Agent Plugins 1.x ``plugin.json``.

        Copilot CLI keeps its own manifest at the same path, so only the
        declared schema tells the open format apart.
        """
        path = root / PORTABLE_MANIFEST
        if not _probe(path, folder=False):
            return False
        try:
            schema = JsonDocument.load(path.read_bytes()).get("$schema")
        except (UnicodeDecodeError, ValueError):
            return False
        return isinstance(schema, str) and schema.startswith(PORTABLE_SCHEMA)

    def _plugin_servers(
        self, source: SourceConfig, path: Path, *, portable: bool
    ) -> list[Customization]:
        """Read a plugin's server file: an ``mcpServers`` map, or the bare map.

        The open format's ``mcp.json`` always has the ``mcpServers`` key.
        ``portable`` says the plugin itself is in the open format, where
        ``${PLUGIN_ROOT}`` names its folder in either file.
        """
        open_file = path.name == PORTABLE_SERVERS
        try:
            loaded = JsonDocument.load(path.read_bytes())
        except (UnicodeDecodeError, ValueError) as err:
            msg = f"{path}: invalid MCP server file ({err})"
            raise SourceError(msg) from err
        servers: JsonValue = loaded.get("mcpServers", None if open_file else loaded)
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
                refusal, server = None, written
                if not (portable and PORTABLE_VARIABLE.search(json.dumps(written))):
                    refusal, server = self._apm_variables(source, written)
                if open_file and refusal is None:
                    refusal, server = self._portable_server(server, path.parent)
                if refusal is not None:
                    items.append(
                        Customization(
                            Kind.MCP,
                            name,
                            source.name,
                            UNREADABLE,
                            f"{name}.json",
                            refusal=refusal,
                        )
                    )
                    continue
                raw = JsonDocument.dump(server)
                server = self._resolve(source, server, path)
                self.check_server(server, path)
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

    @staticmethod
    def _portable_server(
        server: dict[str, JsonValue], root: Path
    ) -> tuple[str | None, dict[str, JsonValue]]:
        """Map an Agent Plugins server onto the library MCP shape.

        Return a refusal instead if it runs a file from the plugin's folder.
        """
        files = package_files(
            [text for key in ("command", "args") for text in _texts(server.get(key))],
            (root,),
        )
        if files:
            reason = (
                f"runs {', '.join(files)} from inside its plugin, which is not"
                ' copied when the plugin is expanded; use "plugins": "copy"'
            )
            return reason, server
        if server.get("type") == PORTABLE_TRANSPORT:
            return None, {**server, "type": "http"}
        return None, server

    @staticmethod
    def _server_names(path: Path) -> frozenset[str]:
        """Return the servers a plugin's server file names; none if unreadable."""
        try:
            loaded = JsonDocument.load(path.read_bytes())
        except (UnicodeDecodeError, ValueError):
            return frozenset[str]()
        servers = loaded.get("mcpServers", loaded)
        return frozenset[str](servers if isinstance(servers, dict) else ())

    @staticmethod
    def _apm_variables(
        source: SourceConfig, server: dict[str, JsonValue]
    ) -> tuple[str | None, dict[str, JsonValue]]:
        """Apply APM's variable rules to a plugin server in an APM package."""
        if source.format != "apm":
            return None, server
        return ApmServer.variables(server, secrets=source.secrets)

    def _plugin_server_names(
        self, source: SourceConfig, path: Path
    ) -> list[Customization]:
        """Return a skipped placeholder per server a disabled ``.mcp.json`` names."""
        return [
            Customization(
                Kind.MCP,
                name,
                source.name,
                UNREADABLE,
                f"{name}.json",
                refusal=self._mcp_off(source),
            )
            for name in sorted(self._server_names(path))
            if valid_name(name)
        ]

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

    def _assets(
        self, package: Path, contents: Contents, entry: str | None = "SKILL.md"
    ) -> tuple[list[Asset], tuple[Withheld, ...]]:
        """Collect a folder's files except ``entry``, and what stays out.

        A withheld folder is entered only if ``allow`` names something in it;
        then what is left out of it is listed, not the folder.
        """
        assets: list[Asset] = []
        withheld: list[Withheld] = []
        entered: dict[Path, Withheld] = {}
        for root, directories, files in os.walk(package, onerror=self._walk_error):
            folder = Path(root).relative_to(package)
            inside = entered.get(folder)
            followed: list[str] = []
            for name in sorted(directories):
                relative = (folder / name).as_posix()
                kept_out = contents.withhold(relative, inside)
                if kept_out is None:
                    followed.append(name)
                elif contents.exceptions.reaches(relative, inside=inside is not None):
                    followed.append(name)
                    entered[folder / name] = kept_out
                else:
                    withheld.append(replace(kept_out, path=f"{kept_out.path}/"))
            directories[:] = followed
            for name in sorted(files):
                relative = (folder / name).as_posix()
                if relative == entry:
                    continue
                kept_out = contents.withhold(relative, inside)
                if kept_out is None:
                    assets.append(self._asset(Path(root) / name, relative))
                else:
                    withheld.append(kept_out)
        return assets, tuple(sorted(withheld, key=lambda item: item.path))

    @staticmethod
    def _asset(path: Path, relative: str) -> Asset:
        """Read one file as an asset at ``relative``, keeping its executable bit."""
        mode = path.stat().st_mode
        executable = bool(mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
        return Asset(relative, path.read_bytes(), executable)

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
    def check_server(server: Frontmatter, path: Path) -> None:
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
    def _manifest(plugin: str, path: Path, *, portable: bool = False) -> list[str]:
        """Check an optional manifest; return the keys SkillSinc does not sync.

        The open format fixes where components live, so a key that would move
        them has no effect there and is only reported.

        Raises:
            SourceError: If the manifest is invalid or names another plugin.
            RelocatedPluginError: If it moves components out of their
                standard folders.
        """
        if not _probe(path, folder=False):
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
        if relocated and not portable:
            msg = (
                f"{path}: SkillSinc reads only the standard plugin layout;"
                f" move {', '.join(relocated)} into their default folders"
            )
            raise RelocatedPluginError(msg)
        return [f"manifest key {key}" for key in manifest if key not in PLUGIN_METADATA]

    def _unsynced(
        self, source: SourceConfig, root: Path, known: frozenset[str] = frozenset()
    ) -> list[str]:
        """Name the plugin's top-level parts that no kind carries.

        ``known`` names further files that are read elsewhere.
        """
        found: list[str] = []
        for path in sorted(root.iterdir(), key=lambda path: path.name):
            name = path.name
            if name in PLUGIN_EXPANDED or name in known:
                continue
            if source.skips(name) and name not in PLUGIN_HIDDEN:
                continue
            if _probe(path, folder=True):
                found.append(f"{name}/")
            elif name == "SKILL.md" or not (
                name.endswith(".md") or name.startswith("LICENSE")
            ):
                found.append(name)
        return found

    @staticmethod
    def _plugin_refusal(item: Customization, *, portable: bool) -> str | None:
        """Refuse items whose files rely on variables only an installed plugin resolves.

        Skill assets are scanned too: a script copied out of the plugin would
        find nothing at ``${CLAUDE_PLUGIN_ROOT}``. ``portable`` also looks for
        the open format's ``${PLUGIN_ROOT}`` and ``${PLUGIN_DATA}``.
        """
        patterns = (PLUGIN_VARIABLE, *((PORTABLE_VARIABLE,) if portable else ()))
        contents = [item.document.raw, *(asset.content for asset in item.assets)]
        found = sorted(
            {
                match.group(0)
                for content in contents
                for pattern in patterns
                for match in pattern.finditer(content.decode("utf-8", errors="replace"))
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
        assets = item.assets
        if item.kind is Kind.FILES:
            # A files item's assets are placed under its name
            assets = tuple(
                replace(asset, path=name + asset.path.removeprefix(item.name))
                for asset in assets
            )
        note = f"renamed from '{item.name}' by sources.{item.source}.rename"
        return replace(
            item,
            name=name,
            document=document,
            file_name=file_name,
            assets=assets,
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


def _probe(path: Path, *, folder: bool) -> bool:
    """Return True if ``path`` is a folder (or a file), False if it is absent.

    ``Path.is_dir`` reads a permission error as "absent" on some Python
    versions, which would turn an unreadable package into an empty one and
    remove its synced output; any error but absence fails the read instead.

    Raises:
        OSError: If ``path`` exists but cannot be examined.
    """
    try:
        mode = path.stat().st_mode
    except OSError as err:
        if err.errno in ABSENT_ERRORS:
            return False
        raise
    return stat.S_ISDIR(mode) if folder else stat.S_ISREG(mode)


def _lenient(content: bytes) -> dict[str, JsonValue]:
    """Return a JSON object as a harness would read it, for safety checks only.

    Broken JSON is kept as text, under ``mcpServers`` if it mentions that key,
    since a lenient harness might still read it.
    """
    text = content.decode("utf-8-sig", errors="replace")
    try:
        # Numbers stay text: some are too long for Python, and none matter here
        data: object = json.loads(text, parse_int=str, parse_float=str)
    except (ValueError, RecursionError):
        text = JSON_ESCAPE.sub(lambda match: chr(int(match[1], 16)), text)
        return {"mcpServers" if "mcpServers" in text else "text": [text]}
    if isinstance(data, dict):
        return {str(key): value for key, value in data.items()}
    return {"text": text}


def _texts(value: JsonValue) -> list[str]:
    """Return ``value`` as a list of strings: itself, or a list's strings."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []
