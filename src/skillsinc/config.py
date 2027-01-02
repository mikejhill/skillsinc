"""Load and validate the JSONC configuration: sources, destinations, and routes."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Final, NoReturn

from skillsinc.conditions import SYSTEMS, Condition, SyncProfile
from skillsinc.exceptions import ConfigurationError
from skillsinc.layers import CONFIG_VERSION, LOCATIONS, LayerReader, Layers
from skillsinc.models import Customization, Kind, valid_name
from skillsinc.paths import PROJECT_CONFIG, PROJECT_STATE, Environment, absolute
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.schedule import parse_interval

# Names no item is read from; what an item's own folder holds is judged by
# ``contents`` instead (decision 0041)
DEFAULT_EXCLUDE: Final = (".*", "INTENT.md", "*.intent.md", "__pycache__", "*.pyc")
ALL_ITEMS: Final = ("*/*",)
# Names no item can have; a pattern without a class matching both matches any name
ANY_NAMES: Final = ("\0", "\0\0\0")
PLUGINS: Final = "plugins"
# How a route delivers plugins (decision 0039)
EXPAND: Final = "expand"
COPY: Final = "copy"
PLUGIN_MODES: Final = (EXPAND, COPY)
# The one profile whose destination may sit inside another destination
NESTABLE: Final = "files"
# Windows device names, unusable as file names with or without an extension
RESERVED_NAMES: Final = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{device}{number}" for device in ("COM", "LPT") for number in range(1, 10)}
)
SELECTOR_KINDS: Final = frozenset({"*", *(kind.value for kind in Kind)})
GITHUB_REPOSITORY: Final = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
COMMIT: Final = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
# ``scheme://userinfo@``: any userinfo may be a token, except an SSH user name
USERINFO: Final = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/@\s]*)@")
SSH_SCHEMES: Final = frozenset({"ssh://", "git+ssh://", "ssh+git://"})
FORMATS: Final = ("library", "apm")


def mask(text: str) -> str:
    """Hide credentials in any URL inside ``text``.

    Userinfo is hidden whole, since ``https://TOKEN@host`` carries a secret
    without a colon; only a bare SSH user name such as ``ssh://git@`` stays.
    """

    def hide(match: re.Match[str]) -> str:
        scheme, userinfo = match.group(1), match.group(2)
        if scheme.lower() in SSH_SCHEMES and ":" not in userinfo:
            return match.group(0)
        return f"{scheme}***@"

    return USERINFO.sub(hide, text)


@dataclass(frozen=True, slots=True)
class RemoteConfig:
    """Where a remote source's Git repository lives and which commit to read."""

    url: str
    label: str
    """How reports name the repository: ``owner/repo`` or the URL."""
    ref: str | None = None
    """Branch, tag, or full commit SHA; None follows the remote's ``HEAD``."""
    subdirectory: str = ""
    refresh: timedelta = timedelta(0)
    """Shortest time between remote checks; zero checks on every run."""
    github: bool = False

    @property
    def pinned(self) -> bool:
        """Return True if ``ref`` names one immutable commit."""
        return self.ref is not None and COMMIT.match(self.ref) is not None

    def cache_key(self, name: str) -> str:
        """Return the cache directory name: the source name plus a digest."""
        digest = hashlib.sha256(f"{self.url}\n{self.ref or ''}".encode()).hexdigest()
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        return f"{safe}-{digest[:12]}"


def creatable(name: str) -> bool:
    """Return True if every platform, Windows included, can create ``name``."""
    stem = name.partition(".")[0].upper()
    return not name.endswith(".") and stem not in RESERVED_NAMES


@dataclass(frozen=True, slots=True)
class SourceConfig:
    """A library of authored customizations: a local directory or a Git remote.

    For a remote source, ``path`` is its cache directory; the reader asks
    the remote cache which checkout to read.
    """

    name: str
    path: Path
    layout: Mapping[Kind, str]
    exclude: tuple[str, ...] | None = None
    """Names never read, at any depth, or None for the defaults (decision 0041)."""
    plugins: str = PLUGINS
    disabled: tuple[str, ...] = ()
    remote: RemoteConfig | None = None
    include: tuple[str, ...] = ALL_ITEMS
    """Selectors of the items this source offers; everything else is left out."""
    rename: Mapping[str, str] = field(default_factory=dict[str, str])
    """New names by exact selector, applied before every other selector."""
    secrets: bool = True
    """Whether MCP servers may use this machine's ``${secret:NAME}`` values."""
    format: str = "library"
    """How the directory is laid out: a SkillSinc library or an APM package."""
    mcp: bool = True
    """Whether an APM package's MCP servers become items (decision 0030)."""
    copies: bool = False
    """Whether a route copies this source's plugins, so they are read whole too."""
    allow: tuple[str, ...] = ()
    """Paths inside items delivered whatever ``exclude`` says (decision 0042)."""

    def skips(self, name: str) -> bool:
        """Return True if no item is read from a file or folder called ``name``."""
        patterns = DEFAULT_EXCLUDE if self.exclude is None else self.exclude
        return any(fnmatchcase(name, pattern) for pattern in patterns)

    def includes(self, item: Customization) -> bool:
        """Return True if ``item`` matches one of the source's ``include`` selectors."""
        return any(
            fnmatchcase(selector, pattern)
            for selector in item.selectors
            for pattern in self.include
        )

    def disables(self, item: Customization) -> bool:
        """Match source-owned items against case-sensitive canonical selectors."""
        return item.source == self.name and any(
            fnmatchcase(selector, pattern)
            for selector in item.selectors
            for pattern in self.disabled
        )


@dataclass(frozen=True, slots=True)
class DestinationConfig:
    """A harness directory that receives customizations."""

    name: str
    profile: str
    path: Path
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class RouteConfig:
    """Which items flow from which sources to which destinations."""

    sources: tuple[str, ...]
    destinations: tuple[str, ...]
    include: tuple[str, ...] = ALL_ITEMS
    exclude: tuple[str, ...] = ()
    allow_lossy: bool = False
    profiles: tuple[str, ...] = ()
    """Sync profiles this route belongs to; empty applies on every run."""
    plugins: str = EXPAND
    """``expand`` splits plugins into items; ``copy`` delivers their folders."""
    name: str = ""
    """What a file that includes this route's file calls it, to override it."""
    enabled: bool = True

    @property
    def copies(self) -> bool:
        """Return True if this route delivers plugins as whole folders."""
        return self.plugins == COPY

    def drops_plugin(self, plugin: str) -> bool:
        """Return True if ``exclude`` drops every item ``plugin`` could expand into.

        Used for a plugin whose items are unknown, so a pattern counts only if
        it matches any name of every kind, as ``plugins/<plugin>/*`` does.
        """
        return all(
            any(
                "[" not in pattern
                and all(
                    fnmatchcase(f"{PLUGINS}/{plugin}/{kind}/{name}", pattern)
                    for name in ANY_NAMES
                )
                for pattern in self.exclude
            )
            for kind in Kind
        )

    def selects(self, item: Customization) -> bool:
        """Return True if ``item`` comes from a routed source and passes the filters."""
        if item.source not in self.sources:
            return False
        included = self._matches(item, self.include)
        excluded = self._matches(item, self.exclude)
        return included and not excluded

    @staticmethod
    def _matches(item: Customization, patterns: tuple[str, ...]) -> bool:
        """Return True if any of ``item``'s selectors matches any pattern."""
        return any(
            fnmatchcase(selector, pattern)
            for selector in item.selectors
            for pattern in patterns
        )


@dataclass(frozen=True, slots=True)
class Config:
    """A validated configuration file."""

    path: Path
    sources: Mapping[str, SourceConfig]
    destinations: Mapping[str, DestinationConfig]
    routes: tuple[RouteConfig, ...]
    project: Path | None = None
    """The project root for a project configuration, or None for the user's."""
    schema: str | None = None
    """The ``$schema`` value, which only editors read."""
    profiles: Mapping[str, SyncProfile] = field(default_factory=dict[str, SyncProfile])
    """Named sync profiles that routes may belong to."""
    inactive_routes: tuple[RouteConfig, ...] = ()
    """Disabled routes and ones inactive profiles leave out; still checked for
    source overlaps."""
    layers: Layers | None = None
    """Where each value came from, or None for a file without ``includes``."""

    def state_directory(self, environment: Environment) -> Path:
        """Return where this configuration keeps its manifests and run lock.

        A project keeps its own under ``.config/skillsinc/state`` so its
        destinations never share manifests with the user's or another project's.
        """
        if self.project is None:
            return environment.state_directory
        return self.project / PROJECT_STATE


class Table:
    """Typed, strict accessor over one JSON object; reports unknown keys."""

    def __init__(self, data: Mapping[str, object], where: str) -> None:
        self._data = data
        self._where = where
        self._read: set[str] = set()

    @property
    def where(self) -> str:
        """Return this object's place in the configuration, for messages."""
        return self._where

    def string(self, key: str, default: str | None = None) -> str | None:
        """Return a string value, or ``default`` when absent."""
        value = self._take(key)
        if value is None:
            return default
        if not isinstance(value, str) or not value:
            self._fail(key, "a non-empty string")
        return value

    def has(self, key: str) -> bool:
        """Return True if ``key`` is present, whatever its value."""
        return key in self._data

    def strings(self, key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Return a list of strings, or ``default`` when absent."""
        value = self._take(key)
        if value is None:
            return default
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item for item in value
        ):
            self._fail(key, "a list of non-empty strings")
        return tuple(str(item) for item in value)

    def mapping(self, key: str) -> dict[str, str]:
        """Return an object of non-empty strings, or an empty one when absent."""
        value = self._take(key)
        if value is None:
            return {}
        if not isinstance(value, dict) or not all(
            isinstance(item, str) and item for item in value.values()
        ):
            self._fail(key, "an object of non-empty strings")
        return {str(name): str(item) for name, item in value.items()}

    def value(self, key: str) -> object:
        """Return a raw value (refusing null), or None when absent."""
        return self._take(key)

    def boolean(self, key: str, *, default: bool) -> bool:
        """Return a boolean value, or ``default`` when absent."""
        value = self._take(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            self._fail(key, "true or false")
        return value

    def integer(self, key: str) -> int | None:
        """Return an integer value, or None when absent."""
        value = self._take(key)
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            self._fail(key, "an integer")
        return value

    def table(self, key: str) -> Table | None:
        """Return a nested object, or None when absent."""
        value = self._take(key)
        if value is None:
            return None
        return self._child(value, f"{self._where}.{key}")

    def tables(self, key: str) -> dict[str, Table]:
        """Return an object of named sub-objects."""
        value = self._take(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            self._fail(key, "an object")
        return {
            str(name): self._child(entry, f"{self._where}.{key}.{name}")
            for name, entry in value.items()
        }

    def table_list(self, key: str) -> list[Table]:
        """Return an array of objects."""
        value = self._take(key)
        if value is None:
            return []
        if not isinstance(value, list):
            self._fail(key, "an array of objects")
        return [
            self._child(entry, f"{self._where}.{key}[{index}]")
            for index, entry in enumerate(value)
        ]

    def finish(self) -> None:
        """Raise if the object holds keys nobody read (usually typos)."""
        unknown = sorted(set(self._data) - self._read)
        if unknown:
            msg = f"{self._where}: unknown key(s): {', '.join(unknown)}"
            raise ConfigurationError(msg)

    # Internals

    def _take(self, key: str) -> object:
        """Mark ``key`` as read and return its raw value, refusing an explicit null."""
        self._read.add(key)
        if key in self._data and self._data[key] is None:
            msg = f"{self._where}.{key}: null is not allowed; omit the key instead"
            raise ConfigurationError(msg)
        return self._data.get(key)

    def _child(self, value: object, where: str) -> Table:
        """Wrap a nested object, rejecting other values."""
        if not isinstance(value, dict):
            msg = f"{where}: expected an object"
            raise ConfigurationError(msg)
        return Table({str(key): item for key, item in value.items()}, where)

    def _fail(self, key: str, expected: str) -> NoReturn:
        """Raise a type error for ``key``."""
        msg = f"{self._where}.{key}: expected {expected}"
        raise ConfigurationError(msg)


class ConfigLoader:
    """Read a configuration file, and what it includes, into a ``Config``."""

    def __init__(self, profiles: ProfileRegistry, environment: Environment) -> None:
        self._profiles = profiles
        self._environment = environment

    def load(self, path: Path, text: str | None = None) -> Config:
        """Parse and validate ``path``, or ``text`` as if it were its content.

        Raises:
            ConfigurationError: If the file, or one it includes, is missing,
                malformed, or inconsistent.
        """
        data, layers = LayerReader(self._environment).read(path, text)
        try:
            return self._build(path, data, layers)
        except ConfigurationError as err:
            if layers is None:
                raise
            msg = f"{err} (merged from {layers.describe()})"
            raise ConfigurationError(msg) from err

    def _build(
        self, path: Path, data: Mapping[str, object], layers: Layers | None
    ) -> Config:
        """Validate the merged ``data`` of ``path``."""
        root = Table(data, path.name)
        schema = root.string("$schema")
        version = root.integer("version")
        if version != CONFIG_VERSION:
            msg = f"{path}: unsupported version {version!r} (expected {CONFIG_VERSION})"
            raise ConfigurationError(msg)
        project = self._project(path, root.string("project"))
        base = project or path.parent
        profiles = self._profiles.scoped(project)
        sources = {
            name: self._source(name, table, base)
            for name, table in root.tables("sources").items()
        }
        destinations = {
            name: self._destination(name, table, base, profiles)
            for name, table in root.tables("destinations").items()
        }
        profiles = {
            name: self._profile(name, table)
            for name, table in root.tables("profiles").items()
        }
        routes = tuple(self._route(table) for table in root.table_list("routes"))
        root.finish()

        config = Config(
            path,
            sources,
            destinations,
            routes,
            project,
            schema,
            profiles,
            layers=layers,
        )
        self._check_references(config)
        self._check_overlaps(config)
        return self._without_disabled_routes(config)

    # Sections

    def _project(self, path: Path, raw: str | None) -> Path | None:
        """Return the project root this configuration belongs to, if any.

        A file at ``<root>/.config/skillsinc/config.json`` belongs to ``<root>``
        by convention, except the user configuration in the home directory.
        ``project`` names the root explicitly, relative to the file.

        Raises:
            ConfigurationError: If the named root is not a directory.
        """
        resolved = absolute(path)
        if raw is not None:
            if not raw.strip():
                msg = f"{path}: project: expected a directory, got an empty string"
                raise ConfigurationError(msg)
            root = absolute(self._environment.expand(raw, resolved.parent))
            if not root.is_dir():
                msg = f"{path}: project: {root} is not a directory"
                raise ConfigurationError(msg)
            return root
        if self._environment.is_user_config(resolved):
            return None
        root = resolved.parent.parent.parent
        conventional = resolved.parent == root / PROJECT_CONFIG
        home = absolute(self._environment.home)
        return root if conventional and root != home else None

    def _source(self, name: str, table: Table, base: Path) -> SourceConfig:
        """Build one source."""
        raw = table.string("path")
        remote = self._remote(name, table)
        if raw is None and remote is None:
            msg = (
                f"sources.{name}.path is required, unless github or git names a remote"
            )
            raise ConfigurationError(msg)
        if raw is not None and remote is not None:
            msg = f"sources.{name} needs exactly one of {', '.join(LOCATIONS)}"
            raise ConfigurationError(msg)
        source_format, mcp = self._format(name, table, local=remote is None)
        layout_table = table.table("layout")
        if source_format == "apm" and layout_table is not None:
            msg = (
                f"sources.{name}.layout does not apply to format 'apm', whose"
                " layout is fixed; use format 'library' with a layout instead"
            )
            raise ConfigurationError(msg)
        layout, plugins = self._layout(layout_table)
        exclude = table.strings("exclude") if table.has("exclude") else None
        allow = self._allowed_paths(name, table)
        include = self._selectors(name, table, "include", ALL_ITEMS)
        if not include:
            msg = (
                f"sources.{name}.include: list at least one selector, or remove"
                " the routes that read this source"
            )
            raise ConfigurationError(msg)
        disabled = self._selectors(name, table, "disabled")
        rename = self._renames(name, table)
        secrets = table.boolean("secrets", default=remote is None)
        table.finish()
        if remote is not None:
            path = self._environment.remote_cache / remote.cache_key(name)
        else:
            path = self._environment.expand(str(raw), base)
        return SourceConfig(
            name,
            path,
            layout,
            exclude,
            plugins,
            disabled,
            remote,
            include,
            rename,
            secrets,
            source_format,
            mcp,
            allow=allow,
        )

    @staticmethod
    def _allowed_paths(name: str, table: Table) -> tuple[str, ...]:
        """Return ``allow``, refusing patterns that could never match.

        Raises:
            ConfigurationError: If a pattern is not a relative path into an item.
        """
        allow = table.strings("allow")
        kinds = {kind.value for kind in (Kind.SKILL, Kind.FILES, Kind.PLUGIN)}
        for pattern in allow:
            parts = pattern.split("/")
            if (
                "\\" in pattern
                or not {"", ".", ".."}.isdisjoint(parts)
                or parts[0] not in {"*", "**", *kinds}
                or ("**" not in parts and len(parts) <= len(("kind", "name")))
            ):
                msg = (
                    f"sources.{name}.allow: {pattern!r} is not a path inside an item;"
                    " write <kind>/<name>/<path>, such as skills/review/assets/.env,"
                    f" where <kind> is {', '.join(sorted(kinds))}, or start with **/"
                )
                raise ConfigurationError(msg)
        return allow

    @staticmethod
    def _format(name: str, table: Table, *, local: bool) -> tuple[str, bool]:
        """Return the source's ``format`` and whether its APM MCP servers sync."""
        source_format = table.string("format", "library") or "library"
        if source_format not in FORMATS:
            msg = (
                f"sources.{name}.format: expected one of {', '.join(FORMATS)},"
                f" got {source_format!r}"
            )
            raise ConfigurationError(msg)
        if source_format != "apm" and table.value("mcp") is not None:
            msg = f"sources.{name}.mcp applies only to format 'apm'"
            raise ConfigurationError(msg)
        return source_format, table.boolean("mcp", default=local)

    @classmethod
    def _remote(cls, name: str, table: Table) -> RemoteConfig | None:
        """Build a source's remote settings, or None for a local source."""
        where = f"sources.{name}"
        github = table.string("github")
        url = table.string("git")
        ref = table.string("ref")
        subdirectory = table.string("subdirectory")
        refresh = table.string("refresh")
        if github is None and url is None:
            extra = [
                key
                for key, value in (
                    ("ref", ref),
                    ("subdirectory", subdirectory),
                    ("refresh", refresh),
                )
                if value is not None
            ]
            if extra:
                msg = f"{where}: {', '.join(extra)} applies only to github or git"
                raise ConfigurationError(msg)
            return None
        if github is not None and url is not None:
            msg = f"{where} needs exactly one of {', '.join(LOCATIONS)}"
            raise ConfigurationError(msg)
        if github is not None:
            if not GITHUB_REPOSITORY.match(github) or github.endswith(".git"):
                msg = f"{where}.github: expected 'owner/repo', got {github!r}"
                raise ConfigurationError(msg)
            url, label = f"https://github.com/{github}.git", github
        else:
            url = cls._url(where, str(url))
            label = mask(url)
        return RemoteConfig(
            url=url,
            label=label,
            ref=cls._ref(where, ref),
            subdirectory=cls._subdirectory(where, subdirectory or ""),
            refresh=cls._refresh(where, refresh),
            github=github is not None,
        )

    @staticmethod
    def _url(where: str, url: str) -> str:
        """Refuse URLs that embed credentials, without echoing them.

        Git's credentials belong in a credential helper, an SSH key, or a
        token variable, never in configuration, reports, or cache state.
        """
        if mask(url) != url:
            msg = (
                f"{where}.git: do not put credentials or a user name in the URL;"
                " use a Git credential helper, an SSH key, or GH_TOKEN for"
                " github sources"
            )
            raise ConfigurationError(msg)
        # A folder above a local repository may have a space in its name
        bare = url.replace(" ", "") if Path(url).is_absolute() else url
        if url.startswith("-") or any(char.isspace() for char in bare):
            msg = f"{where}.git: invalid repository URL {mask(url)!r}"
            raise ConfigurationError(msg)
        return url

    @staticmethod
    def _ref(where: str, ref: str | None) -> str | None:
        """Refuse refs Git would read as an option or that cannot name a ref."""
        if ref is not None and (
            ref.startswith("-")
            or any(char.isspace() or char in "~^:?*[\\" for char in ref)
            or ".." in ref
        ):
            msg = f"{where}.ref: invalid branch, tag, or commit {ref!r}"
            raise ConfigurationError(msg)
        return ref

    @staticmethod
    def _subdirectory(where: str, subdirectory: str) -> str:
        """Return a relative, forward-slash path inside the repository."""
        parts = [part for part in subdirectory.split("/") if part]
        if (
            "\\" in subdirectory
            or subdirectory.startswith("/")
            or any(part in {".", ".."} for part in parts)
            or ":" in subdirectory
        ):
            msg = (
                f"{where}.subdirectory: expected a relative path inside the"
                f" repository using '/', got {subdirectory!r}"
            )
            raise ConfigurationError(msg)
        return "/".join(parts)

    @staticmethod
    def _refresh(where: str, refresh: str | None) -> timedelta:
        """Parse the minimum time between remote checks."""
        if refresh is None:
            return timedelta(0)
        try:
            return parse_interval(refresh)
        except ValueError as err:
            msg = f"{where}.refresh: {err}"
            raise ConfigurationError(msg) from err

    @staticmethod
    def _selectors(
        name: str, table: Table, key: str, default: tuple[str, ...] = ()
    ) -> tuple[str, ...]:
        """Validate item selectors rather than interpreting them as filesystem paths."""
        selectors = table.strings(key, default)
        for selector in selectors:
            parts = selector.split("/")
            match parts:
                case [kind, _] | ["plugins", _, kind, _]:
                    shaped = kind in SELECTOR_KINDS
                case _:
                    shaped = False
            canonical = "\\" not in selector and all(
                part.strip() and part not in {".", ".."} for part in parts
            )
            if not canonical or not shaped:
                msg = (
                    f"sources.{name}.{key}: invalid selector {selector!r}; "
                    "use 'kind/name' or 'plugins/plugin/kind/name' with a supported "
                    "kind (or '*'), nonempty components, and forward slashes; "
                    "'.' and '..' components are not allowed"
                )
                raise ConfigurationError(msg)
        return selectors

    @classmethod
    def _renames(cls, name: str, table: Table) -> dict[str, str]:
        """Validate ``rename``: exact selectors mapped to valid item names."""
        renames = table.mapping("rename")
        where = f"sources.{name}.rename"
        for selector, new in renames.items():
            match selector.split("/"):
                case [kind, item]:
                    names = [item]
                case ["plugins", plugin, kind, item]:
                    names = [plugin, item]
                case _:
                    kind, names = "", []
            valid = (
                kind in SELECTOR_KINDS - {"*", PLUGINS}
                and bool(names)
                and all(valid_name(part) for part in names)
            )
            if not valid:
                msg = (
                    f"{where}: invalid key {selector!r}; use an exact 'kind/name'"
                    " or 'plugins/plugin/kind/name' selector, without wildcards;"
                    " a plugin itself cannot be renamed"
                )
                raise ConfigurationError(msg)
            if not valid_name(new) or not creatable(new):
                msg = (
                    f"{where}.{selector}: invalid name {new!r}; use letters, digits,"
                    " '.', '_', and '-', starting with a letter or digit, not ending"
                    " in '.', and not a Windows device name such as CON or NUL"
                )
                raise ConfigurationError(msg)
        return renames

    @staticmethod
    def _layout(table: Table | None) -> tuple[dict[Kind, str], str]:
        """Return each kind's and the plugins directory from ``layout``."""
        layout = {kind: kind.value for kind in Kind}
        if table is None:
            return layout, PLUGINS
        for kind in Kind:
            if kind is Kind.PLUGIN:
                continue
            directory = table.string(kind.value)
            if directory is not None:
                layout[kind] = directory
        plugins = table.string(PLUGINS, PLUGINS) or PLUGINS
        table.finish()
        return layout, plugins

    def _destination(
        self, name: str, table: Table, base: Path, profiles: ProfileRegistry
    ) -> DestinationConfig:
        """Build one destination, defaulting its path from the profile.

        In a project the default is the profile's folder in the project.
        """
        profile_name = table.string("profile", name) or name
        profile = profiles.get(profile_name)
        raw = table.string("path")
        enabled = table.boolean("enabled", default=True)
        table.finish()
        if raw is not None:
            path = self._environment.expand(raw, base)
        else:
            default = profile.default_path(self._environment)
            if default is None:
                scope = " in a project" if profile.project is not None else ""
                msg = (
                    f"destinations.{name}.path is required for profile"
                    f" '{profile.name}'{scope}"
                )
                raise ConfigurationError(msg)
            path = default
        return DestinationConfig(name, profile.name, path, enabled)

    @classmethod
    def _profile(cls, name: str, table: Table) -> SyncProfile:
        """Build one sync profile."""
        where = f"profiles.{name}"
        if not valid_name(name):
            msg = (
                f"{where}: invalid profile name; use letters, digits, '.', '_',"
                " and '-', starting with a letter or digit"
            )
            raise ConfigurationError(msg)
        description = table.string("description", "") or ""
        default = table.boolean("default", default=True)
        when = table.table("when")
        table.finish()
        return SyncProfile(
            name, description, default, None if when is None else cls._when(where, when)
        )

    @staticmethod
    def _when(where: str, table: Table) -> Condition:
        """Build a profile's ``when`` conditions."""
        where = f"{where}.when"
        hosts = table.strings("host")
        systems = table.strings("os")
        unknown = [system for system in systems if system not in SYSTEMS]
        if unknown:
            msg = (
                f"{where}.os: unknown system(s) {', '.join(unknown)};"
                f" use {', '.join(SYSTEMS)}"
            )
            raise ConfigurationError(msg)
        raw = table.value("env")
        variables: dict[str, str | bool] = {}
        if raw is not None:
            if not isinstance(raw, dict) or not all(
                isinstance(key, str)
                and key
                and (isinstance(value, bool) or (isinstance(value, str) and value))
                for key, value in raw.items()
            ):
                msg = (
                    f"{where}.env: expected an object of variable names to a value"
                    " pattern, true, or false"
                )
                raise ConfigurationError(msg)
            variables = {str(key): value for key, value in raw.items()}
        table.finish()
        if not (hosts or systems or variables):
            msg = f"{where}: list at least one of host, os, or env"
            raise ConfigurationError(msg)
        return Condition(hosts, systems, variables)

    @staticmethod
    def _route(table: Table) -> RouteConfig:
        """Build one route."""
        plugins = table.string("plugins", EXPAND) or EXPAND
        if plugins not in PLUGIN_MODES:
            msg = (
                f"{table.where}.plugins: unknown value {plugins!r}; use"
                f" {' or '.join(repr(mode) for mode in PLUGIN_MODES)}"
            )
            raise ConfigurationError(msg)
        route = RouteConfig(
            sources=table.strings("sources"),
            destinations=table.strings("destinations"),
            include=table.strings("include", ALL_ITEMS),
            exclude=table.strings("exclude"),
            allow_lossy=table.boolean("allow_lossy", default=False),
            profiles=table.strings("profiles"),
            plugins=plugins,
            name=table.string("name", "") or "",
            enabled=table.boolean("enabled", default=True),
        )
        table.finish()
        return route

    @staticmethod
    def _without_disabled_routes(config: Config) -> Config:
        """Set disabled routes aside, and every destination only they reach.

        Such a destination is left alone, like one only inactive profiles
        reach, so disabling a route never empties a whole harness folder.
        """
        disabled = [route for route in config.routes if not route.enabled]
        if not disabled:
            return config
        routes = tuple(route for route in config.routes if route.enabled)
        reached = {name for route in routes for name in route.destinations}
        frozen = {name for route in disabled for name in route.destinations} - reached
        return replace(
            config,
            routes=routes,
            destinations={
                name: replace(destination, enabled=False)
                if name in frozen
                else destination
                for name, destination in config.destinations.items()
            },
            inactive_routes=tuple(
                # It may still name a source this configuration removed
                replace(
                    route,
                    sources=tuple(
                        name for name in route.sources if name in config.sources
                    ),
                )
                for route in disabled
            ),
        )

    # Validation

    @staticmethod
    def _check_references(config: Config) -> None:
        """Every route must name existing sources and destinations.

        A disabled route may still name ones an overriding file removed.
        """
        layers = config.layers
        names: set[str] = set()
        for index, route in enumerate(config.routes):
            where = f"routes[{index}]"
            if route.name:
                where += f" ({route.name})"
                if route.name in names:
                    msg = f"{where}: two routes are named {route.name!r}"
                    raise ConfigurationError(msg)
                names.add(route.name)
            if not route.sources or not route.destinations:
                msg = f"{where}: needs at least one source and one destination"
                raise ConfigurationError(msg)

            def unknown(
                section: str,
                used: tuple[str, ...],
                known: Mapping[str, object],
                *,
                lenient: bool = not route.enabled,
            ) -> list[str]:
                """Return the undefined names, minus ones removed on purpose."""
                return [
                    name
                    for name in used
                    if name not in known
                    and not (
                        lenient and layers is not None and layers.removes(section, name)
                    )
                ]

            missing = unknown("sources", route.sources, config.sources)
            missing += unknown("destinations", route.destinations, config.destinations)
            if missing:
                msg = f"{where}: unknown source/destination: {', '.join(missing)}"
                raise ConfigurationError(msg)
            undefined = unknown("profiles", route.profiles, config.profiles)
            if undefined:
                msg = (
                    f"{where}.profiles: undefined profile(s): {', '.join(undefined)};"
                    " define them under the top-level profiles"
                )
                raise ConfigurationError(msg)

    @staticmethod
    def _check_overlaps(config: Config) -> None:
        """Destinations may not share or nest directories; ownership would clash.

        A ``files`` destination may sit inside another destination's directory,
        such as ``~/.agents/context`` inside ``~/.agents``: the planner blocks
        the outer destination if it would write inside the inner one.
        """
        destinations: list[tuple[Path, DestinationConfig]] = []
        for destination in config.destinations.values():
            try:
                resolved = destination.path.resolve()
            except (OSError, RuntimeError) as err:
                msg = (
                    f"cannot resolve destination '{destination.name}'"
                    f" ({destination.path}): {err}"
                )
                raise ConfigurationError(msg) from err
            destinations.append((resolved, destination))
        destinations.sort(key=lambda entry: entry[0])
        for index, (first_path, first) in enumerate(destinations):
            for second_path, second in destinations[index + 1 :]:
                if not second_path.is_relative_to(first_path):
                    break
                if second_path != first_path and second.profile == NESTABLE:
                    continue
                msg = (
                    f"destinations '{first.name}' and '{second.name}' overlap"
                    f" ({first.path} and {second.path})"
                )
                if second_path != first_path:
                    msg += "; only a files destination may sit inside another"
                raise ConfigurationError(msg)
