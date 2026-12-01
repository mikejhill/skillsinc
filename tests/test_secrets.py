"""Secret references in MCP server definitions, resolved per machine."""

from __future__ import annotations

import json
import stat
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from tests.conftest import Builder, Sandbox

from skillsinc.exceptions import LockError, SourceError
from skillsinc.lock import StateLock
from skillsinc.models import JsonValue, Kind
from skillsinc.paths import Environment
from skillsinc.secrets import PROJECT_REFUSAL, SECRETS_VARIABLE, SecretStore
from skillsinc.sources import SourceReader

ORIGIN = Path("mcp/server.json")


def _store(environment: Environment, text: str | None = None) -> SecretStore:
    """Return a store whose secrets file holds ``text`` (absent when None)."""
    store = SecretStore(environment)
    if text is not None:
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text(text, encoding="utf-8")
    return store


class TestSecretStore:
    """Lookup order, file format, and error messages."""

    def test_default_path_is_beside_the_user_configuration(
        self, environment: Environment
    ) -> None:
        """The file is ``secrets.json`` in the SkillSinc configuration folder."""
        expected = environment.config_home / "skillsinc" / "secrets.json"
        assert SecretStore(environment).path == expected

    def test_variable_overrides_the_path(self, environment: Environment) -> None:
        """``SKILLSINC_SECRETS`` names another file, with ``~`` expanded."""
        variables = {**environment.variables, SECRETS_VARIABLE: "~/vault.json"}
        store = SecretStore(replace(environment, variables=variables))
        assert store.path == environment.home / "vault.json"

    def test_resolves_nested_values_and_partial_strings(
        self, environment: Environment
    ) -> None:
        """References inside lists, objects, and longer strings are all replaced."""
        store = _store(environment, '// mine\n{"TOKEN": "abc", "HOST": "h",}\n')
        server: JsonValue = {
            "url": "https://${secret:HOST}/mcp",
            "headers": {"Authorization": "Bearer ${secret:TOKEN}"},
            "args": ["${secret:TOKEN}", 3],
            "enabled": True,
        }

        resolved = store.resolve(server, ORIGIN)

        assert resolved == {
            "url": "https://h/mcp",
            "headers": {"Authorization": "Bearer abc"},
            "args": ["abc", 3],
            "enabled": True,
        }, f"Expected every reference resolved, got {resolved!r}"

    def test_file_wins_over_the_environment(self, environment: Environment) -> None:
        """A name in the file is used even when a variable of that name exists."""
        variables = {
            **environment.variables,
            "SKILLSINC_SECRET_TOKEN": "from-env",
            "SKILLSINC_SECRET_OTHER_KEY": "env",
            "PLAIN": "never",
        }
        store = _store(replace(environment, variables=variables), '{"TOKEN": "file"}')
        assert store.lookup("TOKEN", ORIGIN) == "file"
        assert store.lookup("other.key", ORIGIN) == "env"
        with pytest.raises(SourceError, match="SKILLSINC_SECRET_PLAIN"):
            store.lookup("PLAIN", ORIGIN)

    def test_windows_variables_ignore_case(self, environment: Environment) -> None:
        """Windows environment names are matched without regard to case."""
        variables = {**environment.variables, "skillsinc_secret_token": "env"}
        windows = replace(environment, variables=variables, platform="win32")
        assert SecretStore(windows).lookup("token", ORIGIN) == "env"

    def test_missing_secret_names_the_file_not_a_value(
        self, environment: Environment
    ) -> None:
        """The error says where to add the secret."""
        store = _store(environment, '{"OTHER": "hidden-value"}')
        with pytest.raises(SourceError) as caught:
            store.lookup("TOKEN", ORIGIN)
        message = str(caught.value)
        assert "secret 'TOKEN' is not set on this machine" in message, message
        assert str(store.path) in message, message
        assert "hidden-value" not in message, message

    @pytest.mark.parametrize("name", ["", "1st", "a b", "x/y"])
    def test_invalid_names_are_refused(
        self, environment: Environment, name: str
    ) -> None:
        """Names start with a letter or underscore and use a small alphabet."""
        with pytest.raises(SourceError, match="not a valid secret reference"):
            SecretStore(environment).resolve(f"${{secret:{name}}}", ORIGIN)

    @pytest.mark.parametrize(
        ("text", "problem"),
        [
            ("[1, 2]", "is not a JSON object"),
            ('{"A": 1e400}', "is not a JSON object"),
            ('{"TOKEN": 1}', "must map each name to a string"),
        ],
    )
    def test_invalid_file_is_reported_on_use(
        self, environment: Environment, text: str, problem: str
    ) -> None:
        """A broken file fails only lookups it cannot answer, and says why."""
        variables = {**environment.variables, "SKILLSINC_SECRET_FROM_ENV": "ok"}
        store = _store(replace(environment, variables=variables), text)
        assert store.lookup("FROM_ENV", ORIGIN) == "ok"
        with pytest.raises(SourceError, match=problem) as caught:
            store.lookup("TOKEN", ORIGIN)
        assert "400" not in str(caught.value), "Expected no file content quoted"
        with pytest.raises(SourceError, match="unusable"):
            store.stored("TOKEN")

    def test_undecodable_file_is_reported(self, environment: Environment) -> None:
        """A file that is not UTF-8 is a problem, not a crash."""
        store = SecretStore(environment)
        store.path.parent.mkdir(parents=True)
        store.path.write_bytes(b"\xff\xfe{")
        with pytest.raises(SourceError, match="UnicodeDecodeError"):
            store.lookup("TOKEN", ORIGIN)

    def test_refusal_replaces_every_lookup(self, environment: Environment) -> None:
        """A project store refuses references even when the value exists."""
        _store(environment, '{"TOKEN": "x"}')
        store = SecretStore(environment, refusal=PROJECT_REFUSAL)
        with pytest.raises(SourceError, match="usually committed"):
            store.lookup("TOKEN", ORIGIN)

    def test_save_is_atomic_and_restricted(self, environment: Environment) -> None:
        """The new file is restricted before it replaces the old one."""
        restricted: list[Path] = []
        store = SecretStore(environment, restrict=restricted.append)
        store.save("A", "1")
        store.save("B", "2")

        leftovers = [
            p.name
            for p in store.path.parent.iterdir()
            if p != store.path and not p.name.endswith(".lock")
        ]
        assert leftovers == [], f"Expected no temporary files, got {leftovers}"
        assert len(restricted) == 2, restricted
        assert all(path.parent == store.path.parent for path in restricted)

    def test_save_all_refuses_a_different_value(self, environment: Environment) -> None:
        """Without ``replace``, a stored name keeps its value."""
        store = _store(environment, '{"A": "1"}')
        store.save_all({"A": "1", "B": "2"}, replace=False)
        with pytest.raises(SourceError, match="already holds a different value"):
            store.save_all({"A": "other"}, replace=False)
        assert SecretStore(environment).lookup("A", ORIGIN) == "1"
        assert SecretStore(environment).lookup("B", ORIGIN) == "2"

    def test_concurrent_save_is_refused(self, environment: Environment) -> None:
        """A save while another holds the lock fails instead of losing names."""
        store = SecretStore(environment)
        store.path.parent.mkdir(parents=True)
        lock = StateLock(store.path.with_name(".secrets.json.lock"))
        with lock, pytest.raises(LockError):
            SecretStore(environment).save("A", "1")
        assert not store.path.exists()

    def test_restrict_runs_before_any_secret_is_written(
        self, environment: Environment
    ) -> None:
        """The temporary file is still empty when it is restricted."""
        sizes: list[int] = []
        store = SecretStore(
            environment, restrict=lambda p: sizes.append(p.stat().st_size)
        )
        store.save("A", "1")
        assert sizes == [0], sizes

    def test_failed_save_keeps_the_old_file(self, environment: Environment) -> None:
        """If restricting fails, the temporary file goes and the old one stays."""

        def refuse(path: Path) -> None:
            msg = f"no ACL for {path.name}"
            raise OSError(msg)

        store = _store(environment, '{"A": "1"}')
        with pytest.raises(OSError, match="no ACL"):
            SecretStore(environment, restrict=refuse).save("B", "2")
        assert store.path.read_text(encoding="utf-8") == '{"A": "1"}'
        assert [
            p.name for p in store.path.parent.iterdir() if not p.name.endswith(".lock")
        ] == ["secrets.json"]

    def test_unreadable_file_is_reported(self, environment: Environment) -> None:
        """A secrets path that cannot be read as a file is named in the error."""
        store = SecretStore(environment)
        store.path.mkdir(parents=True)
        with pytest.raises(SourceError, match="cannot read"):
            store.lookup("TOKEN", ORIGIN)

    def test_save_creates_a_private_file_and_keeps_comments(
        self, environment: Environment
    ) -> None:
        """Saving writes a new owner-only file, then edits it in place."""
        store = SecretStore(environment)
        store.save("FIRST", "one")
        text = store.path.read_text(encoding="utf-8")
        store.path.write_text(text.replace("{\n", "{\n  // keep me\n", 1), "utf-8")
        assert store.lookup("FIRST", ORIGIN) == "one"
        store.save("SECOND", "two")

        saved = store.path.read_text(encoding="utf-8")
        assert "// keep me" in saved, f"Expected the comment kept, got {saved!r}"
        assert store.lookup("SECOND", ORIGIN) == "two"
        assert store.lookup("FIRST", ORIGIN) == "one"
        if sys.platform != "win32":
            mode = stat.S_IMODE(store.path.stat().st_mode)
            assert mode == 0o600, f"Expected an owner-only file, got {oct(mode)}"

    def test_save_refuses_a_file_that_is_not_an_object(
        self, environment: Environment
    ) -> None:
        """An existing file that is not a JSONC object is left alone."""
        store = _store(environment, "[]")
        with pytest.raises(SourceError, match="unusable"):
            store.save("TOKEN", "x")
        assert store.path.read_text(encoding="utf-8") == "[]"
        store.path.unlink()
        store.path.mkdir()
        with pytest.raises(SourceError, match="unusable"):
            store.save("TOKEN", "x")
        store.path.rmdir()


class TestSourceResolution:
    """Sources resolve MCP servers; verbatim copies keep the references."""

    def _library(self, root: Path, files: dict[str, str]) -> Path:
        """Write library files under ``root``."""
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return root

    def test_library_and_plugin_servers_are_resolved(
        self, environment: Environment, tmp_path: Path
    ) -> None:
        """Library files and plugin ``.mcp.json`` servers both get values."""
        written = {"url": "https://${secret:HOST}/mcp"}
        root = self._library(
            tmp_path / "lib",
            {
                "mcp/home.json": json.dumps(written),
                "plugins/kit/.mcp.json": json.dumps({"mcpServers": {"kit": written}}),
                "plugins/kit/skills/s/SKILL.md": "---\ndescription: d\n---\nBody\n",
            },
        )
        store = _store(environment, '{"HOST": "example.test"}')

        items = SourceReader(secrets=store).read(Builder.source(root))
        servers = {item.name: item for item in items if item.kind is Kind.MCP}

        for name in ("home", "kit"):
            item = servers[name]
            assert item.error is None, f"Expected {name} to resolve: {item.error}"
            assert item.document.frontmatter["url"] == "https://example.test/mcp"
            assert b"${secret:HOST}" in item.document.raw, (
                f"Expected {name}'s raw bytes to keep the reference"
            )

    def test_missing_secret_makes_an_item_error(
        self, environment: Environment, tmp_path: Path
    ) -> None:
        """An unresolvable server becomes an error item; others read normally."""
        root = self._library(
            tmp_path / "lib",
            {
                "mcp/home.json": '{"url": "${secret:HOST}"}',
                "mcp/plain.json": '{"command": "x"}',
                "plugins/kit/.mcp.json": '{"kit": {"url": "${secret:HOST}"}}',
                "plugins/kit/skills/s/SKILL.md": "---\ndescription: d\n---\nBody\n",
            },
        )

        items = SourceReader(secrets=SecretStore(environment)).read(
            Builder.source(root)
        )
        errors = {item.name: item.error for item in items if item.kind is Kind.MCP}

        assert errors["plain"] is None, f"Expected plain server fine: {errors!r}"
        for name in ("home", "kit"):
            assert "secret 'HOST' is not set" in str(errors[name]), errors

    def test_type_and_untrusted_sources_are_refused(
        self, environment: Environment, tmp_path: Path
    ) -> None:
        """``type`` never holds a reference; a source without trust uses none."""
        root = self._library(
            tmp_path / "lib",
            {
                "mcp/typed.json": '{"type": "${secret:T}", "url": "u"}',
                "mcp/home.json": '{"url": "${secret:HOST}"}',
            },
        )
        store = _store(environment, '{"HOST": "h", "T": "http"}')
        untrusted = replace(Builder.source(root), secrets=False)

        trusted = SourceReader(secrets=store).read(Builder.source(root))
        refused = SourceReader(secrets=store).read(untrusted)

        errors = {item.name: str(item.error) for item in trusted}
        assert "'type' cannot hold a secret reference" in errors["typed"], errors
        assert errors["home"] == "None", errors
        home = next(item for item in refused if item.name == "home")
        assert "may not use secrets" in str(home.error), home.error

    def test_without_a_store_references_stay_literal(self, tmp_path: Path) -> None:
        """A reader built without secrets leaves the text untouched."""
        root = self._library(
            tmp_path / "lib", {"mcp/home.json": '{"url": "${secret:X}"}'}
        )
        (item,) = SourceReader().read(Builder.source(root))
        assert item.document.frontmatter["url"] == "${secret:X}"


class TestSecretJourneys:
    """Secrets through ``plan`` and ``sync`` against real harness files."""

    def _server(self, sandbox: Sandbox, content: dict[str, object]) -> Path:
        """Write ``mcp/home.json`` into the sandbox library."""
        server = sandbox.library / "mcp/home.json"
        server.parent.mkdir(exist_ok=True)
        server.write_text(json.dumps(content), encoding="utf-8")
        return server

    def test_claude_receives_the_value_and_reports_never_show_it(
        self, sandbox: Sandbox
    ) -> None:
        """The harness gets the value; plan output and state hold no secret."""
        sandbox.root = sandbox.environment.home / ".claude"
        sandbox.configure("claude")
        self._server(sandbox, {"type": "http", "url": "https://h/${secret:HA_PATH}"})
        store = SecretStore(sandbox.environment)
        store.save("HA_PATH", "private_s3cr3t")

        plan_status, plan = sandbox.run("plan", "--verbose")
        json_status, report = sandbox.run("plan", "--json")
        sync_status, synced = sandbox.run("sync")
        claude_json = sandbox.environment.home / ".claude.json"
        written = json.loads(claude_json.read_text(encoding="utf-8"))
        state = "".join(
            path.read_text(encoding="utf-8", errors="replace")
            for path in sandbox.environment.state_directory.rglob("*")
            if path.is_file()
        )

        assert (plan_status, json_status, sync_status) == (0, 0, 0), (
            f"Expected clean runs, got {plan!r} {synced!r}"
        )
        assert written["mcpServers"]["home"] == {
            "type": "http",
            "url": "https://h/private_s3cr3t",
        }, f"Expected the resolved URL, got {written!r}"
        for text in (plan, report, synced, state):
            assert "s3cr3t" not in text, f"Expected no secret value in {text!r}"

    def test_changing_the_secret_updates_the_entry(self, sandbox: Sandbox) -> None:
        """A new value on this machine is an ordinary update of the owned entry."""
        sandbox.configure("copilot")
        self._server(sandbox, {"command": "x", "env": {"KEY": "${secret:KEY}"}})
        store = SecretStore(sandbox.environment)
        store.save("KEY", "old")
        assert sandbox.run("sync")[0] == 0
        store.save("KEY", "new")

        status, output = sandbox.run("sync")
        written = json.loads((sandbox.root / "mcp-config.json").read_text("utf-8"))

        assert status == 0, f"Expected the update to sync, got {output!r}"
        assert written["mcpServers"]["home"]["env"] == {"KEY": "new"}, written

    def test_missing_secret_blocks_only_its_destinations(
        self, sandbox: Sandbox
    ) -> None:
        """The destination that would get the server is blocked and unchanged."""
        sandbox.configure("codex")
        self._server(sandbox, {"command": "x", "env": {"KEY": "${secret:KEY}"}})

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected a blocked destination, got {output!r}"
        assert "secret 'KEY' is not set on this machine" in output, output
        assert not (sandbox.root / "config.toml").exists(), "Expected no write"

    def test_project_configuration_refuses_references(self, sandbox: Sandbox) -> None:
        """A project's committed .mcp.json never receives a secret value."""
        project = sandbox.environment.home / "work"
        project.mkdir()
        sandbox.config_path = project / ".config/skillsinc/config.json"
        sandbox.root = project / ".claude"
        sandbox.configure("claude")
        self._server(sandbox, {"url": "https://h/${secret:KEY}"})
        SecretStore(sandbox.environment).save("KEY", "value-here")

        status, output = sandbox.run("sync", "--config", str(sandbox.config_path))

        assert status == 1, f"Expected the destination blocked, got {output!r}"
        assert "usually committed" in output, output
        assert not (project / ".mcp.json").exists(), "Expected no .mcp.json"

    def test_remote_sources_default_to_no_secrets(self, sandbox: Sandbox) -> None:
        """The loader turns secrets off for Git remotes unless set."""
        sandbox.configure("generic")
        config = json.loads(
            sandbox.config_path.read_text(encoding="utf-8").split("\n", 1)[1]
        )
        config["sources"]["remote"] = {"git": "https://example.test/x.git"}
        config["sources"]["trusted"] = {
            "git": "https://example.test/y.git",
            "secrets": True,
        }
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = sandbox.load().sources

        assert loaded["library"].secrets is True
        assert loaded["remote"].secrets is False
        assert loaded["trusted"].secrets is True

    def test_generic_copy_keeps_the_reference(self, sandbox: Sandbox) -> None:
        """A verbatim export never holds the value."""
        sandbox.configure("generic")
        self._server(sandbox, {"command": "x", "env": {"KEY": "${secret:KEY}"}})
        SecretStore(sandbox.environment).save("KEY", "value-here")

        status, output = sandbox.run("sync")
        copied = (sandbox.root / "mcp/home.json").read_text(encoding="utf-8")

        assert status == 0, f"Expected the export to sync, got {output!r}"
        assert "${secret:KEY}" in copied, copied
        assert "value-here" not in copied, copied
