"""Machine-local secret values that MCP server definitions refer to by name.

A library MCP server may write ``${secret:NAME}`` inside any string. SkillSinc
replaces each reference while reading the source, from this machine's secrets
file (``secrets.json`` beside the user configuration, or ``$SKILLSINC_SECRETS``)
and then from an environment variable called ``NAME``. The library therefore
holds only names, and each machine supplies its own values.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from skillsinc.conditions import variable
from skillsinc.entries import JsonDocument
from skillsinc.exceptions import SourceError
from skillsinc.jsonc import Jsonc
from skillsinc.models import Frontmatter, JsonValue
from skillsinc.paths import Environment

SECRETS_VARIABLE: Final = "SKILLSINC_SECRETS"
"""Environment variable naming the secrets file, overriding the default."""
SECRETS_FILE: Final = "secrets.json"
REFERENCE: Final = re.compile(r"\$\{secret:([^}]*)\}")
NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
STARTER: Final = (
    "// SkillSinc secrets for this machine (JSONC). Never commit this file.\n"
    "// MCP server definitions refer to each value as ${secret:NAME}.\n"
    "{}\n"
)


def valid_secret_name(name: str) -> bool:
    """Return True if ``name`` can be used in a ``${secret:NAME}`` reference."""
    return NAME.fullmatch(name) is not None


def reference(name: str) -> str:
    """Return the ``${secret:NAME}`` text that refers to ``name``."""
    return f"${{secret:{name}}}"


class SecretStore:
    """This machine's secret values, read once on first use."""

    def __init__(self, environment: Environment) -> None:
        self._environment = environment
        self._values: dict[str, str] | None = None
        self._problem: str | None = None

    @property
    def path(self) -> Path:
        """Return the secrets file this machine uses (it may not exist)."""
        configured = self._environment.variables.get(SECRETS_VARIABLE, "")
        if configured:
            return self._environment.expand(configured, self._environment.home)
        return self._environment.config_home / "skillsinc" / SECRETS_FILE

    @staticmethod
    def references(value: JsonValue | Frontmatter) -> list[str]:
        """Return every secret name ``value`` refers to, in order of appearance."""
        if isinstance(value, str):
            return [match[1] for match in REFERENCE.finditer(value)]
        if isinstance(value, list):
            return [name for nested in value for name in SecretStore.references(nested)]
        if isinstance(value, Mapping):
            return [
                name
                for nested in value.values()
                for name in SecretStore.references(nested)
            ]
        return []

    def resolve(self, value: JsonValue | Frontmatter, path: Path) -> JsonValue:
        """Return ``value`` with every ``${secret:NAME}`` replaced by its value.

        Raises:
            SourceError: If a reference names an invalid or unknown secret, or
                the secrets file cannot be read; the message never holds a value.
        """
        if isinstance(value, str):
            return REFERENCE.sub(lambda match: self.lookup(match[1], path), value)
        if isinstance(value, list):
            return [self.resolve(nested, path) for nested in value]
        if isinstance(value, Mapping):
            return {key: self.resolve(nested, path) for key, nested in value.items()}
        return value

    def lookup(self, name: str, path: Path) -> str:
        """Return the value of secret ``name``: the secrets file, then the environment.

        Raises:
            SourceError: If ``name`` is invalid or set nowhere, or the secrets
                file is not a JSONC object of strings.
        """
        if not valid_secret_name(name):
            msg = (
                f"{path}: '{reference(name)}' is not a valid secret reference;"
                " names use letters, digits, '_', '.', and '-'"
            )
            raise SourceError(msg)
        values = self._load()
        if name in values:
            return values[name]
        found = variable(self._environment, name)
        if found:
            return found
        if self._problem is not None:
            msg = f"{path}: secret '{name}' is unavailable: {self._problem}"
            raise SourceError(msg)
        msg = (
            f"{path}: secret '{name}' is not set on this machine; add it to"
            f" {self.path} or set the environment variable {name}"
        )
        raise SourceError(msg)

    def save(self, name: str, value: str) -> None:
        """Store ``value`` as secret ``name``, keeping the file's other text.

        A new file is created readable by its owner only.

        Raises:
            SourceError: If the existing file is not a JSONC object.
        """
        path = self.path
        text = path.read_text(encoding="utf-8-sig") if path.is_file() else STARTER
        try:
            updated = Jsonc.set_path(text, [name], value)
        except ValueError as err:
            msg = f"{path}: not a JSON object ({err}); fix it by hand"
            raise SourceError(msg) from err
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        path.write_text(updated, encoding="utf-8", newline="\n")
        self._values = None

    def _load(self) -> dict[str, str]:
        """Return the secrets file's values; a missing file holds none."""
        if self._values is not None:
            return self._values
        self._values = {}
        path = self.path
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return self._values
        except OSError as err:
            self._problem = f"cannot read {path} ({err.strerror or err})"
            return self._values
        try:
            plain = Jsonc.blank_trailing_commas(Jsonc.blank_comments(text))
            loaded = JsonDocument.load(plain.encode())
        except ValueError as err:
            self._problem = f"{path} is not a JSON object ({err})"
            return self._values
        strings = {
            key: value for key, value in loaded.items() if isinstance(value, str)
        }
        if len(strings) != len(loaded):
            self._problem = f"{path} must map each name to a string"
            return self._values
        self._values = strings
        return self._values
