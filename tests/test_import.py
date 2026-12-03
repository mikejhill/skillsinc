"""``skillsinc mcp import``: harness servers into a source library."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from tests.conftest import Sandbox

from skillsinc.lock import StateLock
from skillsinc.secrets import SecretStore


def _claude(sandbox: Sandbox, document: dict[str, object]) -> Path:
    """Configure a claude destination at ``~/.claude`` with ``~/.claude.json``."""
    sandbox.root = sandbox.environment.home / ".claude"
    sandbox.configure("claude")
    claude_json = sandbox.environment.home / ".claude.json"
    claude_json.write_text(json.dumps(document), encoding="utf-8")
    return claude_json


def _definition(sandbox: Sandbox, name: str) -> dict[str, object]:
    """Return the library's ``mcp/<name>.json``."""
    path = sandbox.library / "mcp" / f"{name}.json"
    return cast("dict[str, object]", json.loads(path.read_text(encoding="utf-8")))


HOME = {"type": "http", "url": "https://ha.example/private_token"}


class TestImportJourney:
    """Import, move secrets out, then adopt the existing entry."""

    def test_claude_server_round_trips_with_a_secret(self, sandbox: Sandbox) -> None:
        """The library holds a reference; the harness entry is adopted unchanged."""
        claude_json = _claude(sandbox, {"mcpServers": {"home-assistant": HOME}})

        status, output = sandbox.run(
            "mcp",
            "import",
            "home-assistant",
            "--from",
            "target",
            "--secret",
            "url",
        )
        definition = _definition(sandbox, "home-assistant")
        before = claude_json.read_bytes()
        adopt_status, adopted = sandbox.run("sync", "--adopt")
        plan_status, plan = sandbox.run("plan")

        assert status == 0, f"Expected the import to succeed, got {output!r}"
        assert definition == {
            "type": "http",
            "url": "${secret:HOME_ASSISTANT_URL}",
        }, f"Expected a reference in the library, got {definition!r}"
        store = SecretStore(sandbox.environment)
        assert store.lookup("HOME_ASSISTANT_URL", store.path) == HOME["url"]
        assert "private_token" not in output, f"Expected no value shown: {output!r}"
        assert adopt_status == 0, f"Expected adoption, got {adopted!r}"
        assert json.loads(claude_json.read_bytes()) == json.loads(before), (
            "Expected the adopted entry to keep its value"
        )
        assert plan_status == 0, f"Expected a clean plan, got {plan!r}"
        assert "home-assistant" not in plan, f"Expected no pending change: {plan!r}"

    def test_named_secrets_for_env_headers_and_args(self, sandbox: Sandbox) -> None:
        """``FIELD=NAME`` picks the secret's name for nested and list fields."""
        server = {
            "command": "run",
            "args": ["--token", "abc"],
            "env": {"API_KEY": "key", "LEVEL": "info"},
        }
        sandbox.configure("copilot")
        config = sandbox.root / "mcp-config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"mcpServers": {"tool": server}}), "utf-8")

        status, output = sandbox.run(
            "mcp",
            "import",
            "tool",
            "--from",
            "target",
            "--secret",
            "env.API_KEY=TOOL_KEY",
            "--secret",
            "args.1",
        )

        assert status == 0, f"Expected the import to succeed, got {output!r}"
        assert _definition(sandbox, "tool") == {
            "command": "run",
            "args": ["--token", "${secret:TOOL_ARGS_1}"],
            "env": {"API_KEY": "${secret:TOOL_KEY}", "LEVEL": "info"},
        }

    def test_codex_table_maps_back_to_library_fields(self, sandbox: Sandbox) -> None:
        """Codex keys become neutral options; unknown keys go to profiles.codex."""
        sandbox.configure("codex")
        toml = sandbox.root / "config.toml"
        toml.parent.mkdir(parents=True)
        toml.write_text(
            "[mcp_servers.web]\n"
            'url = "https://w"\n'
            'http_headers = { X = "y" }\n'
            "enabled = false\n"
            "startup_timeout_sec = 30\n"
            'enabled_tools = ["a"]\n'
            'default_tools_approval_mode = "prompt"\n',
            encoding="utf-8",
        )

        status, output = sandbox.run(
            "mcp", "import", "web", "--from", "target", "--as", "website"
        )

        assert status == 0, f"Expected the import to succeed, got {output!r}"
        assert "Values were copied as written" in output, output
        assert _definition(sandbox, "website") == {
            "type": "http",
            "url": "https://w",
            "headers": {"X": "y"},
            "enabled": False,
            "startupTimeoutSec": 30,
            "tools": ["a"],
            "profiles": {"codex": {"default_tools_approval_mode": "prompt"}},
        }

    def test_codex_stdio_round_trip_plans_no_change(self, sandbox: Sandbox) -> None:
        """An imported Codex server syncs back to the same table."""
        sandbox.configure("codex")
        toml = sandbox.root / "config.toml"
        toml.parent.mkdir(parents=True)
        toml.write_text(
            '[mcp_servers.local]\ncommand = "x"\nargs = ["1"]\ntool_timeout_sec = 9\n',
            encoding="utf-8",
        )
        assert sandbox.run("mcp", "import", "local", "--from", "target")[0] == 0
        assert sandbox.run("sync", "--adopt")[0] == 0

        status, plan = sandbox.run("plan")

        assert status == 0, plan
        assert "local" not in plan, f"Expected nothing to change: {plan!r}"
        assert _definition(sandbox, "local")["type"] == "stdio"

    def test_claude_extra_fields_are_kept_for_claude(self, sandbox: Sandbox) -> None:
        """Fields outside the common shape go into profiles.claude."""
        _claude(sandbox, {"mcpServers": {"x": {"command": "c", "oauth": {"a": 1}}}})

        assert sandbox.run("mcp", "import", "x", "--from", "target")[0] == 0

        assert _definition(sandbox, "x") == {
            "command": "c",
            "profiles": {"claude": {"oauth": {"a": 1}}},
        }

    def test_project_scoped_claude_server_is_found(self, sandbox: Sandbox) -> None:
        """A server added with ``--scope local`` is read from its project."""
        _claude(
            sandbox,
            {
                "projects": {
                    "/a": {"mcpServers": {}},
                    "/work": {"mcpServers": {"home": HOME}},
                    "/x": None,
                }
            },
        )

        status, output = sandbox.run("mcp", "import", "home", "--from", "target")

        assert status == 0, f"Expected the import to succeed, got {output!r}"
        assert "servers of project /work" in output, output
        assert _definition(sandbox, "home") == HOME

    def test_dry_run_writes_nothing(self, sandbox: Sandbox) -> None:
        """``--dry-run`` prints the definition and the secrets it would store."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})

        status, output = sandbox.run(
            "mcp", "import", "home", "--from", "target", "--secret", "url", "--dry-run"
        )

        assert status == 0, output
        assert "${secret:HOME_URL}" in output, output
        assert "Would store url as secret 'HOME_URL'" in output, output
        assert not (sandbox.library / "mcp").exists(), "Expected no library write"
        assert not SecretStore(sandbox.environment).path.exists()

    def test_existing_definition_needs_force(self, sandbox: Sandbox) -> None:
        """An existing library file is replaced only with ``--force``."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        existing = sandbox.library / "mcp/home.json"
        existing.parent.mkdir()
        existing.write_text('{"command": "old"}', encoding="utf-8")

        refused, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        kept = existing.read_text(encoding="utf-8")
        forced, _ = sandbox.run("mcp", "import", "home", "--from", "target", "--force")

        assert refused == 1, "Expected the existing file to block"
        assert kept == '{"command": "old"}'
        assert forced == 0
        assert _definition(sandbox, "home") == HOME

    def test_vscode_server_with_comments(self, sandbox: Sandbox) -> None:
        """VS Code's JSONC ``mcp.json`` is read with its comments."""
        sandbox.root = sandbox.environment.home / "Code/User/prompts"
        sandbox.configure("vscode")
        mcp_json = sandbox.root.parent / "mcp.json"
        mcp_json.parent.mkdir(parents=True, exist_ok=True)
        mcp_json.write_text(
            '{\n  // mine\n  "servers": {"web": {"type": "http", "url": "u",},},\n}',
            encoding="utf-8",
        )

        status, output = sandbox.run("mcp", "import", "web", "--from", "target")
        missing, _ = sandbox.run("mcp", "import", "other", "--from", "target")

        assert status == 0, output
        assert _definition(sandbox, "web") == {"type": "http", "url": "u"}
        assert missing == 1

    def test_ambiguous_project_servers(self, sandbox: Sandbox) -> None:
        """Two projects with the server need the working directory to choose."""
        here = str(sandbox.environment.working_directory)
        other = {"type": "http", "url": "https://other"}
        _claude(
            sandbox,
            {
                "projects": {
                    "/elsewhere": {"mcpServers": {"home": other}},
                    here.upper() if sys.platform == "win32" else here: {
                        "mcpServers": {"home": HOME}
                    },
                }
            },
        )

        chosen, output = sandbox.run("mcp", "import", "home", "--from", "target")
        sandbox.environment = replace(sandbox.environment, cwd=sandbox.environment.home)
        ambiguous, _ = sandbox.run(
            "mcp", "import", "home", "--from", "target", "--as", "again"
        )

        assert chosen == 0, output
        assert _definition(sandbox, "home") == HOME
        assert ambiguous == 1


class TestImportRefusals:
    """Each refusal leaves the library and secrets untouched."""

    def test_secret_collisions(self, sandbox: Sandbox) -> None:
        """One name never gets two values; a stored value is kept unless forced."""
        server = {"command": "c", "env": {"A": "one", "B": "two"}}
        _claude(sandbox, {"mcpServers": {"x": server}})
        store = SecretStore(sandbox.environment)
        store.save("TAKEN", "old")
        base = ("mcp", "import", "x", "--from", "target")

        twice, _ = sandbox.run(*base, "--secret", "env.A=S", "--secret", "env.B=S")
        taken, _ = sandbox.run(*base, "--secret", "env.A=TAKEN")
        kept = store.lookup("TAKEN", store.path)
        forced, _ = sandbox.run(*base, "--secret", "env.A=TAKEN", "--force")

        assert (twice, taken, forced) == (1, 1, 0)
        fresh = SecretStore(sandbox.environment)
        assert kept == "old"
        assert fresh.lookup("TAKEN", fresh.path) == "one"

    def test_root_link_is_refused(self, sandbox: Sandbox, tmp_path: Path) -> None:
        """A library root that is itself a link is not written through."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        real = tmp_path / "real-library"
        sandbox.library.rename(real)
        sandbox.library.symlink_to(real, target_is_directory=True)

        status, _ = sandbox.run("mcp", "import", "home", "--from", "target")

        assert status == 1
        assert not (real / "mcp").exists()

    def test_secrets_file_inside_a_library_is_refused(self, sandbox: Sandbox) -> None:
        """Values never land in a folder meant to be committed."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        variables = {
            **sandbox.environment.variables,
            "SKILLSINC_SECRETS": str(sandbox.library / "secrets.json"),
        }
        sandbox.environment = replace(sandbox.environment, variables=variables)

        status, _ = sandbox.run(
            "mcp", "import", "home", "--from", "target", "--secret", "url"
        )

        assert status == 1
        assert not (sandbox.library / "secrets.json").exists()
        assert not (sandbox.library / "mcp").exists()

    @pytest.mark.parametrize(
        ("change", "spec"),
        [("project", "url"), ("untrusted", "url"), ("none", "type")],
    )
    def test_ineligible_references_are_refused(
        self, sandbox: Sandbox, change: str, spec: str
    ) -> None:
        """A reference the next sync would refuse is never written."""
        project = sandbox.environment.home / "work"
        project.mkdir()
        sandbox.root = (
            project if change == "project" else sandbox.environment.home
        ) / ".claude"
        sandbox.configure("claude")
        config = json.loads(
            sandbox.config_path.read_text(encoding="utf-8").split("\n", 1)[1]
        )
        if change == "project":
            config["project"] = str(project)
        if change == "untrusted":
            config["sources"]["library"]["secrets"] = False
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        servers = json.dumps({"mcpServers": {"home": HOME}})
        (project / ".mcp.json").write_text(servers, "utf-8")
        (sandbox.environment.home / ".claude.json").write_text(servers, "utf-8")

        status, _ = sandbox.run(
            "mcp", "import", "home", "--from", "target", "--secret", spec
        )

        assert status == 1
        assert not SecretStore(sandbox.environment).path.exists()
        assert not (sandbox.library / "mcp").exists()

    def test_repeated_field_and_invalid_definition(self, sandbox: Sandbox) -> None:
        """One field named twice, or a server with no launch method, is refused."""
        _claude(sandbox, {"mcpServers": {"home": HOME, "empty": {"type": "http"}}})
        base = ("mcp", "import")

        twice, _ = sandbox.run(
            *base, "home", "--from", "target", "--secret", "url=A", "--secret", "url=B"
        )
        empty, _ = sandbox.run(*base, "empty", "--from", "target")

        assert (twice, empty) == (2, 1)
        assert not (sandbox.library / "mcp").exists()

    def test_nested_layout_is_created(self, sandbox: Sandbox) -> None:
        """A nested ``layout.mcp`` is created inside an existing library."""
        sandbox.root = sandbox.environment.home / ".claude"
        sandbox.configure("claude")
        config = json.loads(
            sandbox.config_path.read_text(encoding="utf-8").split("\n", 1)[1]
        )
        config["sources"]["library"]["layout"] = {"mcp": "defs/mcp"}
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        claude_json = sandbox.environment.home / ".claude.json"
        claude_json.write_text(json.dumps({"mcpServers": {"home": HOME}}), "utf-8")

        status, output = sandbox.run("mcp", "import", "home", "--from", "target")

        assert status == 0, output
        assert (sandbox.library / "defs/mcp/home.json").is_file()

    def test_forced_replace_keeps_hard_links_apart(
        self, sandbox: Sandbox, tmp_path: Path
    ) -> None:
        """``--force`` replaces the entry; another name for the old file keeps it."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        existing = sandbox.library / "mcp/home.json"
        existing.parent.mkdir()
        existing.write_text('{"command": "old"}', encoding="utf-8")
        other = tmp_path / "elsewhere.json"
        os.link(existing, other)

        status, _ = sandbox.run("mcp", "import", "home", "--from", "target", "--force")

        assert status == 0
        assert other.read_text(encoding="utf-8") == '{"command": "old"}'
        assert _definition(sandbox, "home") == HOME

    def test_failed_write_or_locked_store(self, sandbox: Sandbox) -> None:
        """A write that fails leaves no temporary file; a locked store stops."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        blocker = sandbox.library / "mcp/home.json"
        blocker.mkdir(parents=True)
        (blocker / "keep").write_text("x", encoding="utf-8")
        store = SecretStore(sandbox.environment)
        store.path.parent.mkdir(parents=True, exist_ok=True)

        failed, _ = sandbox.run("mcp", "import", "home", "--from", "target", "--force")
        lock = StateLock(store.path.with_name(".secrets.json.lock"))
        with lock:
            locked, _ = sandbox.run(
                "mcp",
                "import",
                "home",
                "--from",
                "target",
                "--as",
                "x",
                "--secret",
                "url",
            )

        assert (failed, locked) == (1, 1)
        assert sorted(p.name for p in blocker.parent.iterdir()) == ["home.json"]
        assert not store.path.exists()

    def test_missing_library_root_is_not_created(self, sandbox: Sandbox) -> None:
        """A library that is not there stays absent."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        shutil.rmtree(sandbox.library)

        status, _ = sandbox.run("mcp", "import", "home", "--from", "target")

        assert status == 1
        assert not sandbox.library.exists(), "Expected the root not recreated"

    def test_target_must_stay_inside_the_library(
        self, sandbox: Sandbox, tmp_path: Path
    ) -> None:
        """A linked kind folder or an escaping layout is refused."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        outside = tmp_path / "outside"
        outside.mkdir()
        (sandbox.library / "mcp").symlink_to(outside, target_is_directory=True)

        linked, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        (sandbox.library / "mcp").unlink()
        (sandbox.library / "mcp").write_text("file", encoding="utf-8")
        not_folder, _ = sandbox.run("mcp", "import", "home", "--from", "target")

        assert (linked, not_folder) == (1, 1)
        assert list(outside.iterdir()) == [], "Expected nothing written outside"

    @pytest.mark.parametrize("layout", ["../escape", "/abs", "C:/abs", "C:rel"])
    def test_layout_outside_the_library(self, sandbox: Sandbox, layout: str) -> None:
        """``layout.mcp`` that leaves the root is refused."""
        sandbox.root = sandbox.environment.home / ".claude"
        sandbox.configure("claude")
        config = json.loads(
            sandbox.config_path.read_text(encoding="utf-8").split("\n", 1)[1]
        )
        config["sources"]["library"]["layout"] = {"mcp": layout}
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        claude_json = sandbox.environment.home / ".claude.json"
        claude_json.write_text(json.dumps({"mcpServers": {"home": HOME}}), "utf-8")

        status, _ = sandbox.run("mcp", "import", "home", "--from", "target")

        assert status == 1, "Expected the escape refused"

    @pytest.mark.parametrize(
        ("document", "status"),
        [
            ({"mcpServers": {}}, 1),
            ({"mcpServers": {"home": "text"}}, 1),
            ({"mcpServers": []}, 1),
            ({"projects": []}, 1),
            ({"projects": {"/a": {"mcpServers": {"other": HOME}}}}, 1),
        ],
    )
    def test_missing_or_malformed_server(
        self, sandbox: Sandbox, document: dict[str, object], status: int
    ) -> None:
        """A server that is absent or not an object is not imported."""
        _claude(sandbox, document)
        result, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        assert result == status
        assert not (sandbox.library / "mcp").exists()

    def test_harness_file_missing_or_invalid(self, sandbox: Sandbox) -> None:
        """No file, a directory, or invalid JSON each fail with exit 1."""
        sandbox.root = sandbox.environment.home / ".claude"
        sandbox.configure("claude")
        claude_json = sandbox.environment.home / ".claude.json"

        missing, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        claude_json.write_text("{nope", encoding="utf-8")
        invalid, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        claude_json.unlink()
        claude_json.mkdir()
        unreadable, _ = sandbox.run("mcp", "import", "home", "--from", "target")

        assert (missing, invalid, unreadable) == (1, 1, 1)

    def test_configuration_problems_are_usage_errors(self, sandbox: Sandbox) -> None:
        """Unknown destinations, sources, and bad secret fields exit 2."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        base = ("mcp", "import", "home")

        cases = {
            "destination": (*base, "--from", "nowhere"),
            "source": (*base, "--from", "target", "--into", "nowhere"),
            "field": (*base, "--from", "target", "--secret", "headers.X"),
            "name": (*base, "--from", "target", "--secret", "url=1bad"),
            "index": (*base, "--from", "target", "--secret", "url.0"),
        }
        results = {case: sandbox.run(*argv)[0] for case, argv in cases.items()}

        assert results == dict.fromkeys(cases, 2), results

    def test_missing_codex_server(self, sandbox: Sandbox) -> None:
        """A TOML file without the server fails without guessing."""
        sandbox.configure("codex")
        toml = sandbox.root / "config.toml"
        toml.parent.mkdir(parents=True)
        toml.write_text('[mcp_servers.a]\ncommand = "x"\n', encoding="utf-8")
        status, _ = sandbox.run("mcp", "import", "b", "--from", "target")
        assert status == 1

    def test_profile_without_servers_is_refused(self, sandbox: Sandbox) -> None:
        """An ``agents`` destination has no MCP file to read."""
        sandbox.configure("agents")
        status, _ = sandbox.run("mcp", "import", "home", "--from", "target")
        assert status == 2

    def test_invalid_item_name_is_a_parse_error(self, sandbox: Sandbox) -> None:
        """Names must be portable item names."""
        sandbox.configure("claude")
        bad_name, _ = sandbox.run("mcp", "import", "a/b", "--from", "target")
        bad_as, _ = sandbox.run("mcp", "import", "a", "--from", "target", "--as", "..")
        assert (bad_name, bad_as) == (2, 2)

    def test_unusable_secrets_file(self, sandbox: Sandbox) -> None:
        """A broken secrets file stops an import that would store a secret."""
        _claude(sandbox, {"mcpServers": {"home": HOME}})
        store = SecretStore(sandbox.environment)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text("[]", encoding="utf-8")

        status, _ = sandbox.run(
            "mcp", "import", "home", "--from", "target", "--secret", "url"
        )

        assert status == 1
        assert not (sandbox.library / "mcp").exists()

    def test_source_choice(self, sandbox: Sandbox, tmp_path: Path) -> None:
        """Two local sources need ``--into``; a remote source is refused."""
        sandbox.root = sandbox.environment.home / ".claude"
        other = tmp_path / "other"
        other.mkdir()
        config = {
            "version": 1,
            "sources": {
                "library": {"path": sandbox.library.as_posix()},
                "other": {"path": other.as_posix()},
                "remote": {"git": "https://example.test/lib.git"},
            },
            "destinations": {
                "target": {"profile": "claude", "path": sandbox.root.as_posix()}
            },
            "routes": [],
        }
        sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        claude_json = sandbox.environment.home / ".claude.json"
        claude_json.write_text(json.dumps({"mcpServers": {"home": HOME}}), "utf-8")
        base = ("mcp", "import", "home", "--from", "target")

        ambiguous, _ = sandbox.run(*base)
        remote, _ = sandbox.run(*base, "--into", "remote")
        chosen, _ = sandbox.run(*base, "--into", "other")

        assert (ambiguous, remote, chosen) == (2, 2, 0)
        assert json.loads((other / "mcp/home.json").read_text("utf-8")) == HOME

    def test_apm_sources_are_not_import_targets(
        self, sandbox: Sandbox, tmp_path: Path
    ) -> None:
        """An APM package is skipped when choosing and refused with ``--into``."""
        sandbox.root = sandbox.environment.home / ".claude"
        package = tmp_path / "package"
        package.mkdir()
        config = {
            "version": 1,
            "sources": {
                "library": {"path": sandbox.library.as_posix()},
                "package": {"path": package.as_posix(), "format": "apm"},
            },
            "destinations": {
                "target": {"profile": "claude", "path": sandbox.root.as_posix()}
            },
            "routes": [],
        }
        sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        claude_json = sandbox.environment.home / ".claude.json"
        claude_json.write_text(json.dumps({"mcpServers": {"home": HOME}}), "utf-8")
        base = ("mcp", "import", "home", "--from", "target")

        refused, output = sandbox.run(*base, "--into", "package")
        chosen, _ = sandbox.run(*base)

        assert (refused, chosen) == (2, 0), output
        assert not (package / "mcp").exists()
        assert (sandbox.library / "mcp/home.json").is_file()
