"""``skillsinc mcp import``: copy a harness's MCP server into a source library."""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TextIO, cast

from skillsinc.config import Config, ConfigLoader, DestinationConfig, SourceConfig
from skillsinc.entries import EntryFile, JsonDocument
from skillsinc.exceptions import AppError, ConfigurationError, SourceError
from skillsinc.models import Customization, Document, JsonValue, Kind, valid_name
from skillsinc.paths import Environment, destination_file
from skillsinc.profiles.base import Profile
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.secrets import (
    PROJECT_REFUSAL,
    SECRETS_VARIABLE,
    SecretStore,
    reference,
    valid_secret_name,
)
from skillsinc.settings import McpImportSettings
from skillsinc.sources import SourceReader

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
        extracted = self._extract_all(server, name, settings.secrets)
        source = self._source(config, settings.source)
        target = self._target(source, name)
        try:
            SourceReader.check_server(server, target)
        except SourceError as err:
            raise McpImportError(str(err)) from err
        if target.exists() and not settings.force:
            msg = f"{target} already exists; pass --force to replace it"
            raise McpImportError(msg)
        content = JsonDocument.dump(server)
        store = SecretStore(self._environment)
        if extracted:
            self._check_eligible(config, source, store, extracted)
        chosen = self._chosen(store, extracted, force=settings.force)
        if settings.dry_run:
            out.write(f"Would write {target}:\n")
            out.write(content.decode())
            out.writelines(
                f"Would store {item.field} as secret '{item.name}' in {store.path}\n"
                for item in extracted
            )
            return 0
        target.parent.mkdir(parents=True, exist_ok=True)
        if chosen:
            try:
                store.save_all(chosen, replace=settings.force)
            except AppError as err:
                raise McpImportError(str(err)) from err
        self._write(target, content)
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
        if root.is_symlink() or root.is_junction():
            msg = f"{root} is a link or junction; not writing through it"
            raise McpImportError(msg)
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
    def _chosen(
        store: SecretStore, extracted: list[Extracted], *, force: bool
    ) -> dict[str, str]:
        """Return the secrets to store, refusing two values for one name.

        A stored name with a different value is refused here for a clear
        message, and again under the store's lock when saving.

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
        return chosen

    @staticmethod
    def _check_eligible(
        config: Config,
        source: SourceConfig,
        store: SecretStore,
        extracted: list[Extracted],
    ) -> None:
        """Refuse ``--secret`` where the next sync could not resolve the reference.

        Also refuses a secrets file inside any configured library, where the
        values would sit beside definitions meant to be committed.

        Raises:
            McpImportError: If the reference or the store location is refused.
        """
        problem = None
        if config.project is not None:
            problem = PROJECT_REFUSAL
        elif not source.secrets:
            problem = f"source '{source.name}' has secrets turned off"
        elif any(item.field.split(".")[0] == "type" for item in extracted):
            problem = "'type' cannot hold a secret reference"
        store_path = store.path.resolve()
        for other in config.sources.values():
            if store_path.is_relative_to(other.path.resolve()):
                problem = (
                    f"the secrets file {store.path} is inside source '{other.name}';"
                    f" move it with ${SECRETS_VARIABLE}"
                )
        if problem is not None:
            msg = f"--secret: {problem}"
            raise McpImportError(msg)

    @staticmethod
    def _write(target: Path, content: bytes) -> None:
        """Replace ``target`` atomically, never writing into an existing inode."""
        descriptor, name = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
            temporary.replace(target)
        except OSError as err:
            with contextlib.suppress(OSError):
                temporary.unlink()
            msg = f"cannot write {target} ({err.strerror or err})"
            raise McpImportError(msg) from err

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
            ConfigurationError: If it is missing, ambiguous, a Git remote, or an
                APM package.
        """
        local = {
            key: value
            for key, value in config.sources.items()
            if not value.remote and value.format == "library"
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
        if source.format != "library":
            msg = (
                f"source '{name}' is an APM package, which reads servers from"
                " apm.yml; import into a library source instead"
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

    def _project_scoped(
        self, raw: bytes, container: str, name: str
    ) -> tuple[JsonValue, str | None]:
        """Find ``name`` among Claude Code's per-project servers in ``~/.claude.json``.

        Claude Code keeps servers added with ``--scope local`` under
        ``projects.<folder>.mcpServers``. When several folders define it, the
        one that is the working directory is used.

        Raises:
            McpImportError: If several folders define it and none is the
                working directory.
        """
        try:
            document = JsonDocument.load(raw)
        except (UnicodeDecodeError, ValueError):
            return None, None
        projects = document.get("projects")
        if not isinstance(projects, dict):
            return None, None
        found: dict[str, JsonValue] = {}
        for folder, settings in sorted(projects.items()):
            servers = settings.get(container) if isinstance(settings, dict) else None
            if isinstance(servers, dict) and name in servers:
                found[folder] = servers[name]
        if len(found) > 1:
            here = self._folder_key(str(self._environment.working_directory))
            matches = [folder for folder in found if self._folder_key(folder) == here]
            if not matches:
                msg = (
                    f"Claude Code projects {', '.join(found)} each define '{name}';"
                    " run the import from the project folder you mean"
                )
                raise McpImportError(msg)
            found = {matches[0]: found[matches[0]]}
        return next(((value, folder) for folder, value in found.items()), (None, None))

    def _folder_key(self, folder: str) -> str:
        """Return ``folder`` comparable to another spelling of the same path."""
        key = folder.replace("\\", "/").rstrip("/")
        return key.casefold() if self._environment.platform == "win32" else key

    @classmethod
    def _extract_all(
        cls, server: dict[str, JsonValue], name: str, specs: tuple[str, ...]
    ) -> list[Extracted]:
        """Extract each ``--secret`` field once.

        Raises:
            ConfigurationError: If one field is named twice.
        """
        fields = [spec.partition("=")[0] for spec in specs]
        repeated = sorted({field for field in fields if fields.count(field) > 1})
        if repeated:
            msg = f"--secret names {', '.join(repeated)} more than once"
            raise ConfigurationError(msg)
        return [cls._extract(server, name, spec) for spec in specs]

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
