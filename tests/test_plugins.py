"""Copied plugins and the open Agent Plugins format (decision 0039)."""

from __future__ import annotations

import errno
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from tests.conftest import Builder, Sandbox

from skillsinc.config import ConfigLoader, RouteConfig, SourceConfig
from skillsinc.exceptions import ConfigurationError, SourceError
from skillsinc.manifest import Manifest, ManifestStore
from skillsinc.models import Customization, Kind, Support
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.sources import SourceReader

CLAUDE = ".claude-plugin/plugin.json"
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
OPEN = json.dumps({"$schema": SCHEMA, "name": "kit"})
SKILL = "---\ndescription: Deploy\n---\nGo.\n"
MOD = {
    CLAUDE: '{"name": "kit", "userConfig": {}}',
    "hooks/hooks.json": "{}",
    "hooks/register.tsx": 'run("${CLAUDE_PLUGIN_ROOT}")\n',
    "INTENT.md": "Private.\n",
    ".cache/x": "x",
}
KIT = {CLAUDE: '{"name": "kit"}', "skills/deploy/SKILL.md": SKILL}


def write(root: Path, files: dict[str, str], *, name: str = "kit") -> Path:
    """Write a plugin directory under ``root/plugins``."""
    directory = root / "plugins" / name
    for relative, content in files.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return directory


def configure(
    sandbox: Sandbox,
    destinations: dict[str, dict[str, str]],
    routes: list[dict[str, object]],
    source: dict[str, object] | None = None,
) -> None:
    """Write a configuration whose routes default to the library and every target."""
    config = {
        "version": 1,
        "sources": {"library": {"path": sandbox.library.as_posix(), **(source or {})}},
        "destinations": destinations,
        "routes": [
            {"sources": ["library"], "destinations": list(destinations), **route}
            for route in routes
        ],
    }
    sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
    sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")


def claude(sandbox: Sandbox) -> dict[str, dict[str, str]]:
    """Return one Claude Code destination at the sandbox root."""
    return {"target": {"profile": "claude", "path": sandbox.root.as_posix()}}


def tree(root: Path) -> set[str]:
    """Return every file under ``root`` as relative paths."""
    return {
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    }


COPY: dict[str, object] = {"plugins": "copy", "include": ["plugins/kit"]}


class TestReadingFolders:
    """A source whose plugins are copied also offers each folder as one item."""

    @staticmethod
    def folder(source: SourceConfig) -> Customization:
        """Return the only copied plugin of ``source``."""
        items = SourceReader().read(replace(source, copies=True))
        found = [item for item in items if item.kind is Kind.PLUGIN]
        assert len(found) == 1, f"Expected one plugin folder, got {items!r}"
        return found[0]

    def test_only_a_copying_source_offers_the_folder(self, tmp_path: Path) -> None:
        """Without a copying route, reading a plugin is exactly as before."""
        write(tmp_path, KIT)

        items = SourceReader().read(Builder.source(tmp_path))

        assert [item.selector for item in items] == ["skills/deploy"], (
            f"Expected expanded items only, got {items!r}"
        )

    def test_keeps_essential_hidden_files(self, tmp_path: Path) -> None:
        """Manifests and server files arrive; caches and authoring notes do not."""
        write(tmp_path, {**MOD, ".mcp.json": "{}", ".lsp.json": "{}"})

        item = self.folder(Builder.source(tmp_path))

        assert [asset.path for asset in item.assets] == [
            "kit/.claude-plugin/plugin.json",
            "kit/.lsp.json",
            "kit/.mcp.json",
            "kit/hooks/hooks.json",
            "kit/hooks/register.tsx",
        ], f"Expected the plugin without excluded files, got {item!r}"
        assert (item.refusal, item.losses) == (None, ()), (
            f"Expected no refusal or loss for a copied plugin, got {item!r}"
        )

    def test_restored_files_are_not_reported_as_withheld(self, tmp_path: Path) -> None:
        """A hidden folder that is partly copied reports only its other files."""
        write(
            tmp_path,
            {
                CLAUDE: '{"name": "kit"}',
                ".mcp.json": "{}",
                ".github/plugin/plugin.json": '{"name": "kit"}',
                ".github/workflows/ci.yml": "ci",
                ".vscode/settings.json": "{}",
                ".top": "x",
            },
        )

        item = self.folder(replace(Builder.source(tmp_path), exclude=(".*",)))

        assert [file.path for file in item.withheld] == [
            ".github/workflows/ci.yml",
            ".top",
            ".vscode/",
        ], f"Expected only what was left out, got {item.withheld!r}"

    @pytest.mark.parametrize(
        "manifest",
        [
            "plugin.json",
            ".codex-plugin/plugin.json",
            ".cursor-plugin/plugin.json",
            ".plugin/plugin.json",
            ".github/plugin/plugin.json",
        ],
    )
    def test_accepts_any_known_manifest(self, tmp_path: Path, manifest: str) -> None:
        """Copying does not depend on one vendor's manifest location."""
        write(tmp_path, {manifest: '{"name": "kit"}'})

        item = self.folder(Builder.source(tmp_path))

        assert (item.refusal, [asset.path for asset in item.assets]) == (
            None,
            [f"kit/{manifest}"],
        ), f"Expected the plugin accepted, got {item!r}"

    def test_refuses_a_folder_without_a_manifest(self, tmp_path: Path) -> None:
        """No harness would load it, so copying it would only look successful."""
        write(tmp_path, {"skills/deploy/SKILL.md": SKILL})

        item = self.folder(Builder.source(tmp_path))

        assert "has no plugin manifest" in (item.refusal or ""), (
            f"Expected a missing-manifest refusal, got {item!r}"
        )

    @pytest.mark.parametrize("path", [".mcp.json", "mcp.json", CLAUDE])
    def test_refuses_unresolved_secrets(self, tmp_path: Path, path: str) -> None:
        """A byte-for-byte copy would hand the harness a literal placeholder."""
        text = '{"mcpServers": {"a": {"command": "a", "env": {"K": "${secret:K}"}}}}'
        write(tmp_path, {"plugin.json": "{}", path: text})
        source = replace(Builder.source(tmp_path), exclude=())

        assert f"in {path}" in (self.folder(source).refusal or ""), (
            f"Expected the secret in {path} refused"
        )

    def test_apm_package_respects_the_mcp_switch(self, tmp_path: Path) -> None:
        """Copying may not deliver servers the source's ``mcp`` keeps out."""
        for name, text in {
            "plugin.json": '{"name": "kit"}',
            ".mcp.json": '{"api": {"command": "api"}}',
        }.items():
            (tmp_path / name).write_text(text)
        source = replace(Builder.source(tmp_path), format="apm")

        allowed = self.folder(source)
        refused = self.folder(replace(source, mcp=False))

        assert allowed.refusal is None, f"Expected a copy, got {allowed!r}"
        assert "mcp" in (refused.refusal or ""), f"Expected refusal, got {refused!r}"

    def test_remote_library_may_copy_servers(self, tmp_path: Path) -> None:
        """``mcp`` governs APM packages only, though every remote defaults it off."""
        write(tmp_path, {**KIT, ".mcp.json": '{"api": {"command": "api"}}'})

        item = self.folder(replace(Builder.source(tmp_path), mcp=False))

        assert item.refusal is None, f"Expected a copy, got {item!r}"

    @pytest.mark.parametrize(
        "files",
        [
            {"MCP.json": "{}"},
            {CLAUDE: '{"mcp\\u0053ervers": {}}'},
            {CLAUDE: '{"mcpServers": {},}'},
        ],
    )
    def test_odd_spellings_do_not_bypass_the_mcp_switch(
        self, tmp_path: Path, files: dict[str, str]
    ) -> None:
        """Letter case, JSON escapes, and broken JSON all count as servers."""
        for name, text in {"plugin.json": '{"name": "kit"}', **files}.items():
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        source = replace(Builder.source(tmp_path), format="apm", mcp=False)

        item = self.folder(source)

        assert "mcp" in (item.refusal or ""), f"Expected refusal, got {item!r}"

    @pytest.mark.parametrize(
        "number", ["0.123456789012345678901", "9" * 5000, "1 /* a comment */"]
    )
    def test_unusual_json_does_not_bypass_the_mcp_switch(
        self, tmp_path: Path, number: str
    ) -> None:
        """The check reads any JSON a harness might, whatever Python thinks of it."""
        text = f'{{"name": "kit", "mcp\\u0053ervers": {{}}, "x": {number}}}'
        path = tmp_path / CLAUDE
        path.parent.mkdir()
        path.write_text('{"name": "kit"}')
        (tmp_path / ".codex-plugin").mkdir()
        (tmp_path / ".codex-plugin/plugin.json").write_text(text)
        source = replace(Builder.source(tmp_path), format="apm", mcp=False)

        item = self.folder(source)

        assert "mcp" in (item.refusal or ""), f"Expected refusal, got {item!r}"

    @pytest.mark.parametrize(
        "folder", [".", "${CLAUDE_PLUGIN_ROOT}", "${CLAUDE_PLUGIN_ROOT}/"]
    )
    def test_secret_in_a_relocated_server_file_is_refused(
        self, tmp_path: Path, folder: str
    ) -> None:
        """A server file the manifest names is checked like ``.mcp.json``."""
        manifest = {"name": "kit", "mcpServers": f"{folder}/config/servers.json"}
        text = '{"a": {"command": "a", "env": {"K": "${secret:K}"}}}'
        write(tmp_path, {CLAUDE: json.dumps(manifest), "config/servers.json": text})

        item = self.folder(Builder.source(tmp_path))

        assert "in config/servers.json" in (item.refusal or ""), (
            f"Expected refusal, got {item!r}"
        )

    def test_secret_in_a_server_file_that_is_not_an_object_is_refused(
        self, tmp_path: Path
    ) -> None:
        """The check does not depend on the file's shape."""
        write(tmp_path, {CLAUDE: '{"name": "kit"}', ".mcp.json": '["${secret:K}"]'})

        item = SourceReader()._folder(
            Builder.source(tmp_path), tmp_path / "plugins/kit", "kit"
        )

        assert "in .mcp.json" in (item.refusal or ""), f"Expected refusal, got {item!r}"

    def test_escaped_secret_is_refused(self, tmp_path: Path) -> None:
        """The check reads decoded JSON, as the harness will."""
        text = '{"mcpServers": {"a": {"command": "\\u0024{secret:K}"}}}'
        write(tmp_path, {**KIT, ".mcp.json": text})

        item = self.folder(Builder.source(tmp_path))

        assert "uses ${secret:NAME}" in (item.refusal or ""), (
            f"Expected refusal, got {item!r}"
        )

    def test_manifest_found_under_another_case_is_kept_once(
        self, tmp_path: Path
    ) -> None:
        """Where ``plugin.json`` opens ``Plugin.json``, the usual name is written."""
        root = write(tmp_path, {"Plugin.json": '{"name": "kit"}'})
        name = "plugin.json" if (root / "plugin.json").is_file() else "Plugin.json"

        item = self.folder(Builder.source(tmp_path))

        assert [asset.path for asset in item.assets] == [f"kit/{name}"], (
            f"Expected one manifest, got {item!r}"
        )

    def test_canonical_manifest_replaces_another_case(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Imitate a case-insensitive file system on every platform."""
        root = write(tmp_path, {"Plugin.json": '{"name": "kit"}'})
        monkeypatch.setattr(
            "skillsinc.sources._probe",
            lambda path, *, folder: path == root / "plugin.json" and not folder,
        )
        read = SourceReader._asset
        monkeypatch.setattr(
            SourceReader,
            "_asset",
            staticmethod(lambda _, relative: read(root / "Plugin.json", relative)),
        )

        item = SourceReader()._folder(Builder.source(tmp_path), root, "kit")

        assert [asset.path for asset in item.assets] == ["kit/plugin.json"], (
            f"Expected the usual name, got {item!r}"
        )

    @pytest.mark.parametrize("name", ["CON", "nul.txt", "kit."])
    def test_refuses_names_windows_cannot_create(
        self, tmp_path: Path, name: str
    ) -> None:
        """An APM manifest can name a folder no checkout could hold."""
        (tmp_path / "plugin.json").write_text(json.dumps({"name": name}))

        item = self.folder(replace(Builder.source(tmp_path), format="apm"))

        assert "Windows cannot use" in (item.refusal or ""), (
            f"Expected {name} refused, got {item!r}"
        )

    def test_relocated_components_stop_only_expansion(self, tmp_path: Path) -> None:
        """A manifest SkillSinc cannot expand is still fine to copy."""
        write(tmp_path, {CLAUDE: '{"name": "kit", "skills": "./s"}'})
        source = Builder.source(tmp_path)

        item = self.folder(source)

        assert "move skills into" in (item.unexpanded or ""), (
            f"Expected the expansion failure recorded, got {item!r}"
        )
        with pytest.raises(SourceError, match="move skills into"):
            SourceReader().read(source)


class TestPortableFormat:
    """Agent Plugins 1.x packages expand like Claude Code's layout."""

    @staticmethod
    def read(root: Path) -> dict[str, Customization]:
        """Return the expanded items of ``root`` by selector."""
        items = SourceReader().read(Builder.source(root))
        return {item.selector: item for item in items}

    def test_expands_skills_and_servers(self, tmp_path: Path) -> None:
        """Skills and ``mcp.json`` servers become lossless library items."""
        servers = {
            "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
            "mcpServers": {
                "local": {"type": "stdio", "command": "npx", "args": ["-y", "x"]},
                "remote": {"type": "streamable-http", "url": "https://x"},
            },
        }
        write(
            tmp_path,
            {
                "plugin.json": OPEN,
                "mcp.json": json.dumps(servers),
                "skills/deploy/SKILL.md": SKILL,
                "skills/shared/notes.md": "Not a skill.\n",
            },
        )

        items = self.read(tmp_path)

        assert {key: item.losses for key, item in items.items()} == {
            "mcp/local": (),
            "mcp/remote": (),
            "skills/deploy": (),
        }, f"Expected three lossless items, got {items!r}"
        assert items["mcp/remote"].document.frontmatter == {
            "type": "http",
            "url": "https://x",
        }, f"Expected the library's transport name, got {items['mcp/remote']!r}"

    def test_reports_client_specific_parts(self, tmp_path: Path) -> None:
        """Extensions are not portable, and unknown keys never relocate skills."""
        manifest = {
            "$schema": SCHEMA,
            "name": "kit",
            "skills": "./elsewhere",
            "extensions": {"com.example": {}},
        }
        write(
            tmp_path,
            {
                "plugin.json": json.dumps(manifest),
                "com.example/hooks.json": "{}",
                "skills/deploy/SKILL.md": SKILL,
            },
        )

        items = self.read(tmp_path)

        assert items["skills/deploy"].losses == (
            "plugin 'kit' also has manifest key skills, manifest key extensions,"
            " com.example/, which is not synced",
        ), f"Expected each unsynced part named, got {items!r}"

    @pytest.mark.parametrize(
        ("server", "reason"),
        [
            ({"command": "./bin/api"}, "runs ./bin/api from inside its plugin"),
            ({"command": "node", "args": ["srv.js"]}, "runs srv.js from inside"),
            (
                {"command": "api", "env": {"D": "${PLUGIN_DATA}/x"}},
                "refers to ${PLUGIN_DATA}",
            ),
        ],
    )
    def test_refuses_servers_that_need_the_folder(
        self, tmp_path: Path, server: dict[str, object], reason: str
    ) -> None:
        """An expanded server has no plugin folder to run from."""
        text = json.dumps({"mcpServers": {"api": server}})
        write(tmp_path, {"plugin.json": OPEN, "mcp.json": text, "srv.js": ""})

        items = self.read(tmp_path)

        assert reason in (items["mcp/api"].refusal or ""), (
            f"Expected {reason!r}, got {items!r}"
        )

    @pytest.mark.parametrize("name", ["mcp.json", ".mcp.json"])
    def test_plugin_variable_in_an_apm_package_is_not_a_secret(
        self, tmp_path: Path, name: str
    ) -> None:
        """``${PLUGIN_ROOT}`` keeps its meaning where ``${VAR}`` names a secret."""
        server = {"command": "api", "args": ["${PLUGIN_ROOT}"]}
        (tmp_path / "plugin.json").write_text(OPEN)
        (tmp_path / name).write_text(json.dumps({"mcpServers": {"api": server}}))

        items = SourceReader().read(replace(Builder.source(tmp_path), format="apm"))

        assert [item.refusal for item in items] == [
            "refers to ${PLUGIN_ROOT}, which only an installed plugin resolves"
        ], f"Expected the plugin variable refused, got {items!r}"

    @pytest.mark.parametrize("name", ["mcp.json", ".mcp.json", "SKILL.md", "deploy"])
    def test_unreadable_file_fails_the_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """A file that cannot be examined is not an absent one."""
        write(tmp_path, {"plugin.json": OPEN, "skills/deploy/SKILL.md": SKILL})
        stat = Path.stat

        def denied(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
            if path.name == name:
                raise PermissionError(name)
            return stat(path, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "stat", denied)

        with pytest.raises(SourceError, match=name):
            self.read(tmp_path)

    def test_looping_link_is_not_an_absent_item(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Its output would otherwise be deleted."""
        write(tmp_path, {"plugin.json": OPEN, "skills/deploy/SKILL.md": SKILL})
        stat = Path.stat

        def looping(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
            if path.name == "deploy":
                raise OSError(errno.ELOOP, "Too many levels of symbolic links")
            return stat(path, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "stat", looping)

        with pytest.raises(SourceError, match="symbolic links"):
            self.read(tmp_path)

    def test_server_file_needs_its_container(self, tmp_path: Path) -> None:
        """Unlike ``.mcp.json``, the open format has no bare server map."""
        write(tmp_path, {"plugin.json": OPEN, "mcp.json": '{"a": {"command": "a"}}'})

        with pytest.raises(SourceError, match="'mcpServers' must be a JSON object"):
            self.read(tmp_path)

    def test_manifest_name_must_match(self, tmp_path: Path) -> None:
        """The open manifest is checked like Claude Code's."""
        write(tmp_path, {"plugin.json": OPEN}, name="other")

        with pytest.raises(SourceError, match="differs from directory name 'other'"):
            self.read(tmp_path)

    @pytest.mark.parametrize(
        ("vendor", "losses"),
        [
            ('{"mcpServers": {"api": {"command": "vendor"}}}', ()),
            (
                '{"extra": {"command": "vendor"}}',
                ("plugin 'kit' also has .mcp.json, which is not synced",),
            ),
            ("{", ()),
        ],
    )
    def test_open_servers_win_over_a_vendor_copy(
        self, tmp_path: Path, vendor: str, losses: tuple[str, ...]
    ) -> None:
        """A dual-format plugin is lossy only if ``.mcp.json`` adds servers."""
        write(
            tmp_path,
            {
                "plugin.json": OPEN,
                CLAUDE: '{"name": "kit"}',
                "mcp.json": '{"mcpServers": {"api": {"command": "open"}}}',
                ".mcp.json": vendor,
            },
        )

        items = self.read(tmp_path)

        assert [
            (key, item.document.frontmatter, item.losses) for key, item in items.items()
        ] == [("mcp/api", {"command": "open"}, losses)], (
            f"Expected the open server only, got {items!r}"
        )

    @pytest.mark.parametrize("text", ["{", '{"name": "kit", "skills": "./s"}'])
    def test_other_root_manifests_stay_a_loss(self, tmp_path: Path, text: str) -> None:
        """Copilot's own ``plugin.json`` has no open schema and is not interpreted."""
        write(tmp_path, {"plugin.json": text, "skills/deploy/SKILL.md": SKILL})

        items = self.read(tmp_path)

        assert items["skills/deploy"].losses == (
            "plugin 'kit' also has plugin.json, which is not synced",
        ), f"Expected plugin.json reported, got {items!r}"


class TestProfiles:
    """Each profile says whether its harness loads a plugin folder in place."""

    @staticmethod
    def item(tmp_path: Path, manifest: str = CLAUDE) -> Customization:
        """Return a copied plugin with one manifest."""
        write(tmp_path, {manifest: '{"name": "kit"}'})
        return TestReadingFolders.folder(Builder.source(tmp_path))

    @pytest.mark.parametrize(
        ("profile", "path"),
        [
            ("claude", f"skills/kit/{CLAUDE}"),
            ("generic", f"plugins/kit/{CLAUDE}"),
            ("files", f"kit/{CLAUDE}"),
        ],
    )
    def test_copies(self, tmp_path: Path, profile: str, path: str) -> None:
        """Place the folder where the destination's reader expects it."""
        found = ProfileRegistry().get(profile)

        result = found.render(self.item(tmp_path))

        assert [output.path for output in result.files] == [path], (
            f"Expected {path}, got {result!r}"
        )
        assert found.support[Kind.PLUGIN] is Support.EXACT, "Expected exact support"

    @pytest.mark.parametrize("profile", ["copilot", "vscode", "codex", "agents"])
    @pytest.mark.parametrize("project", [None, Path("/repo")])
    def test_refuses_with_the_alternative(
        self, tmp_path: Path, profile: str, project: Path | None
    ) -> None:
        """A harness that cannot load the folder names what to do instead."""
        found = ProfileRegistry().get(profile).scoped(project)

        result = found.render(self.item(tmp_path))

        assert '"plugins": "expand"' in (result.unsupported or ""), (
            f"Expected a hint, got {result!r}"
        )
        assert found.support[Kind.PLUGIN] is Support.UNSUPPORTED, (
            f"Expected {profile} to list plugins as unsupported"
        )

    def test_claude_needs_its_own_manifest(self, tmp_path: Path) -> None:
        """Claude Code ignores an open-format folder under ``skills/``."""
        result = (
            ProfileRegistry().get("claude").render(self.item(tmp_path, "plugin.json"))
        )

        assert f"has no {CLAUDE}" in (result.unsupported or ""), (
            f"Expected a refusal, got {result!r}"
        )


class TestRoutes:
    """A route's ``plugins`` chooses between expanding and copying."""

    def test_rejects_unknown_modes(self, sandbox: Sandbox) -> None:
        """Name the bad value and the two that work."""
        configure(sandbox, claude(sandbox), [{"plugins": "whole"}])

        with pytest.raises(
            ConfigurationError, match=r"routes\[0\]\.plugins: unknown value 'whole'"
        ):
            ConfigLoader(ProfileRegistry(), sandbox.environment).load(
                sandbox.config_path
            )

    def test_refuses_to_rename_a_plugin(self, sandbox: Sandbox) -> None:
        """Its manifest and folder must agree, so only the library can rename it."""
        source: dict[str, object] = {"rename": {"plugins/kit": "other"}}
        configure(sandbox, claude(sandbox), [{}], source)

        with pytest.raises(ConfigurationError, match="plugin itself cannot be renamed"):
            sandbox.load()

    @pytest.mark.parametrize(
        ("exclude", "expected"),
        [
            (("plugins/kit/*",), True),
            (("plugins/*/*/*",), True),
            (("plugins/kit",), False),
            (("plugins/kit/skills/*",), False),
            (("*/kit",), False),
            (("plugins/kit/*/?",), False),
            (("plugins/kit/*/???",), False),
            (("plugins/kit/*/[!a]*",), False),
        ],
    )
    def test_drops_plugin_only_when_every_item_is_excluded(
        self, exclude: tuple[str, ...], *, expected: bool
    ) -> None:
        """Unknown items count as dropped only if any name would match."""
        route = RouteConfig(("library",), ("target",), exclude=exclude)

        result = route.drops_plugin("kit")

        assert result is expected, f"Expected {expected} for {exclude}, got {result}"


class TestCopyJourneys:
    """Copied plugins sync, update, and disappear like any owned output."""

    def test_lifecycle_beside_skills(self, sandbox: Sandbox) -> None:
        """One Claude destination holds skills and a plugin; removal keeps the rest."""
        root = write(sandbox.library, MOD)
        configure(sandbox, claude(sandbox), [{"allow_lossy": True}, COPY])
        plugin = sandbox.root / "skills/kit"

        status, output = sandbox.run("sync")
        copied = tree(plugin)
        (plugin / "state.json").write_text("runtime")
        (root / "hooks/register.tsx").write_text("changed\n")
        sandbox.run("sync")
        updated = (plugin / "hooks/register.tsx").read_text()
        _, idle = sandbox.run("sync")
        configure(sandbox, claude(sandbox), [{"allow_lossy": True}])
        sandbox.run("sync")

        assert status == 0, f"Expected success, got {output}"
        assert "nothing SkillSinc can sync" not in output, (
            f"Expected no warning about a copied plugin, got {output}"
        )
        assert copied == {CLAUDE, "hooks/hooks.json", "hooks/register.tsx"}, (
            f"Expected the whole plugin, got {copied}"
        )
        assert updated == "changed\n", f"Expected an update, got {updated!r}"
        assert "up to date" in idle, f"Expected convergence, got {idle}"
        assert tree(plugin) == {"state.json"}, (
            f"Expected only the runtime file left, got {tree(plugin)}"
        )

    def test_copy_wins_over_expansion_per_destination(self, sandbox: Sandbox) -> None:
        """A catch-all route keeps expanding the plugin everywhere else."""
        write(sandbox.library, KIT)
        agents = sandbox.environment.home / "agents"
        configure(
            sandbox,
            {
                **claude(sandbox),
                "agents": {"profile": "agents", "path": agents.as_posix()},
            },
            [{"include": ["plugins/*"]}, {**COPY, "destinations": ["target"]}],
        )

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected success, got {output}"
        assert tree(sandbox.root) == {
            f"skills/kit/{CLAUDE}",
            "skills/kit/skills/deploy/SKILL.md",
        }, f"Expected only the copied folder, got {tree(sandbox.root)}"
        assert tree(agents) == {"skills/deploy/SKILL.md"}, (
            f"Expected the expanded skill, got {tree(agents)}"
        )

    def test_copy_route_carries_other_items_but_never_expands(
        self, sandbox: Sandbox
    ) -> None:
        """Library items follow a copying route's filters unchanged."""
        write(sandbox.library, KIT)
        lone = sandbox.library / "skills/lone/SKILL.md"
        lone.parent.mkdir(parents=True)
        lone.write_text(SKILL)
        configure(
            sandbox,
            claude(sandbox),
            [{"plugins": "copy", "include": ["skills/lone", "skills/deploy"]}],
        )

        sandbox.run("sync")

        assert tree(sandbox.root) == {"skills/lone/SKILL.md"}, (
            f"Expected no part of the plugin, got {tree(sandbox.root)}"
        )

    def test_name_shared_with_a_skill_blocks(self, sandbox: Sandbox) -> None:
        """A plugin and a skill never merge into one folder, whatever the case."""
        write(sandbox.library, KIT)
        skill = sandbox.library / "skills/KIT/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL)
        configure(sandbox, claude(sandbox), [{"plugins": "copy"}])

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected a blocked destination, got {output}"
        assert "both write into this folder" in output, f"Expected why, got {output}"
        assert not sandbox.root.exists(), "Expected nothing written"

    def test_identical_skill_file_is_still_a_clash(self, sandbox: Sandbox) -> None:
        """Equal bytes do not make a skill and a plugin the same item."""
        write(sandbox.library, {**KIT, "SKILL.md": SKILL})
        skill = sandbox.library / "skills/kit/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL, newline="\n")
        configure(sandbox, claude(sandbox), [{"plugins": "copy"}])

        status, output = sandbox.run("sync")

        assert (status, "both write into this folder" in output) == (1, True), (
            f"Expected a clash, got {output}"
        )

    def test_same_plugin_from_two_sources_is_delivered_once(
        self, sandbox: Sandbox
    ) -> None:
        """Identical copies agree, as identical items of other kinds do."""
        write(sandbox.library, KIT)
        other = sandbox.environment.home / "other"
        write(other, KIT)
        configure(sandbox, claude(sandbox), [COPY])
        config = json.loads(sandbox.config_path.read_text())
        config["sources"]["other"] = {"path": other.as_posix()}
        config["routes"][0]["sources"].append("other")
        sandbox.config_path.write_text(json.dumps(config))

        same, _ = sandbox.run("sync")
        write(other, {"extra.txt": "x"})
        differs, output = sandbox.run("sync")

        assert (same, differs) == (0, 1), f"Expected only the second to clash: {output}"

    def test_nested_destination_may_not_enter_a_copied_plugin(
        self, sandbox: Sandbox
    ) -> None:
        """Even an unused subfolder belongs to the plugin."""
        write(sandbox.library, KIT)
        inner = sandbox.root / "skills/kit/hooks"
        configure(
            sandbox,
            {**claude(sandbox), "in": {"profile": "files", "path": inner.as_posix()}},
            [{**COPY, "destinations": ["target"]}],
        )

        status, output = sandbox.run("plan")

        assert status == 1, f"Expected a blocked destination, got {output}"
        assert "skills/kit: lies inside or around destination 'in'" in output, (
            f"Expected the folder named, got {output}"
        )

    @pytest.mark.parametrize("only", [(), ("--destination", "in")])
    def test_nested_destination_added_later_may_not_enter_a_plugin(
        self, sandbox: Sandbox, only: tuple[str, ...]
    ) -> None:
        """A plugin already in place is protected from the inner destination too."""
        write(sandbox.library, KIT)
        notes = sandbox.library / "files/n/x.txt"
        notes.parent.mkdir(parents=True)
        notes.write_text("x")
        configure(sandbox, claude(sandbox), [COPY])
        sandbox.run("sync")
        before = tree(sandbox.root)
        inner = sandbox.root / "skills/kit/hooks"
        configure(
            sandbox,
            {**claude(sandbox), "in": {"profile": "files", "path": inner.as_posix()}},
            [
                {**COPY, "destinations": ["target"]},
                {"include": ["files/*"], "destinations": ["in"]},
            ],
        )

        status, output = sandbox.run("sync", *only)

        assert status == 1, f"Expected the inner destination blocked, got {output}"
        assert "lies inside the plugin destination 'target' copied" in output, (
            f"Expected the reason, got {output}"
        )
        assert tree(sandbox.root) == before, "Expected the plugin untouched"

    def test_renamed_outer_destination_still_protects_its_plugin(
        self, sandbox: Sandbox
    ) -> None:
        """The saved state counts, whatever the configuration calls it now."""
        write(sandbox.library, KIT)
        notes = sandbox.library / "files/n/x.txt"
        notes.parent.mkdir(parents=True)
        notes.write_text("x")
        configure(sandbox, claude(sandbox), [COPY])
        sandbox.run("sync")
        before = tree(sandbox.root)
        inner = sandbox.root / "skills/kit/hooks"
        configure(
            sandbox,
            {
                "outer": claude(sandbox)["target"],
                "in": {"profile": "files", "path": inner.as_posix()},
            },
            [
                {**COPY, "destinations": ["outer"]},
                {"include": ["files/*"], "destinations": ["in"]},
            ],
        )

        status, output = sandbox.run("sync", "--destination", "in")

        assert status == 1, f"Expected the inner destination blocked, got {output}"
        assert tree(sandbox.root) == before, "Expected the plugin untouched"

    def test_plugin_json_outside_a_plugin_allows_nesting(
        self, sandbox: Sandbox
    ) -> None:
        """Only folders copied as plugins are closed to other destinations."""
        for name in ("acme/plugin.json", "notes/x.txt"):
            path = sandbox.library / "files" / name
            path.parent.mkdir(parents=True)
            path.write_text("{}")
        out = sandbox.environment.home / "out"
        configure(
            sandbox,
            {
                "out": {"profile": "files", "path": out.as_posix()},
                "in": {"profile": "files", "path": (out / "acme/context").as_posix()},
            },
            [
                {"include": ["files/acme"], "destinations": ["out"]},
                {"include": ["files/notes"], "destinations": ["in"]},
            ],
        )

        statuses = [sandbox.run("sync")[0] for _ in range(2)]

        assert statuses == [0, 0], f"Expected both syncs to work, got {statuses}"

    def test_state_records_a_plugin_folder_while_it_holds_files(
        self, sandbox: Sandbox
    ) -> None:
        """The record goes with the plugin's last file."""
        write(sandbox.library, KIT)
        state = sandbox.environment.state_directory / "manifests/target.json"
        found = []
        for exclude in ([], ["plugins/kit"]):
            configure(sandbox, claude(sandbox), [{**COPY, "exclude": exclude}])
            sandbox.run("sync")
            found.append(json.loads(state.read_text()).get("folders"))

        assert found == [["skills/kit"], None], f"Got {found}"

    def test_folder_turned_into_plain_files_is_released(self, sandbox: Sandbox) -> None:
        """Other items may take over the folder, which is then an ordinary one."""
        directory = write(sandbox.library, KIT)
        out = {"target": {"profile": "files", "path": sandbox.root.as_posix()}}
        configure(sandbox, out, [COPY])
        sandbox.run("sync")
        plain = sandbox.library / "files/kit"
        plain.parent.mkdir()
        directory.rename(plain)
        (plain / "x.txt").write_text("x")
        configure(sandbox, out, [{"include": ["files/kit"]}])

        status, output = sandbox.run("sync")

        state = sandbox.environment.state_directory / "manifests/target.json"
        assert status == 0, f"Expected the files to replace the plugin, got {output}"
        assert "folders" not in json.loads(state.read_text()), output

    def test_failed_sync_keeps_the_record_of_a_plugin(
        self, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """While some of its files remain, the folder is still a plugin's."""
        write(sandbox.library, KIT)
        configure(sandbox, claude(sandbox), [COPY])
        sandbox.run("sync")
        configure(sandbox, claude(sandbox), [{**COPY, "exclude": ["plugins/kit"]}])

        unlink = Path.unlink

        def fail(path: Path, *, missing_ok: bool = False) -> None:
            if path.is_relative_to(sandbox.root):
                raise PermissionError("in use")
            unlink(path, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", fail)
        sandbox.run("sync")
        monkeypatch.undo()

        manifest = ManifestStore(sandbox.environment.state_directory).load(
            "target", sandbox.root
        )
        assert manifest.folders == ["skills/kit"], f"Got {manifest!r}"

    @pytest.mark.parametrize("folders", [[], ["skills/kit"]])
    def test_unusable_root_of_a_removed_destination_is_ignored(
        self, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, folders: list[str]
    ) -> None:
        """Python 3.12 raises for a root that has become a looping link."""
        write(sandbox.library, KIT)
        configure(sandbox, claude(sandbox), [COPY])
        gone = sandbox.environment.home / "gone"
        ManifestStore(sandbox.environment.state_directory).save(
            Manifest("old", str(gone), folders=folders)
        )
        resolve = Path.resolve

        def loop(path: Path, *, strict: bool = False) -> Path:
            if path == gone:
                raise RuntimeError("Symlink loop")
            return resolve(path, strict=strict)

        monkeypatch.setattr(Path, "resolve", loop)

        status, output = sandbox.run("sync", "--destination", "target")

        assert status == 0, f"Expected the old destination ignored, got {output}"

    def test_folder_already_in_place_is_recorded(self, sandbox: Sandbox) -> None:
        """A sync with nothing to write still records which folder is a plugin."""
        write(sandbox.library, KIT)
        configure(sandbox, claude(sandbox), [COPY])
        sandbox.run("sync")
        state = sandbox.environment.state_directory / "manifests/target.json"
        data = json.loads(state.read_text())
        state.write_text(json.dumps({**data, "folders": []}))

        sandbox.run("sync")

        found = json.loads(state.read_text())["folders"]
        assert found == ["skills/kit"], f"Got {found}"

    def test_copying_one_source_leaves_another_alone(
        self, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A source that only expands is not read whole for another's copy."""
        write(sandbox.library, {**KIT, "README.md": "secret"})
        other = sandbox.environment.home / "other"
        write(other, {CLAUDE: '{"name": "mod"}'}, name="mod")
        configure(sandbox, claude(sandbox), [{}])
        config = json.loads(sandbox.config_path.read_text())
        config["sources"]["other"] = {"path": other.as_posix()}
        config["routes"].append(
            {"sources": ["other"], "destinations": ["target"], "plugins": "copy"}
        )
        sandbox.config_path.write_text(json.dumps(config))
        read = Path.read_bytes

        def denied(path: Path) -> bytes:
            if path.name == "README.md":
                raise PermissionError(path)
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", denied)

        status, output = sandbox.run("plan")

        assert status == 0, f"Expected the unread file ignored, got {output}"

    def test_damaged_outer_state_does_not_block_a_nested_destination(
        self, sandbox: Sandbox
    ) -> None:
        """Another destination's unreadable record is that destination's problem."""
        inner = sandbox.root / "context"
        configure(
            sandbox,
            {**claude(sandbox), "in": {"profile": "files", "path": inner.as_posix()}},
            [{"include": ["skills/*"], "destinations": ["target"]}],
        )
        sandbox.run("sync")
        state = sandbox.environment.state_directory / "manifests/target.json"
        state.write_text("{")

        _, output = sandbox.run("plan", "--json")

        blocked = {
            entry["name"]: bool(entry["errors"])
            for entry in json.loads(output)["destinations"]
        }
        assert blocked == {"target": True, "in": False}, (
            f"Expected only the outer destination blocked, got {output}"
        )

    @pytest.mark.parametrize("split", [None, {}, {"include": ["skills/*"]}])
    def test_disabling_a_plugin_protects_its_local_edits(
        self, sandbox: Sandbox, split: dict[str, object] | None
    ) -> None:
        """Another source's plugin does not overwrite an edit to the disabled one."""
        write(sandbox.library, {**KIT, "state.json": "a"})
        other = sandbox.environment.home / "other"
        write(other, {**KIT, "state.json": "b"})
        configure(sandbox, claude(sandbox), [COPY])
        sandbox.run("sync")
        state = sandbox.root / "skills/kit/state.json"
        state.write_text("edited")
        configure(sandbox, claude(sandbox), [COPY], {"disabled": ["plugins/kit"]})
        config = json.loads(sandbox.config_path.read_text())
        config["sources"]["other"] = {"path": other.as_posix()}
        if split is not None:
            # The disabled source keeps only a route that expands its plugins
            config["sources"]["library"].update(split)
            config["routes"][0]["sources"] = ["other"]
            config["routes"].append(
                {"sources": ["library"], "destinations": ["target"]}
            )
        else:
            config["routes"][0]["sources"].append("other")
        sandbox.config_path.write_text(json.dumps(config))

        _, output = sandbox.run("sync")

        assert state.read_text() == "edited", f"Expected the edit kept, got {output}"

    def test_one_destination_plans_like_all_of_them(self, sandbox: Sandbox) -> None:
        """``--destination`` still knows another route copies the plugin."""
        write(sandbox.library, {CLAUDE: '{"name": "kit", "skills": "./s"}'})
        agents = sandbox.environment.home / "agents"
        configure(
            sandbox,
            {
                **claude(sandbox),
                "agents": {"profile": "agents", "path": agents.as_posix()},
            },
            [
                {"destinations": ["agents"], "exclude": ["plugins/kit/*"]},
                {**COPY, "destinations": ["target"]},
            ],
        )

        status, output = sandbox.run("plan", "--destination", "agents")

        assert status == 0, f"Expected the plan to work, got {output}"

    def test_unexpandable_plugin_blocks_only_expanding_routes(
        self, sandbox: Sandbox
    ) -> None:
        """Expanding still fails closed; copying or excluding the plugin works."""
        write(sandbox.library, {CLAUDE: '{"name": "kit", "skills": "./s"}'})
        agents = sandbox.environment.home / "agents"
        destinations = {
            **claude(sandbox),
            "agents": {"profile": "agents", "path": agents.as_posix()},
        }
        copy = {**COPY, "destinations": ["target"]}
        configure(
            sandbox,
            destinations,
            [{"include": ["skills/*"]}, copy],
            {"include": ["*/*"]},
        )

        blocked, output = sandbox.run("sync")
        copied = tree(sandbox.root)
        configure(sandbox, destinations, [{"exclude": ["plugins/kit/*"]}, copy])
        status, final = sandbox.run("sync")

        assert blocked == 1, f"Expected the agents destination blocked, got {output}"
        assert "move skills into their default folders; or copy" in output, (
            f"Expected the reason and the way out, got {output}"
        )
        assert f"skills/kit/{CLAUDE}" in copied, f"Expected the copy, got {copied}"
        assert status == 0, f"Expected the exclusion to unblock, got {final}"

    def test_source_include_and_disabled_cover_the_folder(
        self, sandbox: Sandbox
    ) -> None:
        """``plugins/<plugin>`` selects the folder in every selector list."""
        write(sandbox.library, KIT)
        write(sandbox.library, {CLAUDE: '{"name": "b"}'}, name="b")
        write(sandbox.library, {CLAUDE: '{"name": "c", "skills": "./s"}'}, name="c")
        configure(
            sandbox,
            claude(sandbox),
            [{"plugins": "copy"}],
            {"include": ["plugins/kit", "plugins/b"], "disabled": ["plugins/b"]},
        )

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected success, got {output}"
        assert {path.split("/")[1] for path in tree(sandbox.root)} == {"kit"}, (
            f"Expected only kit delivered, got {tree(sandbox.root)}"
        )
