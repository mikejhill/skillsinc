"""Harness-neutral profiles: the shared ``~/.agents`` skills home and plain copies."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, override

from skillsinc.models import Customization, Kind, Rendering, Support
from skillsinc.paths import Environment
from skillsinc.profiles.base import Profile


class AgentsProfile(Profile):
    """Shared Agent Skills home (``~/.agents``) read by Codex, Copilot, and others."""

    name: ClassVar[str] = "agents"
    summary: ClassVar[str] = "Shared Agent Skills home: skills/"
    project_folder: ClassVar[str] = ".agents"
    support: ClassVar[Mapping[Kind, Support]] = {
        Kind.SKILL: Support.EXACT,
        Kind.INSTRUCTION: Support.UNSUPPORTED,
        Kind.AGENT: Support.UNSUPPORTED,
        Kind.PROMPT: Support.UNSUPPORTED,
        Kind.MCP: Support.UNSUPPORTED,
        Kind.HOOK: Support.UNSUPPORTED,
        Kind.RESOURCE: Support.UNSUPPORTED,
        Kind.FILES: Support.UNSUPPORTED,
        Kind.PLUGIN: Support.UNSUPPORTED,
    }

    @override
    def user_path(self, environment: Environment) -> Path:
        """Return ``~/.agents``."""
        return environment.home / ".agents"

    @override
    def render(self, item: Customization) -> Rendering:
        """Copy skills; refuse every other kind."""
        if item.kind is Kind.SKILL:
            return self.copy_skill(item)
        return self.refuse_kind(item)


class GenericProfile(Profile):
    """Any directory: copies the library layout verbatim, with no conversion."""

    name: ClassVar[str] = "generic"
    summary: ClassVar[str] = "Verbatim copy of the library layout (path required)"
    support: ClassVar[Mapping[Kind, Support]] = dict.fromkeys(Kind, Support.EXACT)

    @override
    def user_path(self, environment: Environment) -> None:
        """Return None: a generic destination always needs an explicit path."""
        return

    @override
    def render(self, item: Customization) -> Rendering:
        """Copy ``item`` to ``<kind>/`` under its original file name."""
        if item.kind is Kind.SKILL:
            return self.copy_skill(item)
        if item.kind is Kind.FILES:
            return self.copy_files(item, Kind.FILES.value)
        if item.kind is Kind.PLUGIN:
            return self.copy_plugin(item, Kind.PLUGIN.value)
        return self.copy_file(item, f"{item.kind}/{item.file_name}")


class FilesProfile(Profile):
    """Any directory: places each ``files`` item at ``<path>/<name>``, byte for byte.

    It knows no harness, so it holds only what is copied without conversion:
    ``files`` items (folders of context, templates, or snippets that another
    tool reads from a fixed place) and copied plugins. Unlike ``generic`` it adds
    no kind folder.
    """

    name: ClassVar[str] = "files"
    summary: ClassVar[str] = (
        "files items and copied plugins at <path>/<name> (path required)"
    )
    support: ClassVar[Mapping[Kind, Support]] = {
        kind: (
            Support.EXACT if kind in {Kind.FILES, Kind.PLUGIN} else Support.UNSUPPORTED
        )
        for kind in Kind
    }

    @override
    def user_path(self, environment: Environment) -> None:
        """Return None: a files destination always needs an explicit path."""
        return

    @override
    def render(self, item: Customization) -> Rendering:
        """Copy a ``files`` item or a plugin; refuse every other kind."""
        if item.kind is Kind.FILES:
            return self.copy_files(item)
        if item.kind is Kind.PLUGIN:
            return self.copy_plugin(item)
        return Rendering.refuse(
            "a files destination holds only files items and copied plugins,"
            f" not {item.kind}"
        )
