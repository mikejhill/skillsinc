"""Test shared skill homes and harness-neutral copy fidelity."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.conftest import Builder

from skillsinc.models import Asset, Customization, Document, Frontmatter, Kind, Support
from skillsinc.paths import Environment
from skillsinc.profiles.base import Profile, expand_braces
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.profiles.shared import AgentsProfile, FilesProfile, GenericProfile


class TestAgentsProfile:
    """The shared agents home supports only skill packages."""

    def test_skill_preserves_assets_and_executable_flag(self) -> None:
        """Copy nested skill assets without losing their executable metadata."""
        item = Builder.item(
            assets=(Asset(path="scripts/run.sh", content=b"run", executable=True),)
        )

        result = AgentsProfile().render(item)

        assert [
            (output.path, output.content, output.executable) for output in result.files
        ] == [
            ("skills/sample/SKILL.md", item.document.raw, False),
            ("skills/sample/scripts/run.sh", b"run", True),
        ], f"Expected complete skill package, got {result!r}"

    @pytest.mark.parametrize(
        "kind", [Kind.INSTRUCTION, Kind.AGENT, Kind.PROMPT, Kind.MCP, Kind.RESOURCE]
    )
    def test_non_skills_are_refused(self, kind: Kind) -> None:
        """Refuse kinds outside the shared Agent Skills format."""
        result = AgentsProfile().render(Builder.item(kind))

        assert result.unsupported == f"the agents profile has no location for {kind}", (
            f"Expected kind refusal, got {result!r}"
        )

    def test_default_path_uses_shared_home(self, environment: Environment) -> None:
        """Use the injected shared agents directory."""
        result = AgentsProfile().default_path(environment)

        assert result == environment.home / ".agents", (
            f"Expected shared home, got {result}"
        )


class TestGenericProfile:
    """Generic copies use authored file names without conversion."""

    @pytest.mark.parametrize(
        "kind", [kind for kind in Kind if kind not in {Kind.FILES, Kind.PLUGIN}]
    )
    def test_copies_each_kind_verbatim(self, kind: Kind) -> None:
        """Preserve bytes and original names for every customization kind."""
        item = Builder.item(kind)
        expected = (
            "skills/sample/SKILL.md" if kind is Kind.SKILL else f"{kind}/sample.md"
        )

        result = GenericProfile().render(item)

        assert (result.files[0].path, result.files[0].content, result.losses) == (
            expected,
            item.document.raw,
            (),
        ), f"Expected exact copy at {expected}, got {result!r}"

    def test_generic_requires_explicit_root(self, environment: Environment) -> None:
        """No generic root is inferred from the user environment."""
        result = GenericProfile().default_path(environment)

        assert result is None, f"Expected no default generic path, got {result}"


def files_item() -> Customization:
    """Return a ``files`` folder item with a nested, executable file."""
    return Customization(
        Kind.FILES,
        "acme",
        "library",
        Document({}, "", b""),
        "acme",
        (
            Asset("acme/acme-java.md", b"Java.\n"),
            Asset("acme/bin/run.sh", b"run", executable=True),
        ),
    )


class TestFilesProfile:
    """A files destination places each item at ``<path>/<name>``, byte for byte."""

    def test_copies_files_items_at_their_name(self) -> None:
        """Keep bytes, nesting, and the executable bit, with no kind folder."""
        result = FilesProfile().render(files_item())

        assert [
            (output.path, output.content, output.executable) for output in result.files
        ] == [
            ("acme/acme-java.md", b"Java.\n", False),
            ("acme/bin/run.sh", b"run", True),
        ], f"Expected the folder at its name, got {result!r}"

    @pytest.mark.parametrize(
        "kind", [kind for kind in Kind if kind not in {Kind.FILES, Kind.PLUGIN}]
    )
    def test_refuses_every_other_kind(self, kind: Kind) -> None:
        """Only files items belong in a files destination."""
        result = FilesProfile().render(Builder.item(kind))

        assert result.unsupported == (
            f"a files destination holds only files items and copied plugins, not {kind}"
        ), f"Expected refusal, got {result!r}"

    def test_needs_an_explicit_path(self, environment: Environment) -> None:
        """No default directory exists at the user level or in a project."""
        profile = FilesProfile()

        assert (
            profile.default_path(environment),
            profile.scoped(environment.home).default_path(environment),
        ) == (None, None), "Expected no default files path"

    def test_generic_copies_files_under_a_kind_folder(self) -> None:
        """The generic profile keeps the library layout: ``files/<name>``."""
        result = GenericProfile().render(files_item())

        assert [output.path for output in result.files] == [
            "files/acme/acme-java.md",
            "files/acme/bin/run.sh",
        ], f"Expected the library layout, got {result!r}"

    @pytest.mark.parametrize("name", ["claude", "copilot", "vscode", "codex", "agents"])
    def test_harness_profiles_refuse_with_a_hint(self, name: str) -> None:
        """Every harness profile points files items at a files destination."""
        for project in (None, Path("/repo")):
            profile = ProfileRegistry().get(name).scoped(project)

            result = profile.render(files_item())

            assert profile.support[Kind.FILES] is Support.UNSUPPORTED, (
                f"Expected {name} to list files as unsupported"
            )
            assert result.unsupported is not None, f"Expected refusal, got {result!r}"
            assert "files profile" in result.unsupported, (
                f"Expected the files hint from {name}, got {result!r}"
            )


class TestProfile:
    """Common glob normalization handles global and empty scope values."""

    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            ({}, None),
            ({"applyTo": ""}, None),
            ({"applyTo": ["**", "**/*", "*"]}, None),
            ({"applyTo": " *.py, ,*.js "}, ["*.py", "*.js"]),
            ({"paths": ["src/*.{ts,tsx}", "*.py"]}, ["src/*.{ts,tsx}", "*.py"]),
            ({"paths": "src/*.{ts,tsx}"}, ["src/*.{ts,tsx}"]),
            ({"paths": ["**"]}, None),
            ({"paths": None}, None),
            ({"applyTo": None, "paths": ["*.py"]}, None),
        ],
    )
    def test_normalizes_apply_to(
        self, header: Frontmatter, expected: list[str] | None
    ) -> None:
        """Return scoped globs only when the scope is more specific than global."""
        result = Profile.apply_to(header)

        assert result == expected, f"Expected globs {expected!r}, got {result!r}"

    @pytest.mark.parametrize(
        ("glob", "expected"),
        [
            ("*.py", ["*.py"]),
            ("src/*.{ts,tsx}", ["src/*.ts", "src/*.tsx"]),
            ("{a,b}/{c,d}", ["a/c", "a/d", "b/c", "b/d"]),
            ("x.{a,{b,c}}", ["x.a", "x.b", "x.c"]),
            ("{only}.md", ["{only}.md"]),
            ("{open,", ["{open,"]),
            ("a[,]b", ["a[,]b"]),
            ("x[{,}]y.{a,b}", ["x[{,}]y.a", "x[{,}]y.b"]),
            ("a[b{c,d}", ["a[bc", "a[bd"]),
        ],
    )
    def test_expands_braces(self, glob: str, expected: list[str]) -> None:
        """Expand brace alternatives the way Claude Code reads them."""
        result = expand_braces(glob)

        assert result == expected, f"Expected {expected!r}, got {result!r}"

    def test_expansion_past_the_limit_is_left_as_written(self) -> None:
        """Stop expanding once a glob exceeds the pattern budget."""
        glob = "{a,b}" * 4

        assert expand_braces(glob, limit=8) == [glob], "Expected no expansion"
        assert expand_braces(glob, limit=2) == [glob], "Expected no nested expansion"
        assert len(expand_braces(glob, limit=16)) == 16, "Expected 16 patterns"

    def test_body_without_variables_has_no_losses(self) -> None:
        """Plain prompt bodies require no variable conversion warning."""
        result = Profile.variable_losses("Plain body")

        assert result == [], f"Expected no variable loss, got {result!r}"
