"""Read a configuration file and merge it over the files its ``includes`` name.

Each file is one layer. The included files come first, in the order they are
listed, and the file that names them comes last, so its values win (decision
0044). Merging happens in memory on every run; no file is ever written.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, NoReturn

from skillsinc.entries import JsonDocument
from skillsinc.exceptions import ConfigurationError
from skillsinc.jsonc import Jsonc
from skillsinc.paths import Environment, absolute

CONFIG_VERSION: Final = 1
INCLUDES: Final = "includes"
ROUTES: Final = "routes"
SOURCES: Final = "sources"
# The sections holding named entries
NAMED: Final = (SOURCES, "destinations", "profiles")
# A source names exactly one of these
LOCATIONS: Final = ("path", "github", "git")
# What only a remote location takes
REMOTE_ONLY: Final = ("ref", "subdirectory", "refresh")
# Sections whose entries may hold a ``path`` relative to their own file
LOCATED: Final = (SOURCES, "destinations")
TOML_RETIRED: Final = (
    "TOML configuration is no longer read; rewrite it as config.json, see"
    " https://github.com/mikejhill/skillsinc/blob/main/docs/guides/configuration.md"
    "#migrating-from-toml"
)

type Key = tuple[str, ...]
"""A value's place in the merged configuration: ``("sources", "team", "path")``."""
type Object = dict[str, object]


@dataclass(frozen=True, slots=True)
class MergedEntry:
    """One merged source, destination, profile, or route, and who set it."""

    label: str
    file: Path
    """The file that first defined the entry."""
    overrides: Mapping[str, Path]
    """Properties another file set or added, with that file."""
    values: Mapping[str, object]

    @property
    def enabled(self) -> bool:
        """Return False if the merged entry is switched off."""
        return self.values.get("enabled") is not False

    def names(self, key: str) -> tuple[str, ...]:
        """Return the list of names at ``key`` of a route."""
        value = self.values.get(key)
        return tuple(map(str, value)) if isinstance(value, list) else ()


@dataclass(frozen=True, slots=True)
class Layers:
    """Where each value of a configuration with ``includes`` came from."""

    files: tuple[Path, ...]
    """Every file read, weakest first; the configuration itself is last."""
    named: tuple[Path, ...]
    """Every path that must stay in place: ``files`` and other names for them."""
    data: Mapping[str, object]
    """The merged configuration, before validation."""
    origins: Mapping[Key, Path]
    removed: Mapping[Key, Path]
    """Values a later file removed with null, with the file that did."""

    def removes(self, section: str, name: str) -> bool:
        """Return True if a file removed the inherited entry ``section.name``."""
        return (section, name) in self.removed

    def entries(self, section: str) -> Iterator[MergedEntry]:
        """Yield the merged entries of ``section``, in order."""
        raw = self.data.get(section)
        if isinstance(raw, dict):
            named = [(str(name), str(name), value) for name, value in raw.items()]
        elif isinstance(raw, list):
            named = [
                (route_label(index, value), str(index), value)
                for index, value in enumerate(raw)
            ]
        else:
            named = []
        for label, name, value in named:
            file = self.origins[section, name]
            overrides = {
                ".".join(key[2:]): origin
                for key, origin in self.origins.items()
                if key[:2] == (section, name)
                and len(key) > len((section, name))
                # Name a new object once, not each value in it
                and origin not in {file, self.origins[key[:-1]]}
            }
            values = value if isinstance(value, dict) else {}
            yield MergedEntry(label, file, overrides, values)

    def describe(self) -> str:
        """Return the files in merge order, for messages."""
        return ", then ".join(str(file) for file in self.files)


def route_label(index: int, route: object) -> str:
    """Return how messages name a route: its ``name``, else its position."""
    name = route.get("name") if isinstance(route, dict) else None
    return name if isinstance(name, str) and name else f"{ROUTES}[{index}]"


def local(url: str) -> bool:
    """Return True if Git reads ``url`` as a path, not a URL or ``host:path``."""
    before_slash = url.partition("/")[0]
    return bool(url) and not url.startswith("-") and ":" not in before_slash


@dataclass(slots=True)
class Found:
    """What following ``includes`` has come across so far."""

    named: list[Path]
    seen: set[object]
    layers: list[tuple[Path, Object]] = field(default_factory=list)


class LayerReader:
    """Read a configuration file together with everything it includes."""

    def __init__(self, environment: Environment) -> None:
        self._environment = environment

    def read(self, path: Path, text: str | None = None) -> tuple[Object, Layers | None]:
        """Return the merged data of ``path``, and its layers if it has includes.

        ``text`` stands in for the content of ``path``. A file without
        ``includes`` is returned exactly as parsed.

        Raises:
            ConfigurationError: If any file is missing, unreadable, or
                malformed, if files include each other in a loop, or if a
                file removes a value that no included file sets.
        """
        data = self._parse(path, text)
        if INCLUDES not in data:
            return data, None
        main = self._tidy(path)
        found = Found(named=[main], seen={self._identity(main)})
        self._collect(main, data, (main,), found)
        merger = Merger()
        for file, layer in found.layers:
            merger.add(file, layer)
        merged = {
            key: value
            for key, value in data.items()
            if key not in {INCLUDES, ROUTES, *NAMED}
        } | merger.data
        return merged, Layers(
            tuple(file for file, _ in found.layers),
            tuple(found.named),
            merged,
            merger.origins,
            merger.removed,
        )

    # Internals

    def _collect(
        self,
        path: Path,
        data: Object,
        chain: tuple[Path, ...],
        found: Found,
    ) -> None:
        """Append everything ``path`` includes, then ``path`` itself.

        A file reached twice is merged once, at its first and weakest place,
        so its routes are not doubled and it never undoes an override.
        """
        for target in self._targets(path, data):
            found.named.append(target)
            identity = self._identity(target)
            if identity in {self._identity(link) for link in chain}:
                loop = " -> ".join(str(link) for link in (*chain, target))
                msg = f"{path}: {INCLUDES}: files include each other in a loop: {loop}"
                raise ConfigurationError(msg)
            if identity in found.seen:
                continue
            found.seen.add(identity)
            included = self._parse(target, included_by=path)
            self._check_included(target, included)
            self._anchor(target, included)
            self._collect(target, included, (*chain, target), found)
        found.layers.append((path, data))

    def _targets(self, path: Path, data: Object) -> list[Path]:
        """Return the files ``data`` includes, resolved against ``path``'s folder."""
        raw = data.get(INCLUDES, [])
        if not isinstance(raw, list) or not all(
            isinstance(item, str) and item.strip() for item in raw
        ):
            msg = f"{path}: {INCLUDES}: expected a list of file paths"
            raise ConfigurationError(msg)
        return [
            self._tidy(self._environment.expand(str(item), path.parent)) for item in raw
        ]

    @staticmethod
    def _tidy(path: Path, *, may_be_missing: bool = False) -> Path:
        """Return ``path`` absolute, without ``..`` unless that leads elsewhere.

        The system follows a link before ``..``, so dropping both would name
        another file than the one that is read. A path that cannot be followed
        keeps its ``..`` and fails when read, rather than reading its neighbour;
        only a destination, which a sync creates, ``may_be_missing``.
        """
        strict = not may_be_missing
        plain, tidy = path.absolute(), absolute(path)
        try:
            same = plain.resolve(strict=strict) == tidy.resolve(strict=strict)
        except (OSError, RuntimeError):
            return plain
        return tidy if same else plain

    @staticmethod
    def _identity(path: Path) -> object:
        """Return what names the file itself, whatever link or spelling led to it."""
        try:
            resolved = path.resolve()
            # Some network drives give every file the same empty number
            status = resolved.stat() if resolved.is_file() else None
        except (OSError, RuntimeError) as err:
            msg = f"cannot resolve configuration file {path}: {err}"
            raise ConfigurationError(msg) from err
        if status is None or not status.st_ino:
            return resolved
        return status.st_dev, status.st_ino

    @staticmethod
    def _check_included(path: Path, data: Object) -> None:
        """Refuse an included file that is not a configuration of its own."""
        version = data.get("version")
        if type(version) is not int or version != CONFIG_VERSION:
            msg = f"{path}: unsupported version {version!r} (expected {CONFIG_VERSION})"
            raise ConfigurationError(msg)
        if not isinstance(data.get("$schema", ""), str):
            msg = f"{path}: $schema: expected a string"
            raise ConfigurationError(msg)
        if "project" in data:
            msg = (
                f"{path}: project: not allowed in an included file; set it in the"
                " configuration that includes this one"
            )
            raise ConfigurationError(msg)
        unknown = sorted(data.keys() - {"$schema", "version", INCLUDES, ROUTES, *NAMED})
        if unknown:
            msg = f"{path}: unknown key(s): {', '.join(unknown)}"
            raise ConfigurationError(msg)

    def _anchor(self, path: Path, data: Object) -> None:
        """Make the entry paths in an included file absolute from its own folder.

        A ``git`` location may be a local path too, which Git would otherwise
        resolve against the folder SkillSinc happens to run in.
        """
        for section in LOCATED:
            entries = data.get(section)
            for entry in entries.values() if isinstance(entries, dict) else ():
                raw = entry.get("path") if isinstance(entry, dict) else None
                if isinstance(entry, dict) and isinstance(raw, str) and raw:
                    target = self._environment.expand(raw, path.parent)
                    entry["path"] = str(
                        self._tidy(target, may_be_missing=section != SOURCES)
                    )
                url = entry.get("git") if isinstance(entry, dict) else None
                if isinstance(entry, dict) and isinstance(url, str) and local(url):
                    target = self._environment.expand(url, path.parent)
                    entry["git"] = self._tidy(target).as_posix()

    @staticmethod
    def _parse(
        path: Path, text: str | None = None, *, included_by: Path | None = None
    ) -> Object:
        """Read one JSONC file: JSON plus comments and trailing commas."""
        if path.suffix == ".toml":
            msg = f"{path}: {TOML_RETIRED}"
            raise ConfigurationError(msg)
        context = "" if included_by is None else f" (included by {included_by})"
        try:
            if text is None:
                text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError as err:
            if included_by is not None:
                msg = f"included file not found: {path}{context}"
                raise ConfigurationError(msg) from err
            legacy = path.with_suffix(".toml")
            hint = TOML_RETIRED if legacy.is_file() else "run `skillsinc init`"
            msg = f"configuration file not found: {path} ({hint})"
            raise ConfigurationError(msg) from err
        except (OSError, UnicodeDecodeError) as err:
            msg = f"cannot read configuration file {path}{context}: {err}"
            raise ConfigurationError(msg) from err
        try:
            plain = Jsonc.blank_trailing_commas(Jsonc.blank_comments(text))
            data = JsonDocument.load(plain.encode())
        except ValueError as err:
            msg = f"{path}: invalid JSONC: {err}{context}"
            raise ConfigurationError(msg) from err
        return dict(data)


class Merger:
    """Merge layers, weakest first, recording which file set each value.

    Objects merge key by key. Any other value replaces the inherited one
    whole, and null removes it. Routes are a list, so a route with a ``name``
    merges into the inherited route of that name and any other is added.
    """

    def __init__(self) -> None:
        self._named: dict[str, Object] = {}
        self._routes: list[Object] | None = None
        self.origins: dict[Key, Path] = {}
        self.removed: dict[Key, Path] = {}
        self._file = Path()

    @property
    def data(self) -> Object:
        """Return the merged sections that any layer has."""
        routes: Object = {} if self._routes is None else {ROUTES: self._routes}
        return {**self._named, **routes}

    def add(self, file: Path, layer: Object) -> None:
        """Merge ``layer``, read from ``file``, over the layers added before.

        Raises:
            ConfigurationError: If a section has the wrong type, two of the
                layer's routes share a name, or null removes nothing.
        """
        self._file = file
        for section in NAMED:
            if section not in layer:
                continue
            value = layer[section]
            if not isinstance(value, dict):
                self._fail((section,), "expected an object")
            self._merge(self._named.setdefault(section, {}), value, (section,))
        if ROUTES in layer:
            value = layer[ROUTES]
            if not isinstance(value, list):
                self._fail((ROUTES,), "expected an array of objects")
            self._merge_routes(value)

    # Internals

    def _merge(self, base: Object, overlay: Mapping[str, object], key: Key) -> None:
        """Merge ``overlay`` into the object ``base`` at ``key``, in place."""
        for name, value in overlay.items():
            child = (*key, name)
            current = base.get(name)
            if (
                name in LOCATIONS
                and key[:-1] == (SOURCES,)
                and value is not None
                and not (isinstance(value, str) and value)
            ):
                # It would drop an inherited location before a later file hid it
                self._fail(child, "expected a non-empty string")
            if value is None:
                self._remove(base, name, child)
            elif isinstance(value, dict) and isinstance(current, dict):
                if key == (SOURCES,):
                    self._replace_location(current, value, child)
                self._merge(current, value, child)
            else:
                # A wrong type fails here, because a later layer could replace
                # it and hide that it erased what an earlier layer set
                entry = key in {(section,) for section in NAMED}
                if not isinstance(value, dict) and (entry or isinstance(current, dict)):
                    self._fail(child, "expected an object")
                if isinstance(value, dict) and current is not None:
                    self._fail(child, "an included file sets this to a plain value")
                self._forget(child)
                base[name] = self._added(value, child)

    def _merge_routes(self, overlay: list[object]) -> None:
        """Merge named routes into inherited ones and append the others."""
        routes = self._routes = self._routes or []
        inherited = {
            route["name"]: index
            for index, route in enumerate(routes)
            if isinstance(route.get("name"), str)
        }
        names: set[str] = set()
        for position, route in enumerate(overlay):
            if not isinstance(route, dict):
                self._fail((ROUTES, str(position)), "expected an object")
            name = route.get("name")
            if isinstance(name, str):
                if name in names:
                    self._fail((ROUTES,), f"two routes are named {name!r}")
                names.add(name)
            index = inherited.get(name) if isinstance(name, str) else None
            if index is not None:
                changes = {key: route[key] for key in route if key != "name"}
                self._merge(routes[index], changes, (ROUTES, str(index)))
            else:
                routes.append(self._added_object(route, (ROUTES, str(len(routes)))))

    def _added(self, value: object, key: Key) -> object:
        """Record a new value at ``key`` and return the copy to store."""
        if isinstance(value, dict):
            return self._added_object(value, key)
        self.origins[key] = self._file
        return copy.deepcopy(value)

    def _added_object(self, value: Mapping[str, object], key: Key) -> Object:
        """Record a new object at ``key``, and each value in it."""
        self.origins[key] = self._file
        added: Object = {}
        self._merge(added, value, key)
        return added

    def _remove(self, base: Object, name: str, key: Key) -> None:
        """Drop an inherited value, refusing a null that removes nothing."""
        if name not in base and key not in self.removed:
            self._fail(
                key,
                "null removes a value set by an included file, and none sets this"
                " one; omit the key instead",
            )
        base.pop(name, None)
        self._forget(key)
        self.removed[key] = self._file

    def _replace_location(
        self, current: Object, overlay: Mapping[str, object], key: Key
    ) -> None:
        """Let a new location replace an inherited one of another type.

        A source has exactly one location, so naming ``path`` also drops an
        inherited ``github`` or ``git`` and the settings only those take.
        """
        given = {name for name in LOCATIONS if overlay.get(name) is not None}
        if not given:
            return
        stale = set(LOCATIONS) - given
        if "path" in given:
            stale.update(REMOTE_ONLY)
        for name in stale - overlay.keys():
            if name in current:
                del current[name]
                self._forget((*key, name))

    def _forget(self, key: Key) -> None:
        """Drop what is recorded about ``key`` and everything below it."""
        for recorded in (self.origins, self.removed):
            for known in [known for known in recorded if known[: len(key)] == key]:
                del recorded[known]

    def _fail(self, key: Key, problem: str) -> NoReturn:
        """Raise an error naming the file and the place in it."""
        msg = f"{self._file}: {'.'.join(key)}: {problem}"
        raise ConfigurationError(msg)
