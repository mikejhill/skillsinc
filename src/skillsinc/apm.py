"""Read APM package metadata: the ``apm.yml`` manifest, its MCP servers, and hooks.

APM (Agent Package Manager) packages follow the OpenAPM v0.1 working draft.
SkillSinc reads one package per source (``"format": "apm"``) and never runs
anything the manifest declares (decision 0030). This module holds the parts
that are specific to APM; ``SourceReader`` finds the primitives.
"""

from __future__ import annotations

import math
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import yaml

from skillsinc.config import mask
from skillsinc.exceptions import SourceError
from skillsinc.models import JsonValue
from skillsinc.profiles.hooks import OUTPUT_EVENTS

MANIFEST: Final = "apm.yml"
LOCKFILE: Final = "apm.lock.yaml"
# OpenAPM v0.1 top-level keys; others warn (``x-*`` vendor keys are silent)
MANIFEST_KEYS: Final = frozenset(
    {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "license",
        "targets",
        "target",
        "type",
        "scripts",
        "includes",
        "registries",
        "default_host",
        "dependencies",
        "devDependencies",
        "compilation",
        "policy",
        "marketplace",
        "replace",
        "marketplaces",
        "executables",
        "lifecycle",
    }
)
VENDOR_KEY: Final = re.compile(r"^x-[a-z][a-z0-9-]*$")
# semver.org's pattern: no leading zeros in numeric prerelease identifiers
IDENTIFIER: Final = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
SEMVER: Final = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    rf"(?:-{IDENTIFIER}(?:\.{IDENTIFIER})*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)

# MCP servers (OpenAPM v0.1 section 4.2)
TRANSPORTS: Final = {
    "stdio": "stdio",
    "http": "http",
    "streamable-http": "http",
    "sse": "sse",
}
# Modeled fields that are read or deliberately ignored, and adapter-owned
# names a passthrough key may not use
MODELED: Final = frozenset(
    {
        "name",
        "transport",
        "type",
        "command",
        "args",
        "env",
        "url",
        "headers",
        "tools",
        "version",
        "registry",
        "package",
        "enabled",
        "targets",
        "http_headers",
        "env_http_headers",
        "bearer_token_env_var",
        "environment",
        "id",
        "httpUrl",
        "serverUrl",
    }
)
# SkillSinc's own server options, which a passthrough key must not set
CONTROL: Final = frozenset({"profiles", "startupTimeoutSec", "toolTimeoutSec"})
SUBSTITUTED: Final = ("env", "headers", "args", "url", "command")
VARIABLE: Final = re.compile(
    r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}|<([A-Za-z_][A-Za-z0-9_]*)>"
)
SECRET: Final = re.compile(r"\$\{secret:[^}]*\}")
PLACEHOLDER: Final = re.compile(r"\$\{[^}]*\}?")

# Hooks: Claude Code's default command timeout, kept when converting
CLAUDE_TIMEOUT: Final = 600
HANDLER_FIELDS: Final = frozenset({"type", "command", "timeout"})
COMMAND_FIELDS: Final = ("bash", "command", "powershell", "exec", "args")
RELATIVE: Final = re.compile(r"(?:^|[\s\"'=(;&|])(\.{1,2}[\\/][^\s\"';&|)]*)")
WORD: Final = re.compile(r"[^\s\"';&|()<>]+")
PLUGIN_VARIABLE: Final = re.compile(
    r"\$(?:\{CLAUDE_PLUGIN_\w+\}|CLAUDE_PLUGIN_\w+|\{user_config\.[^}]*\})"
)


class ManifestLoader(yaml.SafeLoader):
    """YAML 1.2 core schema scalars.

    PyYAML follows YAML 1.1, which reads ``off`` as false, ``2026-12-03`` as
    a date, ``12:30`` as the number 750, and ``010`` as 8; an APM manifest
    means the first three as text and the last as 10.
    """

    def construct_core_int(self, node: yaml.ScalarNode) -> int:
        """Construct a YAML 1.2 integer: decimal, ``0o`` octal, or ``0x`` hex."""
        value = str(self.construct_scalar(node))
        if value.startswith("0o"):
            return int(value[2:], 8)
        if value.startswith("0x"):
            return int(value[2:], 16)
        return int(value, 10)

    def construct_core_float(self, node: yaml.ScalarNode) -> float:
        """Construct a YAML 1.2 float, including ``.inf`` and ``.nan``."""
        value = str(self.construct_scalar(node)).lower()
        return float(value.replace(".inf", "inf").replace(".nan", "nan"))


CORE_TAGS: Final = frozenset(
    {
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:timestamp",
    }
)
ManifestLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag not in CORE_TAGS]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"),
    list("-+0123456789"),
)
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(
        r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
    ),
    list("-+.0123456789"),
)
ManifestLoader.add_constructor(
    "tag:yaml.org,2002:int", ManifestLoader.construct_core_int
)
ManifestLoader.add_constructor(
    "tag:yaml.org,2002:float", ManifestLoader.construct_core_float
)


def _plain(value: object) -> bool:
    """Return True if ``value`` is made only of JSON types (finite numbers)."""
    if isinstance(value, dict):
        return all(isinstance(key, str) and _plain(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_plain(item) for item in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, str | int | bool)


@dataclass(frozen=True, slots=True)
class ApmManifest:
    """The parts of an ``apm.yml`` SkillSinc uses, plus what it ignores."""

    name: str
    version: str
    packages: tuple[str, ...] = ()
    """``dependencies.apm`` entries, which this release does not resolve."""
    servers: tuple[object, ...] = ()
    """``dependencies.mcp`` entries, as written."""
    notices: tuple[str, ...] = ()

    @property
    def declares_dependencies(self) -> bool:
        """Return True if the manifest lists APM packages or MCP servers."""
        return bool(self.packages or self.servers)

    @classmethod
    def load(cls, path: Path) -> ApmManifest:
        """Parse and check ``path``.

        Raises:
            SourceError: If the file is not a usable OpenAPM manifest.
        """
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as err:
            msg = f"{path}: the manifest is not UTF-8 ({err.reason})"
            raise SourceError(msg) from err
        data = cls._mapping(text, path)
        name, version = (cls._required(data, key, path) for key in ("name", "version"))
        notices: list[str] = []
        if not SEMVER.match(version):
            notices.append(f"{MANIFEST} version {version!r} is not a semantic version")
        unknown = sorted(
            str(key)
            for key in data
            if key not in MANIFEST_KEYS and not VENDOR_KEY.match(str(key))
        )
        if unknown:
            notices.append(f"{MANIFEST} has unknown key(s): {', '.join(unknown)}")
        dependencies = data.get("dependencies", {})
        if not isinstance(dependencies, dict):
            msg = f"{path}: dependencies must be a mapping"
            raise SourceError(msg)
        packages = tuple(
            cls._package(entry) for entry in cls._list(dependencies, "apm", path)
        )
        if packages:
            notices.append(
                f"{MANIFEST} depends on APM package(s) SkillSinc does not resolve:"
                f" {', '.join(packages)}; add each as its own source"
            )
        servers = tuple(cls._list(dependencies, "mcp", path))
        return cls(name, version, packages, servers, tuple(notices))

    # Internals

    @staticmethod
    def _mapping(text: str, path: Path) -> dict[str, object]:
        """Return the manifest's top-level mapping.

        Raises:
            SourceError: If the YAML is invalid, uses anchors or aliases,
                repeats a top-level key, or is not a mapping.
        """
        try:
            for token in yaml.scan(text):
                if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
                    line = token.start_mark.line + 1
                    msg = f"{path}:{line}: YAML anchors and aliases are not allowed"
                    raise SourceError(msg)
            node = yaml.compose(text)
            if not isinstance(node, yaml.MappingNode):
                msg = f"{path}: the manifest must be a YAML mapping"
                raise SourceError(msg)
            keys = [key.value for key, _ in node.value]
            repeated = sorted({key for key in keys if keys.count(key) > 1})
            if repeated:
                msg = f"{path}: top-level key(s) appear twice: {', '.join(repeated)}"
                raise SourceError(msg)
            loaded = yaml.load(text, Loader=ManifestLoader)  # noqa: S506 - safe subclass
        except (yaml.YAMLError, ValueError, TypeError, KeyError) as err:
            # Constructors raise these for a bad tagged scalar (!!int x, !!bool x)
            msg = f"{path}: invalid YAML ({err})"
            raise SourceError(msg) from err
        if not _plain(loaded):
            msg = f"{path}: the manifest may hold only text, numbers, lists, and maps"
            raise SourceError(msg)
        return {str(key): value for key, value in loaded.items()}

    @staticmethod
    def _required(data: Mapping[str, object], key: str, path: Path) -> str:
        """Return a required text field.

        Raises:
            SourceError: If the field is missing or not text.
        """
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            msg = f"{path}: '{key}' is required and must be a string (quote numbers)"
            raise SourceError(msg)
        return value

    @staticmethod
    def _list(dependencies: Mapping[str, object], key: str, path: Path) -> list[object]:
        """Return ``dependencies.<key>`` as a list.

        Raises:
            SourceError: If it is present but not a list, including a blank
                value, which would otherwise read as "no dependencies".
        """
        if key not in dependencies:
            return []
        value = dependencies[key]
        if not isinstance(value, list):
            msg = f"{path}: dependencies.{key} must be a list"
            raise SourceError(msg)
        items: list[object] = list(value)
        return items

    @staticmethod
    def _package(entry: object) -> str:
        """Describe one ``dependencies.apm`` entry, hiding URL credentials."""
        if isinstance(entry, str):
            return mask(entry)
        if isinstance(entry, dict):
            for key in ("git", "path", "id", "name"):
                if isinstance(entry.get(key), str):
                    return mask(str(entry[key]))
        return "an unnamed dependency"


@dataclass(frozen=True, slots=True)
class ApmServer:
    """One ``dependencies.mcp`` entry as a SkillSinc server definition.

    ``server`` is None when the entry is refused; ``refusal`` says why.
    """

    name: str
    server: dict[str, JsonValue] | None = None
    refusal: str | None = None
    losses: tuple[str, ...] = ()

    @classmethod
    def convert(cls, entry: object, path: Path, *, secrets: bool) -> ApmServer:
        """Map one entry onto the library MCP shape.

        ``${VAR}``, ``${env:VAR}``, and ``<VAR>`` become ``${secret:VAR}``
        when ``secrets`` is True, because OpenAPM forbids writing an
        unresolved placeholder as literal text.

        Raises:
            SourceError: If a self-defined entry breaks OpenAPM's rules.
        """
        if isinstance(entry, str):
            return cls(cls._short(entry), refusal=cls._registry(entry))
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            msg = f"{path}: each dependencies.mcp entry needs a 'name' string"
            raise SourceError(msg)
        written = {str(key): value for key, value in entry.items()}
        name = cls._short(str(written["name"]))
        if written.get("registry", True) is not False:
            return cls(name, refusal=cls._registry(str(written["name"])))
        server = cls._fields(name, written, path)
        extra = sorted(key for key in written if key not in MODELED | CONTROL)
        server.update((key, written[key]) for key in extra)
        reserved = sorted(key for key in written if key in CONTROL)
        losses = (
            (f"drops reserved server fields: {', '.join(reserved)}",)
            if reserved
            else ()
        )
        refusal = cls._placeholders(server, secrets=secrets)
        if refusal is not None:
            return cls(name, refusal=refusal)
        return cls(name, cls._substituted(server), losses=losses)

    @classmethod
    def variables(
        cls, server: dict[str, JsonValue], *, secrets: bool
    ) -> tuple[str | None, dict[str, JsonValue]]:
        """Apply APM's variable rules to a server from a package's plugin.

        Return a refusal, or the server with variables as secret references.
        A plugin variable is left alone for the plugin refusal to report.
        """
        texts = [text for key in SUBSTITUTED for text in _strings(server.get(key))]
        if any(PLUGIN_VARIABLE.search(text) for text in texts):
            return None, server
        refusal = cls._placeholders(server, secrets=secrets)
        if refusal is not None:
            return refusal, server
        return None, cls._substituted(server)

    @classmethod
    def label(cls, entry: object) -> str:
        """Return the item name an entry would get, for messages about it."""
        if isinstance(entry, str):
            return cls._short(entry)
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            return cls._short(str(entry["name"]))
        return "unnamed"

    # Internals

    @staticmethod
    def _short(name: str) -> str:
        """Return the key APM writes a server under: the last ``/`` segment."""
        return name.rstrip("/").rsplit("/", 1)[-1] or name

    @staticmethod
    def _registry(name: str) -> str:
        return (
            f"MCP server '{name}' comes from an MCP registry, which SkillSinc does"
            " not read; define it with registry: false or as a library server"
        )

    @staticmethod
    def _fields(
        name: str, written: Mapping[str, JsonValue], path: Path
    ) -> dict[str, JsonValue]:
        """Return the transport and launch fields of a self-defined server.

        Raises:
            SourceError: If the transport, command, or URL is missing or invalid.
        """
        where = f"{path}: MCP server '{name}'"
        transport = TRANSPORTS.get(str(written.get("transport")))
        if transport is None:
            msg = f"{where} needs transport stdio, http, streamable-http, or sse"
            raise SourceError(msg)
        server: dict[str, JsonValue] = {}
        if transport == "stdio":
            command = written.get("command")
            args = written.get("args")
            if not isinstance(command, str) or not command.strip():
                msg = f"{where}: transport stdio needs a 'command'"
                raise SourceError(msg)
            if args is not None and not isinstance(args, list):
                msg = f"{where}: 'args' must be a list for a self-defined server"
                raise SourceError(msg)
            if args is None and any(char.isspace() for char in command):
                msg = f"{where}: put arguments in 'args', not in 'command'"
                raise SourceError(msg)
            server["command"] = command
            if isinstance(args, list) and args:
                server["args"] = ApmServer._arguments(args, where)
            ApmServer._copy(server, written, "env", where)
        else:
            url = written.get("url")
            if not isinstance(url, str) or not url.strip():
                msg = f"{where}: transport {written['transport']} needs a 'url'"
                raise SourceError(msg)
            server.update({"type": transport, "url": url})
            ApmServer._copy(server, written, "headers", where)
        tools = written.get("tools")
        if "tools" in written and not (
            isinstance(tools, list) and all(isinstance(tool, str) for tool in tools)
        ):
            msg = f"{where}: 'tools' must be a list of tool names"
            raise SourceError(msg)
        if isinstance(tools, list) and tools != ["*"]:
            server["tools"] = tools
        return server

    @staticmethod
    def _arguments(args: list[JsonValue], where: str) -> list[JsonValue]:
        """Return command-line arguments as text; numbers are written out.

        Raises:
            SourceError: If an argument is not text or a number.
        """
        words: list[JsonValue] = []
        for arg in args:
            if isinstance(arg, bool) or not isinstance(arg, str | int | float):
                msg = f"{where}: each of 'args' must be text or a number"
                raise SourceError(msg)
            words.append(arg if isinstance(arg, str) else str(arg))
        return words

    @staticmethod
    def _copy(
        server: dict[str, JsonValue],
        written: Mapping[str, JsonValue],
        key: str,
        where: str,
    ) -> None:
        """Copy an ``env`` or ``headers`` map of strings, if present.

        Raises:
            SourceError: If it is not a map of strings.
        """
        value = written.get(key)
        if value is None:
            return
        if not isinstance(value, dict) or not all(
            isinstance(item, str) for item in value.values()
        ):
            msg = f"{where}: '{key}' must map names to strings"
            raise SourceError(msg)
        if value:
            server[key] = value

    @classmethod
    def _placeholders(
        cls, server: Mapping[str, JsonValue], *, secrets: bool
    ) -> str | None:
        """Return why the server's placeholders cannot be resolved, if they cannot."""
        texts = [text for key in SUBSTITUTED for text in _strings(server.get(key))]
        variables = sorted(
            {
                match.group(1) or match.group(2)
                for text in texts
                for match in VARIABLE.finditer(SECRET.sub("", text))
            }
        )
        leftover = sorted(
            {
                match.group(0)
                for text in texts
                for match in PLACEHOLDER.finditer(
                    VARIABLE.sub("", SECRET.sub("", text))
                )
            }
        )
        if leftover:
            return (
                f"uses {', '.join(leftover)}, which SkillSinc cannot resolve;"
                " use ${VAR} or ${env:VAR}"
            )
        if variables and not secrets:
            return (
                f"uses variable(s) {', '.join(variables)}; set this source's"
                " secrets to true to read them from this machine's secrets"
            )
        return None

    @staticmethod
    def _substituted(server: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Rewrite variable references as ``${secret:NAME}``."""

        def replace(value: JsonValue) -> JsonValue:
            # Launch fields hold only text, lists of text, and maps of text
            if isinstance(value, list):
                return [replace(item) for item in value]
            if isinstance(value, dict):
                return {key: replace(item) for key, item in value.items()}
            return (
                VARIABLE.sub(
                    lambda match: f"${{secret:{match.group(1) or match.group(2)}}}",
                    value,
                )
                if isinstance(value, str)
                else value
            )

        return {
            key: replace(value) if key in SUBSTITUTED else value
            for key, value in server.items()
        }


@dataclass(slots=True)
class ApmHooks:
    """An APM hook file as a Copilot CLI hook file (SkillSinc's library format).

    APM writes hook files in Claude Code's shape (matcher groups of handlers)
    and also accepts Copilot's ``"version": 1`` files. A Copilot file is kept
    as written; a Claude file becomes one flat entry per command handler,
    under the same event name, so the Claude profile converts it back.
    """

    hooks: dict[str, JsonValue] = field(default_factory=dict)
    losses: list[str] = field(default_factory=list)
    converted: bool = False
    disabled: bool = False
    """The file sets ``disableAllHooks``, so none of its hooks may run."""

    @classmethod
    def convert(cls, value: Mapping[str, JsonValue], path: Path) -> ApmHooks:
        """Return the library form of one hook file.

        Raises:
            SourceError: If the file is neither shape.
        """
        events = value.get("hooks")
        disabled = value.get("disableAllHooks") is True
        if value.get("version") == 1 and not isinstance(value.get("version"), bool):
            return cls(dict(value), disabled=disabled)
        if not isinstance(events, dict):
            msg = f'{path}: a hook file needs a "hooks" object'
            raise SourceError(msg)
        result = cls(converted=True, disabled=disabled)
        dropped = sorted(
            key for key in value if key not in {"hooks", "disableAllHooks"}
        )
        found: dict[str, set[str]] = {"strings": set(), "types": set(), "fields": set()}
        converted: dict[str, JsonValue] = {}
        for event, groups in events.items():
            if not isinstance(groups, list):
                msg = f"{path}: hook event '{event}' must be an array"
                raise SourceError(msg)
            converted[event] = cls._event(event, groups, found, path)
        result.hooks = {"version": 1, "hooks": converted}
        protocol = sorted(
            event
            for event, entries in converted.items()
            if isinstance(entries, list) and entries and event in OUTPUT_EVENTS
        )
        if protocol:
            found["output"] = set(protocol)
        messages = {
            "strings": "drops bare-string hook entries for",
            "types": "drops hooks that are not commands for",
            "fields": "drops hook handler fields",
            "output": (
                "scripts written for Claude Code answer in its output JSON, which"
                " Copilot CLI reads differently, for"
            ),
        }
        result.losses = [
            f"{messages[key]}: {', '.join(sorted(names))}"
            for key, names in found.items()
            if names
        ]
        if dropped:
            result.losses.append(f"drops hook file keys: {', '.join(dropped)}")
        return result

    @property
    def empty(self) -> bool:
        """Return True if no event has an entry left."""
        events = self.hooks.get("hooks")
        return not isinstance(events, dict) or not any(
            isinstance(entries, list) and entries for entries in events.values()
        )

    def refusal(self, roots: Sequence[Path] = ()) -> str | None:
        """Return why the hooks cannot run outside their package, if they cannot.

        SkillSinc does not copy hook scripts, so a command that runs a file by
        a path relative to the package, or by a plugin variable, would fail.
        A word naming a file that exists under one of ``roots`` (the hook
        file's folder and the package) counts too, with or without ``./``.
        """
        if self.disabled:
            return "sets disableAllHooks, so none of its hooks run"
        commands = [
            text
            for entries in _values(self.hooks.get("hooks"))
            if isinstance(entries, list)
            for entry in entries
            if isinstance(entry, dict)
            for key in COMMAND_FIELDS
            for text in _strings(entry.get(key))
        ]
        found = package_files(commands, roots)
        if not found:
            return None
        return (
            f"runs {', '.join(found)} from inside its package; SkillSinc does not"
            " copy hook scripts"
        )

    # Internals

    @staticmethod
    def _event(
        event: str,
        groups: Sequence[JsonValue],
        found: dict[str, set[str]],
        path: Path,
    ) -> list[JsonValue]:
        """Flatten one event's matcher groups into Copilot entries.

        Raises:
            SourceError: If a group is not an object with a ``hooks`` array.
        """
        entries: list[JsonValue] = []
        for group in groups:
            if isinstance(group, str):
                found["strings"].add(event)
                continue
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(group, dict) or not isinstance(handlers, list):
                msg = (
                    f"{path}: hook event '{event}' must hold matcher groups,"
                    ' each with a "hooks" array'
                )
                raise SourceError(msg)
            matcher = group.get("matcher")
            if "matcher" in group and not isinstance(matcher, str):
                # Dropping it would widen the hook to every tool
                msg = f"{path}: hook event '{event}' has a matcher that is not text"
                raise SourceError(msg)
            for handler in handlers:
                entry = ApmHooks._entry(event, handler, found)
                if entry is None:
                    continue
                if isinstance(matcher, str) and matcher:
                    entry["matcher"] = matcher
                entries.append(entry)
        return entries

    @staticmethod
    def _entry(
        event: str, handler: JsonValue, found: dict[str, set[str]]
    ) -> dict[str, JsonValue] | None:
        """Return the Copilot entry for one Claude handler, or None if it has none."""
        if isinstance(handler, str):
            found["strings"].add(event)
            return None
        command = handler.get("command") if isinstance(handler, dict) else None
        if (
            not isinstance(handler, dict)
            or handler.get("type", "command") != "command"
            or not isinstance(command, str)
            or not command
        ):
            found["types"].add(event)
            return None
        found["fields"].update(key for key in handler if key not in HANDLER_FIELDS)
        timeout = handler.get("timeout", CLAUDE_TIMEOUT)
        return {"type": "command", "command": command, "timeoutSec": timeout}


def _strings(value: JsonValue) -> list[str]:
    """Return every string inside ``value``."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    return []


def _values(value: JsonValue) -> list[JsonValue]:
    """Return the values of a JSON object, or nothing for anything else."""
    return list(value.values()) if isinstance(value, dict) else []


def package_files(texts: Sequence[str], roots: Sequence[Path]) -> list[str]:
    """Return the package files or plugin variables commands in ``texts`` use.

    A ``./`` or ``../`` path or a plugin variable always counts. Any other
    word, split as a shell would (quotes kept together) and also taken
    whole, counts when it names a file under one of ``roots``.
    """
    found = {match.group(1) for text in texts for match in RELATIVE.finditer(text)}
    found |= {
        match.group(0) for text in texts for match in PLUGIN_VARIABLE.finditer(text)
    }
    for text in texts:
        try:
            words = shlex.split(text)
        except ValueError:
            words = []
        found |= {
            word
            for word in {text, *words, *WORD.findall(text)}
            if _packaged(word, roots)
        }
    return sorted(found)


def _packaged(word: str, roots: Sequence[Path]) -> bool:
    """Return True if ``word`` names a file inside one of ``roots``."""
    if not word or word.startswith(("-", "$", "~")) or "://" in word:
        return False
    relative = Path(word)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        return False
    return any((root / relative).is_file() for root in roots)
