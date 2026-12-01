"""Machine-local secret values that MCP server definitions refer to by name.

A library MCP server may write ``${secret:NAME}`` inside any string. SkillSinc
replaces each reference while reading the source, from this machine's secrets
file (``secrets.json`` beside the user configuration, or ``$SKILLSINC_SECRETS``)
and then from the environment variable ``SKILLSINC_SECRET_<NAME>``. The library
therefore holds only names, and each machine supplies its own values.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

from skillsinc.conditions import variable
from skillsinc.entries import JsonDocument
from skillsinc.exceptions import SourceError
from skillsinc.jsonc import Jsonc
from skillsinc.lock import StateLock
from skillsinc.models import Frontmatter, JsonValue
from skillsinc.paths import Environment
from skillsinc.process import ChildWindows

SECRETS_VARIABLE: Final = "SKILLSINC_SECRETS"
"""Environment variable naming the secrets file, overriding the default."""
SECRETS_FILE: Final = "secrets.json"
REFERENCE: Final = re.compile(r"\$\{secret:([^}]*)\}")
NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
VARIABLE_PREFIX: Final = "SKILLSINC_SECRET_"
"""Prefix of the environment variable that can supply a secret."""
VARIABLE_INVALID: Final = re.compile(r"[^A-Za-z0-9_]")
PROJECT_REFUSAL: Final = (
    "secret references are not resolved for a project configuration, because"
    " its harness files (.mcp.json, .vscode/mcp.json) are usually committed"
)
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


def secret_variable(name: str) -> str:
    """Return the environment variable that can supply secret ``name``."""
    return VARIABLE_PREFIX + VARIABLE_INVALID.sub("_", name).upper()


def restrict_to_owner(path: Path) -> None:  # pragma: no cover - needs Windows
    """Limit ``path`` to its owner: mode 0600, or an owner-only ACL on Windows.

    Raises:
        OSError: If Windows refuses the new access control list.
    """
    if sys.platform != "win32":
        path.chmod(0o600)
        return
    result = subprocess.run(  # noqa: S603 - fixed program, no shell
        [
            str(
                Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
                / "System32/icacls.exe"
            ),
            str(path),
            "/inheritance:r",
            "/grant:r",
            f"{getpass.getuser()}:F",
        ],
        capture_output=True,
        check=False,
        creationflags=ChildWindows().flags(),
    )
    if result.returncode != 0:
        msg = f"icacls could not restrict {path} to its owner"
        raise OSError(msg)


class SecretStore:
    """This machine's secret values, read once on first use."""

    def __init__(
        self,
        environment: Environment,
        *,
        refusal: str | None = None,
        restrict: Callable[[Path], None] = restrict_to_owner,
    ) -> None:
        """Bind the store to ``environment``.

        With ``refusal``, every reference fails with that reason instead of
        being looked up (a project configuration). ``restrict`` limits a newly
        written file to its owner.
        """
        self._environment = environment
        self._refusal = refusal
        self._restrict = restrict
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
        if self._refusal is not None:
            msg = f"{path}: {self._refusal}"
            raise SourceError(msg)
        values = self._load()
        if name in values:
            return values[name]
        found = variable(self._environment, secret_variable(name))
        if found:
            return found
        if self._problem is not None:
            msg = f"{path}: secret '{name}' is unavailable: {self._problem}"
            raise SourceError(msg)
        msg = (
            f"{path}: secret '{name}' is not set on this machine; add it to"
            f" {self.path} or set the environment variable {secret_variable(name)}"
        )
        raise SourceError(msg)

    def stored(self, name: str) -> str | None:
        """Return the value the secrets file holds for ``name``, if any.

        Raises:
            SourceError: If the secrets file cannot be read as a JSONC object.
        """
        values = self._load()
        if self._problem is not None:
            msg = f"secrets file unusable: {self._problem}"
            raise SourceError(msg)
        return values.get(name)

    def save(self, name: str, value: str) -> None:
        """Store ``value`` as secret ``name``; see ``save_all``."""
        self.save_all({name: value}, replace=True)

    def save_all(self, values: Mapping[str, str], *, replace: bool) -> None:
        """Store ``values``, keeping the file's other text, in one replacement.

        A lock beside the file serializes writers, so concurrent saves never
        drop each other's names. The replacement is created empty, restricted
        to its owner, and only then filled, so no other user can read it.

        Raises:
            SourceError: If the file is unreadable or not a JSONC object, or
                (without ``replace``) a name already holds a different value.
            LockError: If another save holds the lock.
        """
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with StateLock(path.with_name(f".{path.name}.lock")):
            self._values = None
            self._problem = None
            current = self._load()
            if self._problem is not None:
                msg = f"secrets file unusable: {self._problem}"
                raise SourceError(msg)
            if not replace:
                for name, value in values.items():
                    if current.get(name, value) != value:
                        msg = (
                            f"secret '{name}' already holds a different value in"
                            f" {path}; choose another name, or replace it"
                        )
                        raise SourceError(msg)
            try:
                text = (
                    path.read_text(encoding="utf-8-sig") if path.exists() else STARTER
                )
                for name, value in values.items():
                    text = Jsonc.set_path(text, [name], value)
            except (
                OSError,
                ValueError,
            ) as err:  # pragma: no cover - changed since load
                msg = (
                    f"{path}: cannot add a secret ({type(err).__name__});"
                    " fix it by hand"
                )
                raise SourceError(msg) from err
            self._replace(path, text)
        self._values = None
        self._problem = None

    def _replace(self, path: Path, text: str) -> None:
        """Atomically replace ``path`` with ``text`` via an owner-only sibling."""
        descriptor, name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        os.close(descriptor)
        temporary = Path(name)
        try:
            self._restrict(temporary)
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            temporary.replace(path)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise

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
        except (OSError, UnicodeDecodeError) as err:
            self._problem = f"cannot read {path} ({type(err).__name__})"
            return self._values
        try:
            plain = Jsonc.blank_trailing_commas(Jsonc.blank_comments(text))
            loaded = JsonDocument.load(plain.encode())
        except ValueError:
            # The parser's message can quote the file, so it is not repeated
            self._problem = f"{path} is not a JSON object of names and strings"
            return self._values
        strings = {
            key: value for key, value in loaded.items() if isinstance(value, str)
        }
        if len(strings) != len(loaded):
            self._problem = f"{path} must map each name to a string"
            return self._values
        self._values = strings
        return self._values
