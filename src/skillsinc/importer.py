"""``skillsinc mcp import``: copy a harness's MCP server into a source library."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TextIO, cast

from skillsinc.config import Config, ConfigLoader, DestinationConfig, SourceConfig
from skillsinc.entries import EntryFile, JsonDocument
from skillsinc.exceptions import AppError, ConfigurationError
from skillsinc.models import Customization, Document, JsonValue, Kind, valid_name
from skillsinc.paths import Environment, destination_file
from skillsinc.profiles.base import Profile
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.secrets import SecretStore, reference, valid_secret_name
from skillsinc.settings import McpImportSettings

PROBE: Final = {"command": "probe"}
"""A minimal server rendered only to learn where a profile keeps servers."""
SECRET_NAME_INVALID: Final = re.compile(r"[^A-Za-z0-9]+")


class McpImportError(AppError):
    """The server cannot be imported as asked."""


@dataclass(frozen=True, slots=True)
class Extracted:
    """One field moved out of the definition into the secrets file."""

    field: str
    name: str
    value: str


class McpImporter:
    """Read one server from a destination and write it as ``mcp/<name>.json``."""

    def __init__(self, profiles: ProfileRegistry, environment: Environment) -> None:
        self._profiles = profiles
        self._environment = environment

    def run(self, settings: McpImportSettings, out: TextIO) -> int:
        """Import the server; print what was written and what to do next."""
        config = ConfigLoader(self._profiles, self._environment).load(
            settings.config_path
        )
        destination = self._destination(config, settings.destination)
        profile = self._profiles.scoped(config.project).get(destination.profile)
        name = settings.rename or settings.name
        for given in {settings.name, name}:
            if not valid_name(given):
                msg = f"'{given}' is not a valid item name"
                raise ConfigurationError(msg)
        found, where = self._read(profile, destination, settings.name)
        server = profile.library_server(found)
        extracted = [self._extract(server, name, spec) for spec in settings.secrets]
        source = self._source(config, settings.source)
        target = self._target(source, name)
        if target.exists() and not settings.force:
            msg = f"{target} already exists; pass --force to replace it"
            raise McpImportError(msg)
        content = JsonDocument.dump(server)
        store = SecretStore(self._environment)
        self._check_secrets(store, extracted, force=settings.force)
        if settings.dry_run:
            out.write(f"Would write {target}:\n")
            out.write(content.decode())
            out.writelines(
                f"Would store {item.field} as secret '{item.name}' in {store.path}\n"
                for item in extracted
            )
            return 0
        for item in extracted:
            store.save(item.name, item.value)
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(content)
        out.write(f"Imported '{settings.name}' from {where}\n")
        out.write(f"Wrote {target}\n")
        out.writelines(
            f"Stored {item.field} as secret '{item.name}' in {store.path}\n"
            for item in extracted
        )
        out.write(
            f"Next: route mcp/{name} from source '{source.name}' to the destinations"
            " that should have it, then run `skillsinc plan` and"
            f" `skillsinc sync --adopt -d {destination.name}`, which takes over the"
            " existing entry.\n"
        )
        if not extracted:
            out.write(
                "Values were copied as written. Before committing the library, move"
                " any token or private URL into the secrets file with --secret.\n"
            )
        return 0

    @staticmethod
    def _target(source: SourceConfig, name: str) -> Path:
        """Return ``mcp/<name>.json`` in ``source``, refusing to leave its root.

        The library root must exist: creating it could make a library on an
        unmounted drive look empty, and the next sync would delete its output.
        No folder on the way may be a link or junction, and the kind folder
        must stay inside the root.

        Raises:
            McpImportError: If the target is outside the library or the root
                is missing.
        """
        root = source.path
        if not root.is_dir():
            msg = (
                f"source '{source.name}': directory not found: {root}; not creating it"
            )
            raise McpImportError(msg)
        target = library_target(source, name)
        relative = Path(source.layout[Kind.MCP])
        if relative.anchor or any(
            part == ".." or ":" in part for part in relative.parts
        ):
            msg = f"source '{source.name}': layout.mcp must stay inside the library"
            raise McpImportError(msg)
        current = root
        for part in (*relative.parts, target.name):
            current /= part
            if current.is_symlink() or current.is_junction():
                msg = f"{current} is a link or junction; not writing through it"
                raise McpImportError(msg)
        if target.parent.exists() and not target.parent.is_dir():
            msg = f"{target.parent} is not a directory"
            raise McpImportError(msg)
        return target

    @staticmethod
    def _check_secrets(
        store: SecretStore, extracted: list[Extracted], *, force: bool
    ) -> None:
        """Refuse two values for one secret name, or replacing a stored value.

        Raises:
            McpImportError: If a name would get two values, or (without
                ``force``) a different value than the secrets file holds.
        """
        chosen: dict[str, str] = {}
        for item in extracted:
            if chosen.setdefault(item.name, item.value) != item.value:
                msg = (
                    f"--secret: two fields would be stored as '{item.name}';"
                    " name them apart with FIELD=NAME"
                )
                raise McpImportError(msg)
        try:
            stored = {name: store.stored(name) for name in chosen}
        except AppError as err:
            raise McpImportError(str(err)) from err
        for name, value in chosen.items():
            if stored[name] not in {None, value} and not force:
                msg = (
                    f"secret '{name}' already holds a different value in"
                    f" {store.path}; choose another name with FIELD=NAME, or pass"
                    " --force to replace it"
                )
                raise McpImportError(msg)

    @staticmethod
    def _destination(config: Config, name: str) -> DestinationConfig:
        """Return the named destination.

        Raises:
            ConfigurationError: If the configuration has no such destination.
        """
        destination = config.destinations.get(name)
        if destination is None:
            known = ", ".join(sorted(config.destinations)) or "none"
            msg = f"no destination named '{name}' (configured: {known})"
            raise ConfigurationError(msg)
        return destination

    @staticmethod
    def _source(config: Config, name: str | None) -> SourceConfig:
        """Return the local source to write into.

        Raises:
            ConfigurationError: If it is missing, ambiguous, or a Git remote.
        """
        local = {
            key: value for key, value in config.sources.items() if not value.remote
        }
        if name is None:
            if len(local) != 1:
                known = ", ".join(sorted(local)) or "none"
                msg = f"choose a source with --into (local sources: {known})"
                raise ConfigurationError(msg)
            return next(iter(local.values()))
        source = config.sources.get(name)
        if source is None:
            known = ", ".join(sorted(config.sources)) or "none"
            msg = f"no source named '{name}' (configured: {known})"
            raise ConfigurationError(msg)
        if source.remote is not None:
            msg = (
                f"source '{name}' is a Git remote, read from a cache; import into a"
                " local source and push it yourself"
            )
            raise ConfigurationError(msg)
        return source

    def _read(
        self, profile: Profile, destination: DestinationConfig, name: str
    ) -> tuple[Mapping[str, JsonValue], str]:
        """Return the server named ``name`` and a description of where it was.

        Raises:
            McpImportError: If the file or the server is missing or unreadable.
        """
        probe = Customization(
            Kind.MCP, name, "import", Document(PROBE, "", b""), f"{name}.json"
        )
        rendering = profile.render(probe)
        if not rendering.entries:
            msg = f"the {profile.name} profile does not hold MCP servers"
            raise ConfigurationError(msg)
        entry = rendering.entries[0]
        located = profile.locate(entry.path, destination.path, self._environment)
        path = destination_file(destination.path, located)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            msg = f"{path} does not exist, so it has no server '{name}'"
            raise McpImportError(msg) from None
        except OSError as err:
            msg = f"cannot read {path} ({err.strerror or err})"
            raise McpImportError(msg) from err
        try:
            value = EntryFile.open(located, raw).value(entry.container, name)
        except AppError as err:
            msg = f"{path} {err}"
            raise McpImportError(msg) from err
        if value is None:
            value, scope = self._project_scoped(raw, entry.container, name)
            if value is None:
                msg = f"{path} has no server '{name}' in '{entry.container}'"
                raise McpImportError(msg)
            where = f"{path} (servers of project {scope})"
        else:
            where = f"{path}"
        if not isinstance(value, dict):
            msg = f"{path}: server '{name}' is not an object"
            raise McpImportError(msg)
        return value, where

    @staticmethod
    def _project_scoped(
        raw: bytes, container: str, name: str
    ) -> tuple[JsonValue, str | None]:
        """Find ``name`` among Claude Code's per-project servers in ``~/.claude.json``.

        Claude Code keeps servers added with ``--scope local`` under
        ``projects.<folder>.mcpServers``. The first folder that has the server
        is used.
        """
        try:
            document = JsonDocument.load(raw)
        except (UnicodeDecodeError, ValueError):
            return None, None
        projects = document.get("projects")
        if not isinstance(projects, dict):
            return None, None
        for folder, settings in sorted(projects.items()):
            servers = settings.get(container) if isinstance(settings, dict) else None
            if isinstance(servers, dict) and name in servers:
                return servers[name], folder
        return None, None

    @staticmethod
    def _extract(server: dict[str, JsonValue], name: str, spec: str) -> Extracted:
        """Move the string at field path ``spec`` into a secret reference.

        ``spec`` is ``FIELD`` or ``FIELD=SECRET``; ``FIELD`` is a dotted path
        such as ``url``, ``env.API_KEY``, ``headers.Authorization``, or
        ``args.2``. Without ``=SECRET`` the name is derived from the server and
        field, such as ``HOME_ASSISTANT_URL``.

        Raises:
            ConfigurationError: If the field is missing or not a string, or the
                secret name is invalid.
        """
        field, separator, secret = spec.partition("=")
        if not separator:
            secret = SECRET_NAME_INVALID.sub("_", f"{name}_{field}").strip("_").upper()
        if not valid_secret_name(secret):
            msg = f"--secret {spec}: '{secret}' is not a valid secret name"
            raise ConfigurationError(msg)
        parts = field.split(".")
        holder: JsonValue = server
        for part in parts[:-1]:
            holder = McpImporter._child(holder, part)
        last = parts[-1]
        value = McpImporter._child(holder, last) if holder is not None else None
        if not isinstance(value, str):
            msg = f"--secret {spec}: the server has no text field '{field}'"
            raise ConfigurationError(msg)
        if isinstance(holder, list):
            holder[int(last)] = reference(secret)
        else:
            cast("dict[str, JsonValue]", holder)[last] = reference(secret)
        return Extracted(field, secret, value)

    @staticmethod
    def _child(holder: JsonValue, part: str) -> JsonValue:
        """Return ``holder[part]`` for an object key or list index, else None."""
        if isinstance(holder, dict):
            return holder.get(part)
        if isinstance(holder, list) and part.isdigit() and int(part) < len(holder):
            return holder[int(part)]
        return None


def library_target(source: SourceConfig, name: str) -> Path:
    """Return where ``mcp/<name>.json`` lives in ``source``."""
    return source.path / source.layout[Kind.MCP] / f"{name}.json"
