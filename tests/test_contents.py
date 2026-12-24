"""Tests for which files inside an item are delivered (decision 0041)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from tests.conftest import Sandbox

from skillsinc.contents import (
    JUNK,
    NOTES,
    SENSITIVE,
    SETTINGS_TEMPLATES,
    AllowList,
    Contents,
    Exceptions,
    plugin_folders,
)
from skillsinc.exceptions import ConfigurationError

SKILL = "---\nname: {name}\ndescription: D\n---\nBody.\n"


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class TestContents:
    """The default judgement of one path inside an item."""

    @pytest.mark.parametrize(
        "path",
        [
            "assets/.gitignore",
            "assets/.gitattributes",
            "assets/.editorconfig",
            "assets/.github",
            "assets/.vscode",
            "assets/.env.example",
            "assets/.env.sample",
            "scripts/.node-version",
            "scripts/.npmrc",
            "scripts/.coveragerc",
            "references/.x",
            ".top",
            "assets/INTENT.md",
            "assets/a.intent.md",
        ],
    )
    def test_delivers_an_items_own_files(self, path: str) -> None:
        """Dotfiles and nested templates belong to the item."""
        assert Contents().withhold(path) is None, f"Expected {path} to be delivered"

    @pytest.mark.parametrize(
        ("path", "sensitive"),
        [
            (".env", True),
            ("scripts/.env.local", True),
            ("scripts/.ENV", True),
            (".envrc", True),
            (".netrc", True),
            (".ssh", True),
            (".git", False),
            ("scripts/.venv", False),
            ("scripts/.pytest_cache", False),
            ("scripts/.coverage", False),
            ("scripts/__pycache__", False),
            ("scripts/a.pyc", False),
            ("assets/.DS_Store", False),
            ("assets/._a.txt", False),
            ("assets/.a.txt.swp", False),
            ("INTENT.md", False),
            ("a.intent.md", False),
        ],
    )
    def test_withholds_secrets_junk_and_notes(
        self, path: str, *, sensitive: bool
    ) -> None:
        """Names that belong to one machine, or may hold secrets, stay out."""
        found = Contents().withhold(path)
        assert found is not None, f"Expected {path} to be withheld"
        assert found.sensitive is sensitive, (
            f"Expected sensitive={sensitive}, got {found!r}"
        )

    @pytest.mark.parametrize(
        ("path", "kept_out"),
        [
            ("INTENT.md", True),
            ("skills/INTENT.md", True),
            ("skills/a/INTENT.md", True),
            ("agents/a.intent.md", True),
            ("commands/a.intent.md", True),
            ("skills/a/assets/INTENT.md", False),
            ("hooks/INTENT.md", False),
            ("hooks/a/INTENT.md", False),
        ],
    )
    def test_plugin_notes_beside_its_items(self, path: str, *, kept_out: bool) -> None:
        """A plugin holds items of its own, so their notes stay out too."""
        found = Contents(notes=plugin_folders).withhold(path)
        assert (found is not None) is kept_out, f"Unexpected result {found!r}"

    def test_shared_root_keeps_repository_dotfiles_out(self) -> None:
        """A whole repository's top-level dotfiles configure the repository."""
        contents = Contents(shared_root=True)
        found = [
            path
            for path in (".github", ".gitignore", "a.txt", "assets/.gitignore")
            if contents.withhold(path) is None
        ]
        assert found == ["a.txt", "assets/.gitignore"], f"Got {found!r}"

    def test_a_custom_exclude_replaces_every_default(self) -> None:
        """The user's own list applies by name at any depth, and nothing else does."""
        contents = Contents((".*", "INTENT.md"))
        dropped = [
            path
            for path in ("a/.gitignore", "a/INTENT.md", "a/b.pyc")
            if contents.withhold(path) is not None
        ]
        assert dropped == ["a/.gitignore", "a/INTENT.md"], f"Got {dropped!r}"
        assert Contents(()).withhold(".env") is None, "Expected no default to remain"


FILES = {
    "assets/.github/workflows/ci.yml": "ci",
    "assets/.gitignore": "x",
    "assets/INTENT.md": "template",
    "INTENT.md": "why",
    ".env": "TOKEN=1",
    ".venv/bin/a": "a",
}
DELIVERED = {
    "assets/.github/workflows/ci.yml",
    "assets/.gitignore",
    "assets/INTENT.md",
}
WITHHELD = [(".env", True), (".venv/", False), ("INTENT.md", False)]
ITEMS = {
    "skills": ("skills/demo", {"SKILL.md": SKILL.format(name="demo")}, "skills/demo"),
    "files": ("files/demo", {"a.md": "a"}, "demo"),
    "plugins": (
        "plugins/demo",
        {".claude-plugin/plugin.json": '{"name": "demo"}'},
        "skills/demo",
    ),
}


class TestDelivery:
    """What reaches a destination, and what the reports say about the rest."""

    @staticmethod
    def configure(
        sandbox: Sandbox, kind: str, **source: object
    ) -> tuple[str, set[str]]:
        """Write one item of ``kind`` holding ``FILES``; return its folder and entry."""
        folder, entry, placed = ITEMS[kind]
        _write(sandbox.library / folder, {**entry, **FILES})
        profile = "files" if kind == "files" else "claude"
        config = {
            "version": 1,
            "sources": {"l": {"path": sandbox.library.as_posix(), **source}},
            "destinations": {
                "target": {"profile": profile, "path": sandbox.root.as_posix()}
            },
            "routes": [
                {
                    "sources": ["l"],
                    "destinations": ["target"],
                    "include": [folder],
                    "plugins": "copy",
                }
            ],
        }
        sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")
        return placed, set(entry)

    @staticmethod
    def tree(root: Path) -> set[str]:
        """Return every file under ``root`` as relative paths."""
        return {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file()
        }

    @pytest.mark.parametrize("kind", list(ITEMS))
    def test_every_folder_kind_ships_its_dotfiles(
        self, sandbox: Sandbox, kind: str
    ) -> None:
        """Skills, ``files`` folders, and copied plugins follow one rule."""
        placed, entry = self.configure(sandbox, kind)

        status, text = sandbox.run("sync", "--json")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert self.tree(sandbox.root / placed) == DELIVERED | entry, (
            f"Unexpected delivery for {kind}"
        )
        (destination,) = json.loads(text)["destinations"]
        found = [
            (entry["path"], entry["sensitive"]) for entry in destination["withheld"]
        ]
        assert found == WITHHELD, f"Expected every withheld file, got {found!r}"

    def test_text_always_names_likely_secrets(self, sandbox: Sandbox) -> None:
        """Routine junk needs ``--verbose``; a file that may be a secret does not."""
        self.configure(sandbox, "skills")
        likely = "withheld (may hold secrets) l:skills/demo: .env"
        rest = "withheld l:skills/demo: .venv/, INTENT.md"

        _, brief = sandbox.run("plan")
        _, verbose = sandbox.run("plan", "--verbose")

        assert likely in brief, f"Expected the secret named, got {brief}"
        assert rest not in brief, f"Expected no routine names, got {brief}"
        assert likely in verbose, f"Expected the secret named, got {verbose}"
        assert rest in verbose, f"Expected the other names, got {verbose}"

    def test_a_custom_exclude_works_as_before(self, sandbox: Sandbox) -> None:
        """The old default, written out, still drops names at every depth."""
        placed, entry = self.configure(
            sandbox, "skills", exclude=[".*", "INTENT.md", "__pycache__"]
        )

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert self.tree(sandbox.root / placed) == entry, "Expected SKILL.md alone"
        assert "may hold secrets" not in text, f"Expected no secret notice, got {text}"

    def test_hidden_folders_are_still_not_items(self, sandbox: Sandbox) -> None:
        """A draft skill in a hidden folder is neither delivered nor an error."""
        self.configure(sandbox, "skills")
        _write(sandbox.library / "skills/.draft", {"SKILL.md": "broken"})
        config = json.loads(sandbox.config_path.read_text("utf-8"))
        config["routes"][0]["include"] = ["skills/*"]
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected .draft to be ignored, got {text}"
        assert not (sandbox.root / "skills/.draft").exists(), "Expected no draft"

    def test_a_package_that_is_one_skill_keeps_repository_files_out(
        self, sandbox: Sandbox
    ) -> None:
        """An APM skill at the repository root ships no repository settings."""
        _write(
            sandbox.library / "pkg",
            {
                "SKILL.md": SKILL.format(name="pkg"),
                ".gitignore": "x",
                ".github/workflows/ci.yml": "ci",
                "assets/.gitignore": "x",
            },
        )
        package = Sandbox(sandbox.environment, sandbox.library / "pkg")
        self.configure(package, "files", format="apm")
        config = json.loads(package.config_path.read_text("utf-8"))
        config["routes"][0]["include"] = ["skills/*"]
        config["destinations"]["target"]["profile"] = "claude"
        package.config_path.write_text(json.dumps(config), encoding="utf-8")

        status, text = package.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        found = {
            path
            for path in self.tree(package.root / "skills/pkg")
            if "/." in f"/{path}"
        }
        assert "assets/.gitignore" in found, f"Expected the nested file, got {found!r}"
        assert not found & {".gitignore", ".github/workflows/ci.yml"}, (
            f"Expected no repository settings, got {found!r}"
        )


class TestAllowList:
    """``allow`` patterns, matched against paths in the library (decision 0042)."""

    @pytest.mark.parametrize(
        ("pattern", "path", "allowed"),
        [
            ("skills/a/x/.env", "x/.env", True),
            ("skills/a/x/.env", ".env", False),
            ("skills/b/x/.env", "x/.env", False),
            ("skills/*/x/.env", "x/.env", True),
            ("skills/a/*/.env", "x/y/.env", False),
            ("skills/a/**/.env", "x/y/.env", True),
            ("skills/a/**/.env", ".env", True),
            ("**/.env", "x/.env", True),
            ("skills/a/.e*", ".env", True),
            # A leading dot must be written out
            ("skills/a/**", ".env", False),
            ("skills/a/*", ".env", False),
            ("skills/a/?env", ".env", False),
            ("skills/a/[.]env", ".env", False),
            ("skills/a/**/.env", ".cache/.env", False),
            ("skills/a/*", "INTENT.md", True),
            ("skills/a/.ENV", ".env", False),
        ],
    )
    def test_matches_paths(self, pattern: str, path: str, *, allowed: bool) -> None:
        """Wildcards stay inside folders and never match a leading dot."""
        contents = Contents(exceptions=Exceptions(AllowList([pattern]), "skills/a"))
        found = contents.withhold(path)
        assert (found is None) is allowed, f"{pattern} on {path}: {found!r}"

    @pytest.mark.parametrize(
        ("pattern", "reached"),
        [
            ("skills/a/.cache/x.json", True),
            ("skills/a/.cache/**/x.json", True),
            ("skills/a/.cache", False),
            ("skills/a/**/x.json", False),
            ("skills/a/*/x.json", False),
            ("skills/a/.git/x.json", False),
        ],
    )
    def test_reaches_only_folders_it_names(
        self, pattern: str, *, reached: bool
    ) -> None:
        """A withheld folder is entered only for a pattern that spells it out."""
        contents = Contents(exceptions=Exceptions(AllowList([pattern]), "skills/a"))
        assert contents.exceptions.reaches(".cache", inside=False) is reached, (
            f"Unexpected for {pattern}"
        )

    def test_spans_folders_only_inside_a_named_folder(self) -> None:
        """``**`` continues below a withheld folder, but never enters one."""
        contents = Contents(
            exceptions=Exceptions(AllowList(["skills/a/.cache/**/x.json"]), "skills/a")
        )
        assert contents.exceptions.reaches(".cache/v1", inside=True), (
            "Expected v1 entered"
        )
        assert not contents.exceptions.reaches(".cache/.git", inside=True), (
            "Expected no .git"
        )

    def test_a_file_already_delivered_does_not_use_a_pattern(self) -> None:
        """Only a pattern that changed something counts as used."""
        allow = AllowList(["skills/a/a.txt", "skills/a/.env"])
        contents = Contents(exceptions=Exceptions(allow, "skills/a"))
        for path in ("a.txt", ".env"):
            assert contents.withhold(path) is None, f"Expected {path} delivered"
        assert allow.unused == ("skills/a/a.txt",), f"Got {allow.unused!r}"


class TestAllowDelivery:
    """``allow`` from the configuration file to the destination."""

    @pytest.mark.parametrize("kind", list(ITEMS))
    def test_lets_named_paths_in_and_keeps_every_other_default(
        self, sandbox: Sandbox, kind: str
    ) -> None:
        """One rule for skills, ``files`` folders, and copied plugins."""
        folder = ITEMS[kind][0]
        _write(
            sandbox.library / folder,
            {
                ".cache/keep.json": "{}",
                ".cache/drop.json": "{}",
                ".cache/deep/drop.json": "{}",
                ".aws/config": "x",
                ".aws/.env": "x",
                "sub/.env": "x",
            },
        )
        allow = [f"{folder}/{path}" for path in (".env", ".cache/keep.json", ".aws")]
        placed, entry = TestDelivery.configure(sandbox, kind, allow=allow)

        status, text = sandbox.run("sync", "--json")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert TestDelivery.tree(sandbox.root / placed) == (
            DELIVERED | entry | {".env", ".cache/keep.json", ".aws/config"}
        ), f"Unexpected delivery for {kind}"
        report = json.loads(text)
        assert report["warnings"] == [], f"Got {report['warnings']!r}"
        found = [
            (file["path"], file["sensitive"])
            for file in report["destinations"][0]["withheld"]
        ]
        assert found == [
            (".aws/.env", True),
            (".cache/deep/", False),
            (".cache/drop.json", False),
            (".venv/", False),
            ("INTENT.md", False),
            ("sub/.env", True),
        ], f"Expected the rest listed, got {found!r}"

    def test_spans_subfolders_of_a_withheld_folder(self, sandbox: Sandbox) -> None:
        """``**`` finds a file at any depth below the folder the pattern names."""
        _write(
            sandbox.library / "skills/demo/.cache",
            {"x.json": "", "v1/x.json": "", "v1/a/x.json": "", "v1/drop": ""},
        )
        placed, _ = TestDelivery.configure(
            sandbox, "skills", allow=["skills/demo/.cache/**/x.json"]
        )

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        found = TestDelivery.tree(sandbox.root / placed / ".cache")
        assert found == {"x.json", "v1/x.json", "v1/a/x.json"}, f"Got {found!r}"

    def test_warns_when_a_plugin_file_is_copied_anyway(self, sandbox: Sandbox) -> None:
        """A manifest arrives whatever ``exclude`` says, so allowing it does nothing."""
        manifest = ".claude-plugin/plugin.json"
        placed, _ = TestDelivery.configure(
            sandbox, "plugins", exclude=[".*"], allow=[f"plugins/demo/{manifest}"]
        )

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert (sandbox.root / placed / manifest).is_file(), "Expected the manifest"
        assert "lets nothing in" in text, f"Expected a warning, got {text}"

    def test_wins_over_a_custom_exclude(self, sandbox: Sandbox) -> None:
        """The user's own ``exclude`` has exceptions too."""
        placed, entry = TestDelivery.configure(
            sandbox,
            "skills",
            exclude=[".*", "INTENT.md"],
            allow=["**/.gitignore"],
        )

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert TestDelivery.tree(sandbox.root / placed) == (
            entry | {"assets/.gitignore"}
        ), "Expected the one exception"

    def test_reaches_the_skills_of_an_expanded_plugin(self, sandbox: Sandbox) -> None:
        """A plugin's skill is named by its path in the library."""
        _write(
            sandbox.library / "plugins/kit/skills/lint",
            {"SKILL.md": SKILL.format(name="lint"), ".env": "x"},
        )
        TestDelivery.configure(
            sandbox, "skills", allow=["plugins/kit/skills/lint/.env"]
        )
        config = json.loads(sandbox.config_path.read_text("utf-8"))
        config["routes"][0].update(plugins="expand", include=["skills/lint"])
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

        status, text = sandbox.run("sync")

        assert status == 0, f"Expected a clean sync, got {text}"
        assert (sandbox.root / "skills/lint/.env").is_file(), f"Expected .env: {text}"

    def test_warns_about_a_pattern_that_lets_nothing_in(self, sandbox: Sandbox) -> None:
        """A typo is reported and does not fail the run."""
        TestDelivery.configure(sandbox, "skills", allow=["skills/demo/typo/.env"])

        status, text = sandbox.run("plan")

        assert status == 0, f"Expected no failure, got {text}"
        assert (
            "warning: source 'l': allow pattern 'skills/demo/typo/.env' lets nothing in"
        ) in text, f"Expected a warning, got {text}"

    @pytest.mark.parametrize(
        "pattern",
        [
            ".env",
            "*",
            "*/.env",
            "skills/demo",
            "agents/a/.env",
            "/skills/demo/.env",
            "skills/demo/../.env",
            "skills\\demo\\.env",
            "skills/demo/.aws/",
        ],
    )
    def test_refuses_patterns_that_cannot_match(
        self, sandbox: Sandbox, pattern: str
    ) -> None:
        """A bare name or malformed path is a configuration error."""
        TestDelivery.configure(sandbox, "skills", allow=[pattern])

        with pytest.raises(ConfigurationError, match="is not a path inside an item"):
            sandbox.load()


def test_the_guide_lists_every_default() -> None:
    """The guide is the reference, so it may not fall behind the code."""
    guide = Path(__file__).parents[1] / "docs/guides/configuration.md"
    section = guide.read_text("utf-8").split("### What is left out")[1].split("####")[0]
    listed = set(re.findall(r"`([^`\n]+)`", section.lower().replace(r"\*", "*")))
    patterns = {*SENSITIVE, *SETTINGS_TEMPLATES, *JUNK, *map(str.lower, NOTES)}
    assert patterns <= listed, f"Missing from the guide: {patterns - listed}"
