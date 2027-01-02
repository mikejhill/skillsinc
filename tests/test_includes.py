"""Test configuration files merged from others through ``includes``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from tests.conftest import Sandbox

from skillsinc.config import Config, ConfigLoader
from skillsinc.configedit import ConfigDocument
from skillsinc.exceptions import ConfigurationError
from skillsinc.paths import Environment
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.schema import ConfigSchema

type Data = dict[str, Any]


class Files:
    """Write configuration layers into one folder and load the last of them."""

    def __init__(self, root: Path, environment: Environment) -> None:
        """Keep the folder the layers live in."""
        self.root = root
        self.environment = environment
        self.main = root / "main" / "config.json"

    def write(self, name: str, data: Data, *, version: bool = True) -> Path:
        """Write ``data`` to ``name``, as format version 1 unless told otherwise."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = {"version": 1, **data} if version else data
        path.write_text("// layer\n" + json.dumps(content), encoding="utf-8")
        return path

    def load(self, data: Data) -> Config:
        """Write ``data`` as the main configuration and load it."""
        self.write("main/config.json", data)
        return ConfigLoader(ProfileRegistry(), self.environment).load(self.main)

    def fails(self, data: Data) -> str:
        """Return the error loading ``data`` raises."""
        with pytest.raises(ConfigurationError) as caught:
            self.load(data)
        return str(caught.value)


@pytest.fixture
def files(tmp_path: Path, environment: Environment) -> Files:
    """Provide a folder of layers; ``shared/base.json`` is a typical shared file."""
    layers = Files(tmp_path, environment)
    layers.write(
        "shared/base.json",
        {
            "sources": {
                "library": {"path": "library", "include": ["skills/*"]},
                "team": {"github": "acme/skills", "ref": "main", "refresh": "15m"},
            },
            "destinations": {
                "claude": {"path": "~/.claude"},
                "agents": {"path": "~/.agents"},
            },
            "profiles": {"work": {"when": {"os": ["linux"], "host": ["a"]}}},
            "routes": [
                {"sources": ["library"], "destinations": ["claude"], "name": "main"},
                {"sources": ["team"], "destinations": ["agents"]},
            ],
        },
    )
    return layers


BASE = {"includes": ["../shared/base.json"]}


class TestMerge:
    """Included files merge first, and the including file wins."""

    def test_include_alone_is_the_shared_configuration(self, files: Files) -> None:
        """Everything is inherited, with paths relative to the included file."""
        config = files.load(BASE)

        assert list(config.sources) == ["library", "team"]
        assert config.sources["library"].path == files.root / "shared/library"
        assert config.destinations["claude"].path == files.environment.home / ".claude"
        assert [route.name for route in config.routes] == ["main", ""]

    def test_a_file_without_includes_has_no_layers(self, files: Files) -> None:
        """Single-file configurations take the same path as before."""
        assert files.load({}).layers is None

    def test_properties_override_one_by_one(self, files: Files) -> None:
        """An entry keeps what the overriding file does not name."""
        config = files.load(
            BASE
            | {
                "sources": {
                    "library": {"include": ["skills/a"]},
                    "extra": {"path": "extra"},
                },
                "destinations": {"agents": {"enabled": False}},
                "profiles": {"work": {"when": {"host": ["b"]}}},
            }
        )

        library = config.sources["library"]
        assert library.include == ("skills/a",), "Expected the list replaced"
        assert library.path == files.root / "shared/library"
        assert config.sources["extra"].path == files.root / "main/extra"
        assert not config.destinations["agents"].enabled
        when = config.profiles["work"].when
        assert when is not None
        assert (when.hosts, when.systems) == (("b",), ("linux",))

    def test_later_includes_win_and_nest(self, files: Files) -> None:
        """Order is listed order, and an include may include another file."""
        files.write(
            "shared/middle.json",
            BASE
            | {
                "includes": ["base.json"],
                "sources": {"library": {"exclude": ["a"], "include": ["skills/m"]}},
            },
        )
        files.write("last.json", {"sources": {"library": {"include": ["skills/z"]}}})

        config = files.load({"includes": ["../shared/middle.json", "../last.json"]})

        assert config.sources["library"].include == ("skills/z",)
        assert config.sources["library"].exclude == ("a",)
        assert config.layers is not None
        assert [file.name for file in config.layers.files] == [
            "base.json",
            "middle.json",
            "last.json",
            "config.json",
        ]

    def test_a_file_reached_twice_merges_once(self, files: Files) -> None:
        """Its unnamed routes are not doubled, nor are overrides undone."""
        for name in ("one", "two"):
            files.write(
                f"shared/{name}.json",
                {
                    "includes": ["base.json"],
                    "destinations": {"claude": {"enabled": name != "one"}}
                    if name == "one"
                    else {},
                },
            )

        config = files.load({"includes": ["../shared/one.json", "../shared/two.json"]})

        assert len(config.routes) == 2
        assert not config.destinations["claude"].enabled, "Expected one.json to win"

    def test_a_hard_link_is_the_same_file(self, files: Files) -> None:
        """Another name for an included file does not undo what came between."""
        (files.root / "alias.json").hardlink_to(files.root / "shared/base.json")
        files.write("off.json", {"routes": [{"name": "main", "enabled": False}]})

        config = files.load(
            {"includes": ["../shared/base.json", "../off.json", "../alias.json"]}
        )

        assert [route.name for route in config.inactive_routes] == ["main"]

    @pytest.mark.skipif(sys.platform == "win32", reason="links need privileges")
    def test_parents_of_links_lead_where_the_system_says(self, files: Files) -> None:
        """``link/..`` is the parent of the link's target, not of the link."""
        (files.root / "real/sub").mkdir(parents=True)
        (files.root / "main").mkdir()
        (files.root / "main/link").symlink_to(files.root / "real/sub")
        files.write("real/shared.json", {"sources": {"right": {"path": "lib"}}})
        files.write("main/shared.json", {"sources": {"wrong": {"path": "lib"}}})

        config = files.load({"includes": ["link/../shared.json"]})

        assert list(config.sources) == ["right"]
        assert config.sources["right"].path.resolve() == files.root / "real/lib"

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows drops .. without looking"
    )
    def test_a_path_that_cannot_be_followed_is_not_simplified(
        self, files: Files
    ) -> None:
        """Otherwise another library beside it would be read without an error."""
        files.write("shared/s.json", {"sources": {"s": {"path": "gone/../lib"}}})
        (files.root / "shared/lib").mkdir()

        config = files.load({"includes": ["../shared/s.json"]})

        assert config.sources["s"].path == files.root / "shared/gone/../lib"

    def test_home_paths(self, files: Files) -> None:
        """``~`` names the home folder."""
        target = files.environment.home / "dotfiles/shared.json"
        target.parent.mkdir()
        target.write_text('{"version": 1, "sources": {"x": {"path": "lib"}}}', "utf-8")

        config = files.load({"includes": ["~/dotfiles/shared.json"]})

        assert config.sources["x"].path == target.parent / "lib"

    def test_project_includes_resolve_from_their_files(
        self, tmp_path: Path, environment: Environment
    ) -> None:
        """A project's own paths are relative to its root, an include's are not."""
        files = Files(tmp_path, environment)
        files.main = files.write(
            "repo/.config/skillsinc/config.json",
            {"includes": ["shared.json"], "sources": {"own": {"path": "lib"}}},
        )
        files.write(
            "repo/.config/skillsinc/shared.json", {"sources": {"s": {"path": "lib"}}}
        )

        config = ConfigLoader(ProfileRegistry(), environment).load(files.main)

        assert config.project == tmp_path / "repo"
        assert config.sources["own"].path == tmp_path / "repo/lib"
        assert config.sources["s"].path == tmp_path / "repo/.config/skillsinc/lib"


class TestLocations:
    """A source has one location, so a new one replaces another type."""

    def test_path_replaces_a_remote(self, files: Files) -> None:
        """The inherited ref and refresh go with the repository."""
        config = files.load(BASE | {"sources": {"team": {"path": "local"}}})

        assert config.sources["team"].remote is None
        assert config.sources["team"].path == files.root / "main/local"

    def test_remote_replaces_a_path(self, files: Files) -> None:
        """Other properties stay, and secrets fall back to a remote's default."""
        config = files.load(BASE | {"sources": {"library": {"github": "o/r"}}})

        library = config.sources["library"]
        assert library.remote is not None
        assert library.include == ("skills/*",)
        assert not library.secrets, "Expected no secrets for a remote by default"

    def test_same_type_keeps_the_ref(self, files: Files) -> None:
        """Pointing at a fork changes the repository only."""
        config = files.load(BASE | {"sources": {"team": {"github": "me/skills"}}})

        remote = config.sources["team"].remote
        assert remote is not None
        assert (remote.label, remote.ref) == ("me/skills", "main")

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("./team.git", "{root}/shared/team.git"),
            ("../team.git", "{root}/team.git"),
            ("git@host:team.git", "git@host:team.git"),
            ("https://host/team.git", "https://host/team.git"),
        ],
    )
    def test_a_local_git_path_belongs_to_its_file(
        self, files: Files, url: str, expected: str
    ) -> None:
        """Git would read it from the folder SkillSinc runs in."""
        (files.root / "team.git").mkdir()
        files.write("shared/git.json", {"sources": {"s": {"git": url}}})

        remote = files.load({"includes": ["../shared/git.json"]}).sources["s"].remote

        assert remote is not None
        assert remote.url == expected.format(root=files.root.as_posix())

    def test_a_local_git_path_may_hold_spaces(self, files: Files) -> None:
        """Home folders often do; a URL still may not."""
        files.write("a b/git.json", {"sources": {"s": {"git": "./team.git"}}})

        remote = files.load({"includes": ["../a b/git.json"]}).sources["s"].remote

        assert remote is not None
        assert remote.url == (files.root / "a b/team.git").as_posix()
        assert "invalid repository URL" in files.fails(
            {"sources": {"s": {"git": "https://host/a b.git"}}}
        )


class TestNull:
    """Null removes an inherited value, and nothing else."""

    def test_removes_entries_and_properties(self, files: Files) -> None:
        """A removed property returns to its default."""
        config = files.load(
            BASE
            | {
                "sources": {"library": {"include": None}},
                "profiles": {"work": None},
            }
        )

        assert config.sources["library"].include == ("*/*",)
        assert not config.profiles

    def test_removed_twice_or_set_again(self, files: Files) -> None:
        """Two files may remove one value, and a later one may set it."""
        files.write(
            "shared/b.json", {"includes": ["base.json"], "profiles": {"work": None}}
        )
        both = {"includes": ["../shared/b.json"]}

        assert not files.load(both | {"profiles": {"work": None}}).profiles
        again = files.load(both | {"profiles": {"work": {}}})
        assert again.profiles["work"].when is None
        assert again.layers is not None
        assert not again.layers.removed

    @pytest.mark.parametrize(
        "data",
        [
            {"sources": {"nope": None}},
            {"sources": {"library": {"rename": None}}},
            {"sources": {"new": {"path": "x", "exclude": None}}},
            {"routes": [{"name": "main", "exclude": None}]},
        ],
    )
    def test_removing_nothing_is_an_error(self, files: Files, data: Data) -> None:
        """A typo never passes silently."""
        assert "null removes a value set by an included file" in files.fails(
            BASE | data
        )

    def test_a_source_still_routed_is_an_error(self, files: Files) -> None:
        """Removing a source never drops it from a route unnoticed."""
        error = files.fails(BASE | {"sources": {"library": None}})

        assert "routes[0] (main): unknown source/destination: library" in error
        assert f"merged from {files.root / 'shared/base.json'}, then" in error


class TestRoutes:
    """Routes are added, or override the included route of their name."""

    def test_named_route_overrides_in_place(self, files: Files) -> None:
        """An unnamed route is added after the included ones."""
        config = files.load(
            BASE
            | {
                "routes": [
                    {"sources": ["team"], "destinations": ["claude"]},
                    {"name": "main", "exclude": ["skills/x"]},
                ]
            }
        )

        assert [(r.name, r.sources, r.exclude) for r in config.routes] == [
            ("main", ("library",), ("skills/x",)),
            ("", ("team",), ()),
            ("", ("team",), ()),
        ]

    def test_disabled_route_leaves_its_destination_alone(self, files: Files) -> None:
        """A destination nothing else reaches is frozen, not emptied."""
        config = files.load(BASE | {"routes": [{"name": "main", "enabled": False}]})

        assert [route.sources for route in config.routes] == [("team",)]
        assert not config.destinations["claude"].enabled
        assert config.destinations["agents"].enabled
        assert [route.name for route in config.inactive_routes] == ["main"]

    def test_disabled_route_may_name_what_was_removed(self, files: Files) -> None:
        """Dropping a shared source and its route needs no other edit."""
        config = files.load(
            BASE
            | {
                "sources": {"library": None},
                "destinations": {"claude": None},
                "routes": [{"name": "main", "enabled": False}],
            }
        )

        assert config.inactive_routes[0].sources == ()
        assert list(config.destinations) == ["agents"]

    @pytest.mark.parametrize(
        ("routes", "message"),
        [
            ([{"name": "mian", "enabled": False}], "at least one source"),
            (
                [
                    {
                        "sources": ["typo"],
                        "destinations": ["claude"],
                        "enabled": False,
                    }
                ],
                "unknown source/destination: typo",
            ),
            ([{"name": "main"}, {"name": "main"}], "two routes are named 'main'"),
            ({}, "expected an array of objects"),
            (["main"], "routes.0: expected an object"),
        ],
    )
    def test_mistakes(self, files: Files, routes: object, message: str) -> None:
        """A misspelt override is refused rather than added."""
        assert message in files.fails(BASE | {"routes": routes})

    def test_names_are_unique_without_includes(self, files: Files) -> None:
        """The rule holds in one file too."""
        route = {"name": "a", "sources": ["s"], "destinations": ["claude"]}
        error = files.fails(
            {
                "sources": {"s": {"path": "s"}},
                "destinations": {"claude": {}},
                "routes": [route, route],
            }
        )
        assert "two routes are named 'a'" in error


class TestErrors:
    """Any problem with an included file stops the run and names the file."""

    def test_missing(self, files: Files) -> None:
        """Say which file wanted it."""
        error = files.fails({"includes": ["../gone.json"]})

        assert f"included file not found: {files.main.parent / '../gone.json'}" in error
        assert f"included by {files.main}" in error

    def test_directory(self, files: Files) -> None:
        """An unreadable path is an error, not a traceback."""
        assert "cannot read configuration file" in files.fails({"includes": ["../"]})

    def test_loop(self, files: Files) -> None:
        """Show the whole loop."""
        files.write("a.json", {"includes": ["b.json"]})
        files.write("b.json", {"includes": ["a.json"]})
        a, b = files.root / "a.json", files.root / "b.json"

        assert f"{files.main} -> {a} -> {b} -> {a}" in files.fails(
            {"includes": ["../a.json"]}
        )

    @pytest.mark.skipif(sys.platform == "win32", reason="links need privileges")
    def test_loop_through_a_link(self, files: Files) -> None:
        """A link to the configuration is the configuration."""
        (files.root / "link.json").symlink_to(files.main)
        assert "loop" in files.fails({"includes": ["../link.json"]})

    def test_unresolvable(self, files: Files, monkeypatch: pytest.MonkeyPatch) -> None:
        """A path the system cannot resolve is an error, not a traceback."""

        def fail(_path: Path, *, strict: bool = False) -> Path:
            """Simulate a loop of links."""
            raise OSError(f"synthetic, {strict=}")

        files.write("main/config.json", BASE)
        monkeypatch.setattr(Path, "resolve", fail)
        with pytest.raises(ConfigurationError, match="cannot resolve"):
            ConfigLoader(ProfileRegistry(), files.environment).load(files.main)

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("", "invalid JSONC"),
            ("{}", "unsupported version None"),
            ('{"version": true}', "unsupported version True"),
            ('{"version": 1.0}', "unsupported version 1.0"),
            ('{"version": 1, "$schema": false}', r"\$schema: expected a string"),
            ('{"version": 1, "project": "."}', "not allowed in an included file"),
            ('{"version": 1, "sourcse": {}}', r"unknown key\(s\): sourcse"),
            ('{"version": 1, "sources": []}', "sources: expected an object"),
        ],
    )
    def test_invalid_included_file(self, files: Files, text: str, message: str) -> None:
        """An empty or wrong file never counts as one that shares nothing."""
        (files.root / "bad.json").write_text(text, encoding="utf-8")
        with pytest.raises(ConfigurationError, match=rf"bad\.json.*{message}"):
            files.load({"includes": ["../bad.json"]})

    @pytest.mark.parametrize("value", [None, "a.json", [1], [" "]])
    def test_invalid_includes(self, files: Files, value: object) -> None:
        """``includes`` is always a list of paths."""
        assert "expected a list of file paths" in files.fails({"includes": value})

    @pytest.mark.parametrize(
        ("name", "value"),
        [("claude", False), ("new", "x"), ("claude", {"path": {}})],
    )
    def test_a_wrong_type_is_not_hidden_by_a_later_file(
        self, files: Files, name: str, value: object
    ) -> None:
        """Otherwise it would quietly erase what the shared file set."""
        files.write("bad.json", {"destinations": {name: value}})
        includes = [*BASE["includes"], "../bad.json"]

        error = files.fails({"includes": includes, "destinations": {name: {}}})

        assert f"{files.root / 'bad.json'}: destinations.{name}" in error

    def test_a_bad_location_does_not_drop_the_ref(self, files: Files) -> None:
        """A wrong path must not count as a switch to a local folder."""
        files.write("bad.json", {"sources": {"team": {"path": False}}})
        main = {"sources": {"team": {"github": "acme/skills"}}}

        error = files.fails({"includes": [*BASE["includes"], "../bad.json"]} | main)

        assert "bad.json: sources.team.path: expected a non-empty string" in error

    def test_an_object_is_not_replaced_by_a_value(self, files: Files) -> None:
        """The rule holds inside entries too."""
        error = files.fails(BASE | {"profiles": {"work": {"when": True}}})
        assert "profiles.work.when: expected an object" in error


class TestRuns:
    """Plan and sync with a shared file."""

    @staticmethod
    def _split(sandbox: Sandbox) -> tuple[Path, Path]:
        """Move the sandbox's whole configuration into a shared file."""
        shared = sandbox.environment.home / "dotfiles/shared.json"
        shared.parent.mkdir()
        text = sandbox.config_path.read_text(encoding="utf-8")
        shared.write_text(text, encoding="utf-8")
        sandbox.config_path.write_text(
            '{"version": 1, "$schema": "x", "includes": ["~/dotfiles/shared.json"]}',
            encoding="utf-8",
        )
        return shared, sandbox.config_path

    def test_moving_settings_to_an_include_changes_nothing(
        self, sandbox: Sandbox
    ) -> None:
        """Ownership follows the including file, and neither file is written."""
        sandbox.configure()
        assert sandbox.run("sync")[0] == 0
        paths = self._split(sandbox)
        before = [path.read_bytes() for path in paths]

        status, output = sandbox.run("sync")

        assert status == 0, output
        assert "up to date" in output, output
        assert f"Includes: {paths[0]}" in output, output
        assert "routes:" not in output, "Expected the merge only in plan"
        assert [path.read_bytes() for path in paths] == before

    def test_unreadable_include_changes_nothing(self, sandbox: Sandbox) -> None:
        """A missing shared file never looks like removed destinations."""
        sandbox.configure()
        assert sandbox.run("sync")[0] == 0
        shared, _ = self._split(sandbox)
        shared.unlink()
        before = sorted(sandbox.root.rglob("*"))

        assert sandbox.run("sync") == (2, "")
        assert sorted(sandbox.root.rglob("*")) == before

    def test_a_destination_never_deletes_an_included_file(
        self, sandbox: Sandbox
    ) -> None:
        """A retired destination that owns the shared file is blocked instead."""
        shared = sandbox.library / "files/shared.json"
        shared.parent.mkdir()
        shared.write_text('{"version": 1}', encoding="utf-8")
        sandbox.configure()
        assert sandbox.run("sync")[0] == 0
        delivered = sandbox.root / "files/shared.json"
        sandbox.config_path.write_text(
            json.dumps({"version": 1, "includes": [str(delivered)]}), encoding="utf-8"
        )

        status, output = sandbox.run("sync")

        assert status == 1, output
        assert f"would delete {delivered}, a configuration file this run" in output
        assert delivered.is_file()

    def test_another_name_for_an_included_file_is_kept(self, sandbox: Sandbox) -> None:
        """It merges once, but the next run still looks for both names."""
        shared = sandbox.library / "files/shared.json"
        shared.parent.mkdir()
        shared.write_text('{"version": 1}', encoding="utf-8")
        sandbox.configure()
        assert sandbox.run("sync")[0] == 0
        delivered = sandbox.root / "files/shared.json"
        base = sandbox.environment.home / "base.json"
        base.hardlink_to(delivered)
        sandbox.config_path.write_text(
            json.dumps({"version": 1, "includes": [str(base), str(delivered)]}),
            encoding="utf-8",
        )

        assert sandbox.run("sync")[0] == 1
        assert delivered.is_file()

    def test_a_missing_folder_does_not_hide_an_included_file(
        self, sandbox: Sandbox
    ) -> None:
        """``missing/../out`` is ``out`` once the sync has made the folder."""
        source = sandbox.library / "files/shared.json"
        source.parent.mkdir()
        source.write_text('{"version": 1, "sources": {}}', encoding="utf-8")
        home = sandbox.environment.home
        shared = home / "out/shared.json"
        shared.parent.mkdir()
        shared.write_text('{"version": 1}', encoding="utf-8")
        sandbox.config_path.parent.mkdir(parents=True)
        config = {
            "version": 1,
            "includes": [str(shared)],
            "sources": {"s": {"path": sandbox.library.as_posix()}},
            "destinations": {
                "o": {"profile": "files", "path": f"{home.as_posix()}/missing/../out"}
            },
            "routes": [{"sources": ["s"], "destinations": ["o"]}],
        }
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

        assert sandbox.run("sync")[0] == 1
        assert shared.read_text(encoding="utf-8") == '{"version": 1}'

    def test_parent_paths_in_a_project_sync_twice(self, sandbox: Sandbox) -> None:
        """The recorded folder and the configured one are compared alike."""
        folder = sandbox.environment.working_directory / "repo/.config/skillsinc"
        folder.mkdir(parents=True)
        shared = {
            "version": 1,
            "sources": {"s": {"path": sandbox.library.as_posix()}},
            "destinations": {"out": {"profile": "generic", "path": "../../out"}},
            "routes": [{"sources": ["s"], "destinations": ["out"]}],
        }
        (folder / "shared.json").write_text(json.dumps(shared), encoding="utf-8")
        main = folder / "config.json"
        main.write_text('{"version": 1, "includes": ["shared.json"]}')
        argv = ("sync", "--config", str(main))
        assert sandbox.run(*argv)[0] == 0

        status, output = sandbox.run(*argv)

        assert status == 0, output
        assert "up to date" in output, output

    def test_disabling_a_shared_route_deletes_nothing(self, sandbox: Sandbox) -> None:
        """The destination keeps what it has."""
        sandbox.configure()
        assert sandbox.run("sync")[0] == 0
        shared, main = self._split(sandbox)
        text = shared.read_text(encoding="utf-8")
        shared.write_text(text.replace('"sources": [', '"name": "r", "sources": ['))
        main.write_text(
            '{"version": 1, "$schema": "x", "includes": ["~/dotfiles/shared.json"],'
            ' "routes": [{"name": "r", "enabled": false}]}'
        )
        before = sorted(sandbox.root.rglob("*"))

        status, output = sandbox.run("sync", "--verbose")

        assert status == 0, output
        assert "target [1] (left alone, only disabled routes reach it)" in output
        assert sorted(sandbox.root.rglob("*")) == before

    def test_secrets_come_from_this_machine(self, sandbox: Sandbox) -> None:
        """A reference in a shared source reads the local secrets file."""
        server = sandbox.library / "mcp/api.json"
        server.parent.mkdir()
        server.write_text('{"type": "http", "url": "https://x.test/${secret:K}"}')
        sandbox.configure("claude", allow_lossy=True)
        _, main = self._split(sandbox)
        (main.parent / "secrets.json").write_text('{"K": "local"}')

        status, output = sandbox.run("sync")

        assert status == 0, output
        written = [
            path
            for path in sandbox.environment.home.rglob("*.json")
            if "https://x.test/local" in path.read_text(encoding="utf-8")
        ]
        assert written, "Expected the server with the local value"

    def test_plan_shows_the_merge(self, sandbox: Sandbox) -> None:
        """Text and JSON name every entry and the file each value is from."""
        home = sandbox.environment.home
        shared = home / "shared.json"
        library = sandbox.library.as_posix()
        shared.write_text(
            json.dumps(
                {
                    "version": 1,
                    "sources": {"lib": {"path": library}, "old": {"path": "old"}},
                    "destinations": {"out": {"profile": "generic", "path": "a"}},
                    "routes": [
                        {"name": "r", "sources": ["lib"], "destinations": ["out"]},
                        {"name": "s", "sources": ["lib"], "destinations": ["out"]},
                    ],
                }
            )
        )
        sandbox.config_path.parent.mkdir(parents=True)
        sandbox.config_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "includes": ["~/shared.json"],
                    "sources": {"old": None, "lib": {"rename": {"skills/sample": "x"}}},
                    "destinations": {"out": {"path": "b"}},
                    "routes": [
                        {"name": "s", "enabled": False},
                        {"sources": ["lib"], "destinations": ["out"]},
                    ],
                }
            )
        )

        _, output = sandbox.run("plan")
        report = json.loads(sandbox.run("plan", "--json")[1])["includes"]

        main = str(sandbox.config_path)
        expected = f"""\
Configuration files, later ones override earlier ones:
  [1] {shared}
  [2] {main}
  sources:
    lib [1]; [2] sets rename
  destinations:
    out [1]; [2] sets path
  routes:
    r [1]: lib -> out
    s [1]: lib -> out (disabled); [2] sets enabled
    routes[2] [2]: lib -> out
  removed:
    sources.old by [2]
"""
        assert output.startswith(expected), output
        assert report["files"] == [str(shared), main]
        assert report["profiles"] == []
        assert report["destinations"] == [
            {"name": "out", "file": str(shared), "overrides": {"path": main}}
        ]
        assert report["removed"] == [{"key": "sources.old", "file": main}]

    def test_plan_without_includes_reports_none(self, sandbox: Sandbox) -> None:
        """Nothing is added to a single-file plan."""
        sandbox.configure()

        assert json.loads(sandbox.run("plan", "--json")[1])["includes"] is None
        assert "Configuration files" not in sandbox.run("plan")[1]


class TestEditing:
    """The settings window edits the including file alone."""

    def test_null_entries_are_hidden_and_kept(self, tmp_path: Path) -> None:
        """Adding a source beside a removal keeps the removal."""
        document = ConfigDocument(
            tmp_path / "config.json",
            '{"version": 1, "includes": ["a"], "sources": {"old": null}}',
        )

        assert document.includes
        assert document.section("sources") == {}
        document.put("sources", "new", {"path": "x"})
        assert json.loads(document.render())["sources"] == {
            "old": None,
            "new": {"path": "x"},
        }


class TestSchema:
    """Editors accept overrides only in a file that includes another."""

    @pytest.mark.parametrize(
        "sections",
        [
            {"sources": {"a": None}},
            {"sources": {"a": {"exclude": ["x"], "ref": None}}},
            {"sources": {"a": {"rename": {"skills/a": None}}}},
            {"sources": {"a": {"layout": {"skills": None}}}},
            {"destinations": {"generic": {"enabled": False}}},
            {"profiles": {"a": {"when": None}}},
            {"profiles": {"a": {"when": {"env": {"A": None}}}}},
            {"routes": [{"name": "a", "enabled": False}]},
            {"routes": [{"name": "a", "plugins": None}]},
        ],
    )
    def test_overrides(self, sections: Data) -> None:
        """The same text is an error in a file that stands alone."""
        validator = Draft202012Validator(json.loads(ConfigSchema.text()))
        alone = {"version": 1, **sections}

        assert validator.is_valid(alone | {"includes": ["a.json"]})
        assert not validator.is_valid(alone)

    @pytest.mark.parametrize(
        "data",
        [
            {"includes": "a.json"},
            {"includes": [""]},
            {"includes": ["a"], "sources": {"a": {"pth": "x"}}},
            {"includes": ["a"], "destinations": {"a": {"enabled": "no"}}},
        ],
    )
    def test_mistakes_are_still_flagged(self, data: Data) -> None:
        """Types and names are checked with includes too."""
        validator = Draft202012Validator(json.loads(ConfigSchema.text()))
        assert not validator.is_valid({"version": 1, **data})
