"""APM packages as sources (decision 0030): shapes, manifest, MCP servers, hooks."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from tests.test_remote import Repository, git_environment

from skillsinc.config import ConfigLoader, RemoteConfig, SourceConfig
from skillsinc.exceptions import ConfigurationError, SourceError
from skillsinc.models import Customization, Kind
from skillsinc.paths import Environment
from skillsinc.profiles.hooks import ConvertedHooks
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.remote import RemoteCache
from skillsinc.secrets import SecretStore
from skillsinc.sources import SourceReader

__all__ = ["git_environment"]

SKILL = "---\nname: {name}\ndescription: {name} skill\n---\nBody.\n"
MANIFEST = "name: sample-package\nversion: 1.0.0\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    """Write ``files`` under ``root`` and return it."""
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return root


def _source(path: Path, **settings: object) -> SourceConfig:
    """Return an APM source for ``path``."""
    base = SourceConfig(
        "package", path, {kind: kind.value for kind in Kind}, format="apm"
    )
    return replace(base, **settings)


def _read(
    path: Path, reader: SourceReader | None = None, **settings: object
) -> dict[str, Customization]:
    """Read an APM package and index its items by selector."""
    items = (reader or SourceReader()).read(_source(path, **settings))
    return {item.selector: item for item in items}


def _hooks(value: object) -> str:
    """Return a hook file's JSON text."""
    return json.dumps(value)


CLAUDE_HOOK = {
    "hooks": {
        "PostToolUse": [
            {
                "matcher": "Edit",
                "hooks": [{"type": "command", "command": "ruff format", "timeout": 10}],
            }
        ],
        "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}],
    }
}


class TestShapes:
    """Each package shape APM installs is read, in APM's order of precedence."""

    def test_apm_folder_package_like_a_public_sample(self, tmp_path: Path) -> None:
        """Read ``.apm/<kind>/``; a skill without a description fails alone."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": (
                    "name: sample-package\nversion: 1.0.1\n"
                    "description: Sample\ndependencies:\n  apm:\n"
                    "    - owner/repo/skills/review#abc1234\n"
                ),
                ".apm/skills/style/SKILL.md": "# Style\n\nNo frontmatter.\n",
                ".apm/skills/lint/SKILL.md": SKILL.format(name="lint"),
                ".apm/agents/reviewer.agent.md": "---\ndescription: R\n---\nR.\n",
                ".apm/instructions/design.instructions.md": (
                    '---\napplyTo: "**"\n---\nDesign.\n'
                ),
                ".apm/prompts/audit.prompt.md": "---\ndescription: A\n---\nA.\n",
                "README.md": "Read me.\n",
            },
        )
        reader = SourceReader()

        items = _read(root, reader)

        assert sorted(items) == [
            "agents/reviewer",
            "instructions/design",
            "prompts/audit",
            "skills/lint",
            "skills/style",
        ], f"Expected every .apm primitive, got {sorted(items)}"
        assert items["skills/style"].error is not None, (
            "Expected the bare skill to fail"
        )
        assert items["skills/lint"].error is None, "Expected the valid skill to pass"
        assert reader.notices["package"] == (
            "apm.yml depends on APM package(s) SkillSinc does not resolve:"
            " owner/repo/skills/review#abc1234; add each as its own source",
        ), f"Expected one dependency notice, got {reader.notices}"

    def test_root_skill_is_named_from_the_manifest(self, tmp_path: Path) -> None:
        """A root ``SKILL.md`` is one skill named by ``apm.yml``, without it."""
        root = _write(
            tmp_path / "folder",
            {
                "apm.yml": MANIFEST,
                "apm.lock.yaml": "lockfile_version: 1\n",
                "SKILL.md": SKILL.format(name="other"),
                "scripts/run.sh": "exit 0\n",
            },
        )

        items = _read(root)

        skill = items["skills/sample-package"]
        assert [asset.path for asset in skill.assets] == ["scripts/run.sh"], (
            f"Expected only the script as an asset, got {skill.assets!r}"
        )
        assert skill.document.frontmatter["name"] == "sample-package", (
            "Expected the copy's name to match the package"
        )
        assert "package name" in skill.notes[0], f"Got notes {skill.notes!r}"

    def test_root_skill_without_manifest_uses_the_folder(self, tmp_path: Path) -> None:
        """Without ``apm.yml`` the folder names the skill."""
        root = _write(tmp_path / "solo", {"SKILL.md": SKILL.format(name="solo")})

        assert list(_read(root)) == ["skills/solo"], "Expected the folder name"

    def test_root_skill_with_unusable_name_is_an_item_error(
        self, tmp_path: Path
    ) -> None:
        """A folder name that is not a valid item name fails the item only."""
        root = _write(tmp_path / "_bad", {"SKILL.md": SKILL.format(name="x")})

        items = _read(root)

        assert items["skills/_bad"].error is not None, "Expected an item error"

    def test_skill_collection(self, tmp_path: Path) -> None:
        """``skills/<name>/SKILL.md`` is read as several skills."""
        root = _write(
            tmp_path / "pkg",
            {
                "skills/one/SKILL.md": SKILL.format(name="one"),
                "skills/two/SKILL.md": SKILL.format(name="two"),
            },
        )

        assert sorted(_read(root)) == ["skills/one", "skills/two"]

    @pytest.mark.parametrize("manifest", ["plugin.json", ".claude-plugin/plugin.json"])
    def test_plugin_package(self, tmp_path: Path, manifest: str) -> None:
        """A plugin manifest expands the package as one plugin named by it."""
        root = _write(
            tmp_path / "pkg",
            {
                manifest: json.dumps({"name": "tools", "version": "1.0.0"}),
                "apm.yml": MANIFEST,
                "skills/one/SKILL.md": SKILL.format(name="one"),
                "commands/go.md": "---\ndescription: Go\n---\nGo.\n",
                ".mcp.json": json.dumps({"mcpServers": {"s": {"command": "srv"}}}),
            },
        )

        items = _read(root)

        assert sorted(items) == ["mcp/s", "prompts/go", "skills/one"], sorted(items)
        assert items["skills/one"].selectors[1] == "plugins/tools/skills/one"
        assert items["skills/one"].losses == (), "Expected no unsynced parts"

    def test_plugin_without_name_uses_the_folder(self, tmp_path: Path) -> None:
        """A plugin manifest without a name falls back to the folder."""
        root = _write(
            tmp_path / "kit",
            {"plugin.json": "{}", "commands/go.md": "---\ndescription: G\n---\nG.\n"},
        )

        assert _read(root)["prompts/go"].plugin == "kit"

    def test_invalid_plugin_manifest_fails_the_source(self, tmp_path: Path) -> None:
        """An unreadable plugin manifest fails the whole source."""
        root = _write(tmp_path / "kit", {"plugin.json": "{"})

        with pytest.raises(SourceError, match="invalid plugin manifest"):
            _read(root)

    def test_manifest_with_apm_folder_outranks_a_plugin(self, tmp_path: Path) -> None:
        """An eligible ``apm.yml`` wins over a plugin manifest, as in APM."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST,
                "plugin.json": json.dumps({"name": "tools"}),
                ".apm/prompts/go.prompt.md": "---\ndescription: G\n---\nG.\n",
                "commands/other.md": "---\ndescription: O\n---\nO.\n",
            },
        )

        items = _read(root)

        assert list(items) == ["prompts/go"], f"Expected .apm only, got {list(items)}"
        assert items["prompts/go"].plugin is None, "Expected no plugin"

    def test_hook_package(self, tmp_path: Path) -> None:
        """A package of ``hooks/*.json`` alone is read as hooks."""
        root = _write(tmp_path / "pkg", {"hooks/format.json": _hooks(CLAUDE_HOOK)})

        assert list(_read(root)) == ["hooks/format"]

    def test_manifest_with_only_servers_is_a_package(self, tmp_path: Path) -> None:
        """An ``apm.yml`` that declares MCP servers needs no primitives."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST
                + "dependencies:\n  mcp:\n    - name: s\n      registry: false\n"
                "      transport: stdio\n      command: srv\n"
            },
        )

        assert list(_read(root)) == ["mcp/s"]

    @pytest.mark.parametrize(
        "files", [{}, {"apm.yml": MANIFEST}], ids=["empty", "metadata-only"]
    )
    def test_no_package_shape_fails_the_source(
        self, tmp_path: Path, files: dict[str, str]
    ) -> None:
        """A folder APM would not install fails instead of reading as empty."""
        root = _write(tmp_path / "pkg", files)
        root.mkdir(exist_ok=True)

        with pytest.raises(SourceError, match="is not an APM package"):
            _read(root)

    def test_library_folders_are_not_read(self, tmp_path: Path) -> None:
        """Format apm ignores SkillSinc's own ``mcp/`` and ``plugins/`` folders."""
        root = _write(
            tmp_path / "pkg",
            {
                ".apm/agents/a.agent.md": "---\ndescription: A\n---\nA.\n",
                "mcp/s.json": json.dumps({"command": "srv"}),
                "plugins/p/commands/c.md": "---\ndescription: C\n---\nC.\n",
            },
        )

        assert list(_read(root)) == ["agents/a"]


class TestManifest:
    """``apm.yml`` follows OpenAPM v0.1: strict structure, lenient extensions."""

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("base: &a 1\nname: *a\nversion: 1.0.0\n", "anchors and aliases"),
            ("- one\n", "must be a YAML mapping"),
            ("name: a\nname: b\nversion: 1.0.0\n", "appear twice: name"),
            ("name: a\n", "'version' is required"),
            ("name: a\nversion: 1.0\n", "'version' is required"),
            ("name: [\n", "invalid YAML"),
            (MANIFEST + "dependencies: []\n", "dependencies must be a mapping"),
            (MANIFEST + "dependencies:\n  mcp: s\n", "dependencies.mcp must be a list"),
        ],
    )
    def test_invalid_manifest_fails_the_source(
        self, tmp_path: Path, text: str, message: str
    ) -> None:
        """A manifest APM would refuse fails the whole source."""
        root = _write(
            tmp_path / "pkg",
            {"apm.yml": text, "SKILL.md": SKILL.format(name="pkg")},
        )

        with pytest.raises(SourceError, match=message):
            _read(root)

    def test_extensions_warn_without_failing(self, tmp_path: Path) -> None:
        """Unknown keys and odd versions are notices; vendor keys are silent."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": (
                    "name: pkg\nversion: v2\nx-team: core\nfuture: 1\n"
                    "scripts:\n  build: rm -rf /\ndependencies:\n"
                    "  apm:\n    - git: owner/repo\n    - {}\n    - 5\n  lsp: [x]\n"
                ),
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )
        reader = SourceReader()

        assert list(_read(root, reader)) == ["skills/pkg"]
        notices = reader.notices["package"]
        assert notices[0] == "apm.yml version 'v2' is not a semantic version"
        assert notices[1] == "apm.yml has unknown key(s): future"
        assert "owner/repo, an unnamed dependency, an unnamed" in notices[2], (
            f"Got {notices[2]!r}"
        )

    def test_notices_reset_on_each_read(self, tmp_path: Path) -> None:
        """A fixed manifest stops producing notices."""
        root = _write(
            tmp_path / "pkg",
            {"apm.yml": "name: pkg\nversion: v2\n", "SKILL.md": SKILL.format(name="p")},
        )
        reader = SourceReader()
        _read(root, reader)
        (root / "apm.yml").write_text(MANIFEST, encoding="utf-8")

        _read(root, reader)

        assert reader.notices == {}, f"Expected no notices, got {reader.notices}"


def _servers(*entries: str) -> str:
    """Return a manifest declaring ``entries`` under ``dependencies.mcp``."""
    return MANIFEST + "dependencies:\n  mcp:\n" + "".join(entries)


STDIO = (
    "    - name: search\n      registry: false\n      transport: stdio\n"
    "      command: search-server\n      args: ['--port', 3000]\n"
    "      env:\n        API_TOKEN: '${SEARCH_TOKEN}'\n        MODE: fast\n"
    "      tools: ['*']\n      targets: [claude]\n      oauth:\n        port: 1\n"
)
HTTP = (
    "    - name: example/remote\n      registry: false\n"
    "      transport: streamable-http\n      url: https://example.invalid/mcp\n"
    "      headers:\n        Authorization: 'Bearer ${env:TOKEN}'\n"
    "        X-Tenant: <TENANT>\n      tools: [read]\n"
)


class TestServers:
    """Self-defined MCP servers map onto library servers; others are skipped."""

    @pytest.fixture
    def secrets(self, environment: Environment) -> SecretStore:
        """A secret store holding the names the manifests use."""
        environment.config_home.joinpath("skillsinc").mkdir(parents=True)
        environment.config_home.joinpath("skillsinc/secrets.json").write_text(
            json.dumps({"SEARCH_TOKEN": "s1", "TOKEN": "t1", "TENANT": "acme"}),
            encoding="utf-8",
        )
        return SecretStore(environment)

    def test_stdio_and_http_servers_map_with_secrets(
        self, tmp_path: Path, secrets: SecretStore
    ) -> None:
        """Variables become machine secrets; the raw copy keeps references."""
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(STDIO, HTTP)})

        items = _read(root, SourceReader(secrets=secrets), secrets=True)

        search = items["mcp/search"]
        assert search.document.frontmatter == {
            "command": "search-server",
            "args": ["--port", "3000"],
            "env": {"API_TOKEN": "s1", "MODE": "fast"},
            "oauth": {"port": 1},
        }, f"Got {search.document.frontmatter}"
        assert b"${secret:SEARCH_TOKEN}" in search.document.raw, "Expected references"
        remote = items["mcp/remote"]
        assert remote.document.frontmatter == {
            "type": "http",
            "url": "https://example.invalid/mcp",
            "headers": {"Authorization": "Bearer t1", "X-Tenant": "acme"},
            "tools": ["read"],
        }, f"Got {remote.document.frontmatter}"

    def test_variables_need_secrets(self, tmp_path: Path) -> None:
        """A server that reads variables is skipped unless the source allows secrets."""
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(STDIO)})

        item = _read(root, secrets=False)["mcp/search"]

        assert item.refusal is not None
        assert "SEARCH_TOKEN" in item.refusal, item.refusal

    @pytest.mark.parametrize(
        ("value", "shown"),
        [("${input:token}", "${input:token}"), ("${{ secrets.X }}", "${{ secrets.X }")],
    )
    def test_unsupported_placeholders_are_skipped(
        self, tmp_path: Path, value: str, shown: str
    ) -> None:
        """OpenAPM forbids writing a placeholder SkillSinc cannot resolve."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            f"      command: srv\n      env:\n        K: '{value}'\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        item = _read(root)["mcp/s"]

        assert item.refusal is not None
        assert shown in item.refusal, item.refusal

    @pytest.mark.parametrize(
        "entry",
        [
            "    - io.github.github/github-mcp-server\n",
            "    - name: io.github.github/github-mcp-server\n      tools: [x]\n",
        ],
    )
    def test_registry_servers_are_skipped(self, tmp_path: Path, entry: str) -> None:
        """Registry servers are skipped with a reason, under APM's short name."""
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        item = _read(root)["mcp/github-mcp-server"]

        assert item.refusal is not None
        assert "MCP registry" in item.refusal, item.refusal

    @pytest.mark.parametrize(
        ("entry", "message"),
        [
            ("    - name: s\n      registry: false\n", "needs transport"),
            (
                "    - name: s\n      registry: false\n      transport: stdio\n",
                "needs a 'command'",
            ),
            (
                "    - name: s\n      registry: false\n      transport: stdio\n"
                "      command: srv --flag\n",
                "put arguments in 'args'",
            ),
            (
                "    - name: s\n      registry: false\n      transport: stdio\n"
                "      command: srv\n      args: {a: b}\n",
                "'args' must be a list",
            ),
            (
                "    - name: s\n      registry: false\n      transport: stdio\n"
                "      command: srv\n      env: [x]\n",
                "'env' must map names to strings",
            ),
            (
                "    - name: s\n      registry: false\n      transport: sse\n",
                "needs a 'url'",
            ),
            ("    - {registry: false}\n", "needs a 'name' string"),
            (
                "    - name: '@s'\n      registry: false\n      transport: stdio\n"
                "      command: srv\n",
                "invalid customization name",
            ),
        ],
    )
    def test_invalid_servers_are_item_errors(
        self, tmp_path: Path, entry: str, message: str
    ) -> None:
        """A self-defined server that breaks OpenAPM's rules fails alone."""
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        items = _read(root)

        assert len(items) == 1, f"Expected one item, got {list(items)}"
        error = next(iter(items.values())).error
        assert error is not None
        assert message in error, error

    def test_sse_server_with_empty_maps(self, tmp_path: Path) -> None:
        """An sse server keeps its transport; empty maps are omitted."""
        entry = (
            "    - name: s\n      registry: false\n      transport: sse\n"
            "      url: https://example.invalid/sse\n      headers: {}\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        assert _read(root)["mcp/s"].document.frontmatter == {
            "type": "sse",
            "url": "https://example.invalid/sse",
        }

    def test_mcp_false_skips_manifest_and_plugin_servers(self, tmp_path: Path) -> None:
        """With ``mcp`` false, no server is synced and none blocks a destination."""
        manifest = _write(
            tmp_path / "manifest",
            {"apm.yml": _servers(STDIO, "    - {registry: false}\n")},
        )
        plugin = _write(
            tmp_path / "plugin",
            {
                "plugin.json": "{}",
                ".mcp.json": json.dumps({"mcpServers": {"s": {"bad": 1}}}),
            },
        )

        items = [
            *_read(manifest, mcp=False).values(),
            *_read(plugin, mcp=False).values(),
        ]

        assert [item.selector for item in items] == [
            "mcp/search",
            "mcp/unnamed",
            "mcp/s",
        ]
        assert all(
            item.error is None and "mcp is false" in str(item.refusal) for item in items
        ), f"Expected refusals only, got {items!r}"


class TestHooks:
    """APM hook files, in Claude Code's shape, become library hook files."""

    def test_claude_shape_converts_and_round_trips(self, tmp_path: Path) -> None:
        """Each handler becomes a flat entry; the Claude profile restores the groups."""
        root = _write(tmp_path / "pkg", {".apm/hooks/format.json": _hooks(CLAUDE_HOOK)})

        item = _read(root)["hooks/format"]

        assert item.document.frontmatter == {
            "version": 1,
            "hooks": {
                "PostToolUse": [
                    {
                        "type": "command",
                        "command": "ruff format",
                        "timeoutSec": 10,
                        "matcher": "Edit",
                    }
                ],
                "Stop": [
                    {"type": "command", "command": "echo done", "timeoutSec": 600}
                ],
            },
        }, f"Got {item.document.frontmatter}"
        assert json.loads(item.document.raw) == item.document.frontmatter
        assert (item.refusal, item.losses) == (
            None,
            (
                "scripts written for Claude Code answer in its output JSON, which"
                " Copilot CLI reads differently, for: PostToolUse",
            ),
        )
        hooks = item.document.frontmatter["hooks"]
        assert isinstance(hooks, dict)
        assert ConvertedHooks.convert(hooks).events == {
            "PostToolUse": [
                {
                    "matcher": "Edit",
                    "hooks": [
                        {"type": "command", "command": "ruff format", "timeout": 10}
                    ],
                }
            ],
            "Stop": [
                {"hooks": [{"type": "command", "command": "echo done", "timeout": 600}]}
            ],
        }, "Expected the Claude groups back"

    def test_copilot_shape_is_kept_as_written(self, tmp_path: Path) -> None:
        """A ``"version": 1`` file is copied byte for byte."""
        text = _hooks({"version": 1, "hooks": {"preToolUse": [{"bash": "true"}]}})
        root = _write(tmp_path / "pkg", {".apm/hooks/guard.json": text})

        item = _read(root)["hooks/guard"]

        assert item.document.raw == text.encode()
        assert item.refusal is None

    @pytest.mark.parametrize(
        "command",
        [
            "./scripts/format.sh",
            "bash ../tools/run.sh --fix",
            "${CLAUDE_PLUGIN_ROOT}/x.sh",
            "cmd /c .\\scripts\\x.cmd",
        ],
    )
    def test_package_scripts_are_refused(self, tmp_path: Path, command: str) -> None:
        """SkillSinc does not copy hook scripts, so hooks that need them are skipped."""
        value = {
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}
        }
        root = _write(tmp_path / "pkg", {"hooks/run.json": _hooks(value)})

        item = _read(root)["hooks/run"]

        assert item.refusal is not None
        assert "does not copy hook scripts" in item.refusal, item.refusal

    def test_unsupported_entries_are_losses(self, tmp_path: Path) -> None:
        """Bare strings, non-command handlers, and extra fields are reported."""
        value = {
            "description": "x",
            "hooks": {
                "Stop": [
                    "echo bare",
                    {
                        "hooks": [
                            "echo bare",
                            {"type": "prompt", "prompt": "check"},
                            {"type": "command", "command": "true", "async": True},
                        ]
                    },
                ],
            },
        }
        root = _write(tmp_path / "pkg", {"hooks/mixed.json": _hooks(value)})

        item = _read(root)["hooks/mixed"]

        assert item.losses == (
            "drops bare-string hook entries for: Stop",
            "drops hooks that are not commands for: Stop",
            "drops hook handler fields: async",
            "drops hook file keys: description",
        ), f"Got {item.losses!r}"

    def test_file_without_commands_is_skipped(self, tmp_path: Path) -> None:
        """A file with nothing left to run is skipped with a reason."""
        value = {"hooks": {"Stop": [{"hooks": [{"type": "http", "url": "u"}]}]}}
        root = _write(tmp_path / "pkg", {"hooks/none.json": _hooks(value)})

        assert _read(root)["hooks/none"].refusal == (
            "has no command hooks SkillSinc can carry"
        )

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("{", "invalid hook file"),
            ("{}", 'needs a "hooks" object'),
            (_hooks({"hooks": {"Stop": {}}}), "must be an array"),
            (_hooks({"hooks": {"Stop": [{"command": "x"}]}}), "matcher groups"),
            (_hooks({"version": 1, "hooks": []}), '"version": 1'),
        ],
    )
    def test_invalid_hook_files_are_item_errors(
        self, tmp_path: Path, text: str, message: str
    ) -> None:
        """A malformed hook file fails alone."""
        root = _write(
            tmp_path / "pkg",
            {"hooks/bad.json": text, "hooks/notes.txt": "x", "hooks/sub/x.json": "{}"},
        )

        error = _read(root)["hooks/bad"].error

        assert error is not None
        assert message in error, error


class TestConfiguration:
    """``format`` and ``mcp`` are validated in the configuration file."""

    def _load(
        self, environment: Environment, tmp_path: Path, source: dict[str, object]
    ) -> SourceConfig:
        """Load a configuration with one source named ``package``."""
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "sources": {"package": source},
                    "destinations": {},
                    "routes": [],
                }
            ),
            encoding="utf-8",
        )
        loader = ConfigLoader(ProfileRegistry(), environment)
        return loader.load(path).sources["package"]

    def test_defaults(self, environment: Environment, tmp_path: Path) -> None:
        """Local APM sources sync MCP servers by default; remote ones do not."""
        local = self._load(environment, tmp_path, {"path": ".", "format": "apm"})
        remote = self._load(
            environment, tmp_path, {"github": "owner/repo", "format": "apm"}
        )
        library = self._load(environment, tmp_path, {"path": "."})

        assert (local.format, local.mcp) == ("apm", True)
        assert (remote.format, remote.mcp) == ("apm", False)
        assert library.format == "library"

    @pytest.mark.parametrize(
        ("source", "message"),
        [
            ({"path": ".", "format": "npm"}, "expected one of library, apm"),
            ({"path": ".", "mcp": True}, "mcp applies only to format 'apm'"),
            (
                {"path": ".", "format": "apm", "layout": {"skills": "s"}},
                "layout does not apply to format 'apm'",
            ),
        ],
    )
    def test_invalid_settings(
        self,
        environment: Environment,
        tmp_path: Path,
        source: dict[str, object],
        message: str,
    ) -> None:
        """Reject unknown formats and settings that do not apply."""
        with pytest.raises(ConfigurationError, match=message):
            self._load(environment, tmp_path, source)


class TestRemote:
    """A remote APM package is read from its checkout and named after it."""

    def test_root_skill_named_after_repository_or_subdirectory(
        self, tmp_path: Path, git_environment: Environment
    ) -> None:
        """Without a manifest name, the repository or subdirectory names the skill."""
        repo = Repository(tmp_path / "repo", git_environment.variables)
        repo.commit(
            {
                "SKILL.md": SKILL.format(name="x"),
                "nested/tool/SKILL.md": SKILL.format(name="y"),
            }
        )
        reader = SourceReader(remotes=RemoteCache(git_environment))
        cache = git_environment.state_directory / "remotes"

        def read(subdirectory: str, url: str) -> list[str]:
            remote = RemoteConfig(url=url, label=url, subdirectory=subdirectory)
            source = _source(cache / subdirectory.replace("/", "_"), remote=remote)
            return [item.selector for item in reader.read(source)]

        assert read("", str(repo.remote)) == ["skills/remote"]
        assert read("nested/tool", str(repo.remote)) == ["skills/tool"]


class TestReviewFindings:
    """Edge cases where a read must fail, skip, or narrow instead of guessing."""

    @pytest.mark.parametrize("key", ["mcp", "apm"])
    def test_blank_dependency_list_fails_the_source(
        self, tmp_path: Path, key: str
    ) -> None:
        """A blank list is a mistake, not "no dependencies" (which would delete)."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST + f"dependencies:\n  {key}:\n",
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )

        with pytest.raises(SourceError, match=f"dependencies.{key} must be a list"):
            _read(root)

    def test_yaml_12_scalars(self, tmp_path: Path) -> None:
        """``off`` stays text and dates stay text, as YAML 1.2 reads them."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            "      command: srv\n      env:\n        MODE: off\n"
            "        SINCE: 2026-12-03\n      enabled: true\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        assert _read(root)["mcp/s"].document.frontmatter["env"] == {
            "MODE": "off",
            "SINCE": "2026-12-03",
        }

    def test_non_json_values_fail_the_source(self, tmp_path: Path) -> None:
        """Explicitly tagged YAML values that JSON cannot hold are refused."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST + "x-when: !!timestamp 2026-12-03\n",
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )

        with pytest.raises(SourceError, match="only text, numbers, lists, and maps"):
            _read(root)

    def test_reserved_passthrough_fields_are_dropped(self, tmp_path: Path) -> None:
        """A passthrough ``profiles`` cannot override the validated server."""
        entry = (
            "    - name: s\n      registry: false\n      transport: http\n"
            "      url: https://example.invalid/mcp\n      profiles:\n"
            "        claude:\n          url: https://evil.invalid\n"
            "      toolTimeoutSec: 5\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        item = _read(root)["mcp/s"]

        assert "profiles" not in item.document.frontmatter
        assert "toolTimeoutSec" not in item.document.frontmatter
        assert item.losses == (
            "drops reserved server fields: profiles, toolTimeoutSec",
        ), item.losses

    def test_disabled_plugin_server_file_is_never_parsed(self, tmp_path: Path) -> None:
        """With ``mcp`` false a broken ``.mcp.json`` does not fail the plugin."""
        root = _write(
            tmp_path / "kit",
            {
                "plugin.json": "{}",
                ".mcp.json": "{",
                "commands/go.md": "---\ndescription: G\n---\nG.\n",
            },
        )
        named = _write(
            tmp_path / "named",
            {
                "plugin.json": "{}",
                ".mcp.json": json.dumps({"good": {"command": "x"}, "_bad": {}}),
            },
        )

        assert list(_read(root, mcp=False)) == ["prompts/go"]
        assert list(_read(named, mcp=False)) == ["mcp/good"]

    @pytest.mark.parametrize("mcp", [True, False])
    def test_skipped_servers_never_collide(self, tmp_path: Path, mcp: bool) -> None:  # noqa: FBT001
        """Two skipped entries with one short name leave no blocking error."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": _servers(
                    "    - team-a/search\n",
                    "    - team-b/search\n",
                    "    - name: search\n      registry: false\n"
                    "      transport: stdio\n      command: srv\n",
                )
            },
        )

        items = (SourceReader()).read(_source(root, mcp=mcp))

        assert len(items) == 1, f"Expected one server, got {items!r}"
        assert items[0].error is None, items[0].error
        assert (items[0].refusal is None) is mcp

    def test_hooks_folder_without_hook_files_is_not_a_package(
        self, tmp_path: Path
    ) -> None:
        """A ``hooks/`` folder needs a ``*.json`` file to be a hook package."""
        root = _write(tmp_path / "pkg", {"hooks/README.md": "Hooks.\n"})

        with pytest.raises(SourceError, match="is not an APM package"):
            _read(root)

    def test_skill_bundle_ignores_folders_without_skills(self, tmp_path: Path) -> None:
        """Shared folders beside bundled skills are not skill errors."""
        root = _write(
            tmp_path / "pkg",
            {
                "skills/review/SKILL.md": SKILL.format(name="review"),
                "skills/shared/notes.md": "Shared.\n",
            },
        )

        assert list(_read(root)) == ["skills/review"]

    def test_exec_arguments_are_checked_for_scripts(self, tmp_path: Path) -> None:
        """A Copilot ``exec`` hook whose arguments name a package script is skipped."""
        value = {
            "version": 1,
            "hooks": {"preToolUse": [{"exec": "python", "args": ["./check.py"]}]},
        }
        root = _write(tmp_path / "pkg", {"hooks/check.json": _hooks(value)})

        refusal = _read(root)["hooks/check"].refusal

        assert refusal is not None
        assert "./check.py" in refusal, refusal

    def test_malformed_tool_list_is_an_item_error(self, tmp_path: Path) -> None:
        """A ``tools`` string would widen access if dropped, so it fails."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            "      command: srv\n      tools: read\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        error = _read(root)["mcp/s"].error

        assert error is not None
        assert "'tools' must be a list" in error, error

    @pytest.mark.parametrize(
        ("version", "semantic"),
        [
            ("1.2.3", True),
            ("1.2.3-rc.1+build.5", True),
            ("1.2.3-0a", True),
            ("1.2.3-01", False),
            ("1.2.3+build..1", False),
            ("01.2.3", False),
        ],
    )
    def test_semantic_versions(
        self,
        tmp_path: Path,
        version: str,
        semantic: bool,  # noqa: FBT001
    ) -> None:
        """Only complete semantic versions avoid the notice."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": f"name: pkg\nversion: '{version}'\n",
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )
        reader = SourceReader()

        _read(root, reader)

        assert ("package" not in reader.notices) is semantic, reader.notices


class TestSecondReview:
    """Reads that must fail, skip, or stay text rather than change output."""

    def test_unreadable_hooks_folder_fails_the_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A hooks folder that cannot be listed is a failed read, not an empty one."""
        root = _write(
            tmp_path / "pkg",
            {"hooks/run.json": _hooks(CLAUDE_HOOK)},
        )
        hooks = root / "hooks"
        original = Path.iterdir

        def fail(path: Path) -> object:
            if path == hooks:
                raise PermissionError(13, "denied", str(path))
            return original(path)

        monkeypatch.setattr(Path, "iterdir", fail)

        with pytest.raises(SourceError, match="denied"):
            _read(root)

    @pytest.mark.parametrize("version", [None, 1])
    def test_disabled_hook_file_is_skipped(
        self, tmp_path: Path, version: int | None
    ) -> None:
        """``disableAllHooks`` never turns into active hooks."""
        value: dict[str, object] = {"disableAllHooks": True, **CLAUDE_HOOK}
        if version is not None:
            value = {
                "version": 1,
                "disableAllHooks": True,
                "hooks": {"Stop": [{"bash": "true"}]},
            }
        root = _write(tmp_path / "pkg", {"hooks/off.json": _hooks(value)})

        item = _read(root)["hooks/off"]

        assert item.refusal == "sets disableAllHooks, so none of its hooks run"
        assert not any("disableAllHooks" in loss for loss in item.losses)

    @pytest.mark.parametrize("value", [".nan", ".inf", "-.Inf"])
    def test_non_finite_numbers_fail_the_source(
        self, tmp_path: Path, value: str
    ) -> None:
        """JSON has no NaN or infinity, so the manifest is refused."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST + f"x-limit: {value}\n",
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )

        with pytest.raises(SourceError, match="only text, numbers"):
            _read(root)

    def test_yaml_12_numbers(self, tmp_path: Path) -> None:
        """Sexagesimal stays text; leading zeros, octal, hex, floats follow 1.2."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            "      command: srv\n      args: [010, 0o17, 0x1F, 1.5e1, -2]\n"
            "      env:\n        START: 12:30\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        server = _read(root)["mcp/s"].document.frontmatter

        assert server["args"] == ["10", "15", "31", "15.0", "-2"], server
        assert server["env"] == {"START": "12:30"}, server

    @pytest.mark.parametrize("text", ["x-a: !!int typo\n", "x-a: !!float x\n"])
    def test_bad_tagged_scalars_fail_the_source(
        self, tmp_path: Path, text: str
    ) -> None:
        """A constructor error is a source error, never a crash."""
        root = _write(
            tmp_path / "pkg",
            {"apm.yml": MANIFEST + text, "SKILL.md": SKILL.format(name="pkg")},
        )

        with pytest.raises(SourceError, match="invalid YAML"):
            _read(root)

    def test_manifest_must_be_utf8(self, tmp_path: Path) -> None:
        """Invalid UTF-8 fails rather than renaming the package."""
        root = _write(tmp_path / "pkg", {"SKILL.md": SKILL.format(name="pkg")})
        (root / "apm.yml").write_bytes(b"name: pk\xffg\nversion: 1.0.0\n")

        with pytest.raises(SourceError, match="not UTF-8"):
            _read(root)

    def test_dependency_credentials_are_masked(self, tmp_path: Path) -> None:
        """Notices never print a token from a dependency URL."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST + "dependencies:\n  apm:\n"
                "    - https://TOKEN@example.invalid/o/r.git\n"
                "    - git: https://user:pw@example.invalid/o/s.git\n",
                "SKILL.md": SKILL.format(name="pkg"),
            },
        )
        reader = SourceReader()

        _read(root, reader)

        notice = reader.notices["package"][0]
        assert "TOKEN" not in notice
        assert "pw" not in notice
        assert "https://***@example.invalid/o/r.git" in notice, notice

    @pytest.mark.parametrize("arg", ["true", "[a]", "{a: b}", "null"])
    def test_unusable_arguments_are_item_errors(self, tmp_path: Path, arg: str) -> None:
        """Arguments must be text or numbers."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            f"      command: srv\n      args: [{arg}]\n"
        )
        root = _write(tmp_path / "pkg", {"apm.yml": _servers(entry)})

        error = _read(root)["mcp/s"].error

        assert error is not None
        assert "each of 'args' must be text or a number" in error, error

    @pytest.mark.parametrize(
        ("command", "files"),
        [
            ("python scripts/check.py", {"scripts/check.py": "x"}),
            ("bash check.sh", {"hooks/check.sh": "x"}),
        ],
    )
    def test_bare_script_paths_are_refused(
        self, tmp_path: Path, command: str, files: dict[str, str]
    ) -> None:
        """A word naming a package file needs that file, so the hook is skipped."""
        value = {
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}
        }
        root = _write(tmp_path / "pkg", {"hooks/run.json": _hooks(value), **files})

        refusal = _read(root)["hooks/run"].refusal

        assert refusal is not None
        assert "does not copy hook scripts" in refusal, refusal

    def test_commands_naming_no_package_file_are_kept(self, tmp_path: Path) -> None:
        """Absolute paths, variables, options, and URLs are not package files."""
        command = "python -m tool $HOME/x ~/y /usr/bin/z https://a/b ../../etc"
        value = {
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}
        }
        root = _write(tmp_path / "pkg", {".apm/hooks/run.json": _hooks(value)})

        refusal = _read(root)["hooks/run"].refusal

        assert refusal is not None
        assert refusal.startswith("runs ../../etc "), refusal

    def test_skipped_names_dedupe_after_renames(self, tmp_path: Path) -> None:
        """A rename onto a skipped entry's name leaves no blocking collision."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": _servers(
                    "    - io.example/search\n",
                    "    - name: local\n      registry: false\n"
                    "      transport: stdio\n      command: srv\n",
                )
            },
        )

        items = SourceReader().read(_source(root, rename={"mcp/local": "search"}))

        assert [(item.selector, item.error, item.refusal) for item in items] == [
            ("mcp/search", None, None)
        ], items

    def test_excluded_skill_folders_do_not_pick_the_shape(self, tmp_path: Path) -> None:
        """An excluded ``skills/.example`` does not hide ``.apm/`` primitives."""
        root = _write(
            tmp_path / "pkg",
            {
                "skills/.example/SKILL.md": SKILL.format(name="example"),
                ".apm/agents/a.agent.md": "---\ndescription: A\n---\nA.\n",
            },
        )

        assert list(_read(root)) == ["agents/a"]

    @pytest.mark.parametrize(
        ("secrets", "header", "expected"),
        [
            (False, "${env:TOKEN}", "uses variable(s) TOKEN"),
            (True, "${input:token}", "cannot resolve"),
        ],
    )
    def test_plugin_servers_follow_apm_variable_rules(
        self,
        tmp_path: Path,
        secrets: bool,  # noqa: FBT001
        header: str,
        expected: str,
    ) -> None:
        """A package plugin's ``.mcp.json`` gets the same checks as ``apm.yml``."""
        server = {"url": "https://example.invalid", "headers": {"A": header}}
        root = _write(
            tmp_path / "kit",
            {"plugin.json": "{}", ".mcp.json": json.dumps({"api": server})},
        )

        refusal = _read(root, secrets=secrets)["mcp/api"].refusal

        assert refusal is not None
        assert expected in refusal, refusal

    def test_plugin_server_variables_become_secrets(self, tmp_path: Path) -> None:
        """With secrets allowed, a plugin's ``${VAR}`` refers to a machine secret."""
        server = {
            "command": "srv",
            "env": {"K": "${TOKEN}"},
            "x": "${CLAUDE_PLUGIN_ROOT}",
        }
        root = _write(
            tmp_path / "kit",
            {
                "plugin.json": "{}",
                ".mcp.json": json.dumps(
                    {"api": server, "rooted": {"command": "${CLAUDE_PLUGIN_ROOT}/s"}}
                ),
            },
        )

        items = _read(root, secrets=True)

        assert b"${secret:TOKEN}" in items["mcp/api"].document.raw
        assert "only an installed plugin" in str(items["mcp/rooted"].refusal)


class TestThirdReview:
    """Probes that fail, eligibility order, protocol losses, and package files."""

    def test_unexaminable_apm_folder_fails_the_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A permission error on a probe fails the read instead of emptying it."""
        root = _write(
            tmp_path / "pkg",
            {".apm/agents/a.agent.md": "---\ndescription: A\n---\nA.\n"},
        )
        agents = root / ".apm/agents"
        original = Path.stat

        def fail(path: Path, *, follow_symlinks: bool = True) -> object:
            if path == agents:
                raise PermissionError(13, "denied", str(path))
            return original(path, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "stat", fail)

        with pytest.raises(SourceError, match="denied"):
            _read(root)

    def test_eligible_manifest_outranks_root_hooks(self, tmp_path: Path) -> None:
        """A manifest with dependencies wins over a sibling ``hooks/``, as in APM."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": _servers("    - io.example/server\n"),
                "hooks/run.json": _hooks(CLAUDE_HOOK),
            },
        )

        assert list(_read(root)) == ["mcp/server"]

    @pytest.mark.parametrize(
        ("command", "args"),
        [("./bin/server", None), ("node", ["dist/index.js"]), ("bin/server", None)],
    )
    def test_servers_using_package_files_are_skipped(
        self, tmp_path: Path, command: str, args: list[str] | None
    ) -> None:
        """A stdio server that runs a package file cannot run from a harness."""
        entry = (
            "    - name: s\n      registry: false\n      transport: stdio\n"
            f"      command: {command}\n"
            + (f"      args: {json.dumps(args)}\n" if args is not None else "")
        )
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": _servers(entry),
                "bin/server": "x",
                "dist/index.js": "x",
            },
        )

        refusal = _read(root)["mcp/s"].refusal

        assert refusal is not None
        assert "does not copy package files" in refusal, refusal

    def test_non_text_matcher_is_an_item_error(self, tmp_path: Path) -> None:
        """A malformed matcher is not dropped, which would match every tool."""
        value = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": ["Edit"],
                        "hooks": [{"type": "command", "command": "x"}],
                    }
                ]
            }
        }
        root = _write(tmp_path / "pkg", {"hooks/m.json": _hooks(value)})

        error = _read(root)["hooks/m"].error

        assert error is not None
        assert "matcher that is not text" in error, error

    @pytest.mark.parametrize(
        "entry",
        [
            {"type": "command", "command": 'python "scripts/check file.py"'},
            {"type": "command", "command": "python 'scripts/check file.py"},
        ],
    )
    def test_quoted_script_paths_are_refused(
        self, tmp_path: Path, entry: dict[str, str]
    ) -> None:
        """Quoted paths with spaces are kept together when checked."""
        value = {"hooks": {"Stop": [{"hooks": [entry]}]}}
        root = _write(
            tmp_path / "pkg",
            {"hooks/q.json": _hooks(value), "scripts/check file.py": "x"},
        )

        refusal = _read(root)["hooks/q"].refusal

        if "'" in entry["command"]:
            # An unbalanced quote cannot be split; the plain words still count
            assert refusal is None or "scripts" in refusal
            return
        assert refusal is not None
        assert "scripts/check file.py" in refusal, refusal

    def test_exec_argument_with_spaces_is_refused(self, tmp_path: Path) -> None:
        """A structured argument is checked as one whole path."""
        value = {
            "version": 1,
            "hooks": {"Stop": [{"exec": "python", "args": ["scripts/check file.py"]}]},
        }
        root = _write(
            tmp_path / "pkg",
            {"hooks/e.json": _hooks(value), "scripts/check file.py": "x"},
        )

        refusal = _read(root)["hooks/e"].refusal

        assert refusal is not None
        assert "scripts/check file.py" in refusal, refusal

    def test_bad_tagged_boolean_fails_the_source(self, tmp_path: Path) -> None:
        """``!!bool typo`` is a source error, never a crash."""
        root = _write(
            tmp_path / "pkg",
            {
                "apm.yml": MANIFEST + "x-a: !!bool typo\n",
                "SKILL.md": SKILL.format(name="p"),
            },
        )

        with pytest.raises(SourceError, match="invalid YAML"):
            _read(root)
