"""OpenAI Codex profile: ``AGENTS.md``, ``agents/*.toml``, and ``config.toml``."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import ClassVar, Final, override

import tomlkit

from skillsinc.models import (
    BlockOutput,
    Customization,
    EntryOutput,
    FileOutput,
    JsonValue,
    Kind,
    LossPolicy,
    Rendering,
    Support,
)
from skillsinc.paths import Environment
from skillsinc.profiles.base import SERVER_OPTIONS, Profile
from skillsinc.profiles.hooks import CODEX, ConvertedHooks

INSTRUCTION_POLICY: Final = LossPolicy(
    carried=frozenset({"applyTo", "paths"}), ignored=frozenset({"name", "description"})
)
AGENT_POLICY: Final = LossPolicy(carried=frozenset({"name", "description"}))
AGENT_NAME_INVALID: Final = re.compile(r"[^a-z0-9]")
LINE_END: Final = re.compile(r"\r+\n")
PROJECT_AGENTS: Final = "../AGENTS.md"

# Library server fields Codex reads, per transport, and their Codex names
STDIO_FIELDS: Final = {"command": "command", "args": "args", "env": "env", "cwd": "cwd"}
HTTP_FIELDS: Final = {"url": "url", "headers": "http_headers"}
STDIO_TYPES: Final = frozenset({"stdio", "local"})
HTTP_TYPES: Final = frozenset({"http", "streamable-http", "streamable_http"})
SERVER_VARIABLE: Final = "${"
CODEX_TIMEOUTS: Final = {
    "startupTimeoutSec": "startup_timeout_sec",
    "toolTimeoutSec": "tool_timeout_sec",
}


class CodexProfile(Profile):
    """Codex home directory (``~/.codex``)."""

    name: ClassVar[str] = "codex"
    harness: ClassVar[str] = "Codex"
    also_reads: ClassVar[Mapping[str, frozenset[Kind]]] = {
        "agents": frozenset({Kind.SKILL}),
    }
    summary: ClassVar[str] = (
        "Codex: AGENTS.md block, agents/<name>.toml, config.toml mcp_servers,"
        " hooks.json"
    )
    outside: ClassVar[frozenset[str]] = frozenset({PROJECT_AGENTS})
    project_folder: ClassVar[str] = ".codex"
    support: ClassVar[Mapping[Kind, Support]] = {
        Kind.SKILL: Support.UNSUPPORTED,
        Kind.INSTRUCTION: Support.CONVERTED,
        Kind.AGENT: Support.CONVERTED,
        Kind.PROMPT: Support.UNSUPPORTED,
        Kind.MCP: Support.CONVERTED,
        Kind.HOOK: Support.CONVERTED,
        Kind.RESOURCE: Support.UNSUPPORTED,
        Kind.FILES: Support.UNSUPPORTED,
        Kind.PLUGIN: Support.UNSUPPORTED,
    }

    @override
    def user_path(self, environment: Environment) -> Path:
        """Return ``$CODEX_HOME`` or ``~/.codex``."""
        return environment.directory("CODEX_HOME", environment.home / ".codex")

    @override
    def render(self, item: Customization) -> Rendering:
        """Merge instructions and servers into shared files; write agent files."""
        converters: dict[Kind, Callable[[Customization], Rendering]] = {
            Kind.MCP: self.server,
            Kind.AGENT: self.custom_agent,
            Kind.HOOK: self.hooks,
            Kind.INSTRUCTION: self._instruction,
        }
        converter = converters.get(item.kind)
        if converter is not None:
            return converter(item)
        if item.kind is Kind.SKILL:
            return self.refuse_kind(
                item,
                "Codex reads skills from an agents destination"
                f" ({'~/.agents' if self.project is None else '.agents'})",
            )
        if item.kind is Kind.RESOURCE:
            return self.refuse_kind(
                item, "route resources to a claude or copilot destination"
            )
        if item.kind is Kind.PLUGIN:
            return self.refuse_kind(
                item,
                "Codex runs plugins only from its own cache, installed from a"
                ' marketplace; use "plugins": "expand"',
            )
        return self.refuse_kind(item)

    def _instruction(self, item: Customization) -> Rendering:
        """Add an instructions file to the managed block in ``AGENTS.md``."""
        # Path scoping becomes advisory text
        frontmatter = item.document.frontmatter
        losses = INSTRUCTION_POLICY.losses(frontmatter)
        body = item.document.body.strip()
        globs = self.apply_to(frontmatter)
        if not self.has_scope(frontmatter):
            losses.append(
                "has no applyTo, so Codex loads it in every session"
                " rather than on demand"
            )
        if globs is not None:
            scope = ", ".join(f"`{glob}`" for glob in globs)
            body = f"Applies when working with files matching {scope}.\n\n{body}"
            losses.append(
                "path scoping becomes advisory text; Codex loads it every session"
            )
        # A project's AGENTS.md sits at its root, beside .codex
        agents = "AGENTS.md" if self.project is None else PROJECT_AGENTS
        return Rendering(blocks=(BlockOutput(agents, body),), losses=tuple(losses))

    # Hooks (decision 0038)

    @staticmethod
    def hooks(item: Customization) -> Rendering:
        """Convert a Copilot hook file into ``hooks.json`` matcher groups per event.

        Codex reads the user's hooks from ``hooks.json`` beside ``config.toml``
        and a project's from ``.codex/hooks.json``, in Claude Code's shape.
        """
        if item.document.frontmatter.get("disableAllHooks") is True:
            return Rendering.refuse("sets disableAllHooks, so none of its hooks run")
        hooks = item.document.frontmatter.get("hooks")
        converted = ConvertedHooks.convert(
            hooks if isinstance(hooks, dict) else {}, CODEX
        )
        if not converted.events:
            return Rendering.refuse("has no hooks Codex can run")
        entries = tuple(
            EntryOutput("hooks.json", "hooks", event, groups, merge=True)
            for event, groups in sorted(converted.events.items())
        )
        return Rendering(entries=entries, losses=tuple(converted.losses))

    # Agents

    @classmethod
    def custom_agent(cls, item: Customization) -> Rendering:
        """Convert an agent into an ``agents/<name>.toml`` custom agent.

        Codex requires ``name``, ``description``, and ``developer_instructions``;
        names follow its lowercase snake_case examples, as ai-feature-sync did.
        """
        source = item.document.frontmatter
        description = source.get("description")
        if not isinstance(description, str) or not description.strip():
            return Rendering.refuse("Codex custom agents require a text description")
        # TOML readers fold a carriage return before a newline, so drop it first
        instructions = LINE_END.sub("\n", item.document.body).strip()
        if not instructions:
            return Rendering.refuse("Codex custom agents require instructions")
        name = AGENT_NAME_INVALID.sub("_", item.name.lower())
        document = tomlkit.document()
        document["name"] = name
        document["description"] = description.strip()
        document["developer_instructions"] = tomlkit.string(
            instructions, multiline="\n" in instructions
        )
        content = tomlkit.dumps(document).encode()
        losses = AGENT_POLICY.losses(source)
        losses.extend(cls.variable_losses(instructions))
        path = f"agents/{name}.toml"
        return Rendering(files=(FileOutput(path, content),), losses=tuple(losses))

    # MCP servers

    def server(self, item: Customization) -> Rendering:
        """Convert an MCP server into a ``[mcp_servers.<name>]`` table.

        Codex rejects unknown fields and fields of the other transport, so only
        fields it reads are written and every other field is reported as lost.
        ``enabled: false`` and the timeouts map to Codex keys; ``profiles.codex``
        is applied last, unchecked.
        """
        parts = self.server_parts(item, handled=SERVER_OPTIONS)
        if isinstance(parts, Rendering):
            return parts
        options = item.document.frontmatter
        server = parts.fields
        problem = self._transport(server)
        if problem is not None:
            return Rendering.refuse(problem)
        fields = STDIO_FIELDS if "command" in server else HTTP_FIELDS
        table: dict[str, JsonValue] = {}
        for name, target in fields.items():
            if name not in server:
                continue
            problem = self._invalid(name, server[name])
            if problem is not None:
                return Rendering.refuse(problem)
            table[target] = server[name]
        tools = server.get("tools")
        tools_carried = self._tools(tools, table)
        losses = self._server_losses(server, fields, tools_carried=tools_carried)
        problem = self._options(options, parts.overrides, table)
        if problem is not None:
            return Rendering.refuse(problem)
        entry = EntryOutput("config.toml", "mcp_servers", item.name, table)
        return Rendering(entries=(entry,), losses=tuple(losses))

    @override
    def library_server(self, entry: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """Return the library definition of a ``[mcp_servers.<name>]`` table.

        Codex keys map back to library fields (``http_headers`` to ``headers``,
        ``enabled_tools`` to ``tools``, the timeouts to their neutral options);
        any other key goes into ``profiles.codex``.
        """
        server: dict[str, JsonValue] = {
            "type": "stdio" if "command" in entry else "http"
        }
        consumed = {"enabled"}
        for name, target in (*STDIO_FIELDS.items(), *HTTP_FIELDS.items()):
            if target in entry:
                server[name] = entry[target]
                consumed.add(target)
        if entry.get("enabled") is False:
            server["enabled"] = False
        for option, key in CODEX_TIMEOUTS.items():
            if key in entry:
                server[option] = entry[key]
                consumed.add(key)
        if "enabled_tools" in entry:
            server["tools"] = entry["enabled_tools"]
            consumed.add("enabled_tools")
        extra = {key: value for key, value in entry.items() if key not in consumed}
        if extra:
            server["profiles"] = {self.name: extra}
        return server

    @staticmethod
    def _transport(server: Mapping[str, JsonValue]) -> str | None:
        """Return why Codex cannot run the server's transport, if it cannot."""
        transport = server.get("type")
        if transport is None:
            return None
        if not isinstance(transport, str):
            return "'type' must be a string for Codex"
        if transport == "sse":
            return "Codex supports stdio and streamable HTTP MCP servers, not SSE"
        types = STDIO_TYPES if "command" in server else HTTP_TYPES
        if transport not in types:
            return f"Codex has no MCP server type '{transport}'"
        return None

    @classmethod
    def _options(
        cls,
        options: Mapping[str, JsonValue],
        overrides: Mapping[str, JsonValue],
        table: dict[str, JsonValue],
    ) -> str | None:
        """Add ``enabled``, timeouts, and overrides; return why not, if refused."""
        if options.get("enabled") is False:
            table["enabled"] = False
        for option, key in CODEX_TIMEOUTS.items():
            if option in options:
                table[key] = options[option]
        if cls._has_null(dict(overrides)):
            return "profiles.codex has a null value, which TOML cannot hold"
        table.update(overrides)
        return None

    @classmethod
    def _has_null(cls, value: JsonValue) -> bool:
        """Return True if ``value`` is or contains a JSON null."""
        if value is None:
            return True
        if isinstance(value, dict):
            return any(cls._has_null(inner) for inner in value.values())
        if isinstance(value, list):
            return any(cls._has_null(inner) for inner in value)
        return False

    @staticmethod
    def _invalid(name: str, value: JsonValue) -> str | None:
        """Return why a carried field has a type Codex would reject, if it does."""
        if name in {"command", "cwd", "url"}:
            valid = isinstance(value, str)
            shape = "a string"
        elif name == "args":
            valid = isinstance(value, list) and all(isinstance(v, str) for v in value)
            shape = "a list of strings"
        else:
            valid = isinstance(value, dict) and all(
                isinstance(v, str) for v in value.values()
            )
            shape = "an object of strings"
        return None if valid else f"'{name}' must be {shape} for Codex"

    @staticmethod
    def _tools(tools: JsonValue, table: dict[str, JsonValue]) -> bool:
        """Carry a ``tools`` allow-list as ``enabled_tools``; return True if handled.

        ``["*"]`` (all tools) is Codex's default, so it needs no field.
        """
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            return False
        if "*" not in tools:
            table["enabled_tools"] = tools
        return True

    @staticmethod
    def _server_losses(
        server: dict[str, JsonValue], fields: Mapping[str, str], *, tools_carried: bool
    ) -> list[str]:
        """Report dropped fields and ``${...}`` expansion Codex does not perform."""
        known = set(fields) | {"type"} | ({"tools"} if tools_carried else set())
        losses: list[str] = []
        dropped = [name for name in server if name not in known]
        if dropped:
            losses.append(f"drops fields Codex does not read: {', '.join(dropped)}")
        expanded = [
            name
            for name in fields
            if name in server and SERVER_VARIABLE in json.dumps(server[name])
        ]
        if expanded:
            losses.append(
                f"Codex does not expand ${{...}} variables in {', '.join(expanded)}"
            )
        return losses
