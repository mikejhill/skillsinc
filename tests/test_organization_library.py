"""The example organization library delivers hooks, instructions, and context files.

It is the end-to-end check for decisions 0036 and 0037: one shared library
gives every harness its skill-context hook, the fallback instruction, and
the organization's context folders under ``~/.agents/context``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.conftest import Sandbox

EXAMPLE = Path(__file__).parent.parent / "examples" / "organization-library"
HOOK = "uvx skill-context@1.0.0 hook"


@pytest.fixture
def organization(sandbox: Sandbox) -> Sandbox:
    """Install the example configuration and library beside the config file."""
    folder = sandbox.config_path.parent
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copytree(EXAMPLE / "library", folder / "library")
    shutil.copyfile(EXAMPLE / "config.jsonc", sandbox.config_path)
    for name in (".claude", ".copilot", ".codex", ".agents"):
        (sandbox.environment.home / name).mkdir()
    return sandbox


def handler() -> dict[str, object]:
    """Return the converted skill-context command handler."""
    return {"type": "command", "command": HOOK, "timeout": 30}


class TestOrganizationLibrary:
    """One sync delivers everything the skill-context framework needs."""

    def test_sync_delivers_every_part_and_converges(
        self, organization: Sandbox
    ) -> None:
        """Hooks keep their matchers, files land byte for byte, and plans settle."""
        home = organization.environment.home
        library = organization.config_path.parent / "library"

        status, output = organization.run("sync")

        assert status == 0, f"Expected a clean sync, got {status}: {output}"
        context = home / ".agents/context"
        for relative in (
            "acme-java/CONTEXT.md",
            "acme/acme-jira/CONTEXT.md",
            "acme/acme-jira/fields.md",
        ):
            assert (context / relative).read_bytes() == (
                library / "files" / relative
            ).read_bytes(), f"Expected {relative} copied byte for byte"
        settings = json.loads((home / ".claude/settings.json").read_text("utf-8"))
        assert settings["hooks"] == {
            "PostCompact": [{"hooks": [handler()]}],
            "PostToolUse": [{"matcher": "Skill", "hooks": [handler()]}],
            "UserPromptExpansion": [{"hooks": [handler()]}],
        }, f"Expected Claude hooks with the Skill matcher, got {settings!r}"
        codex = json.loads((home / ".codex/hooks.json").read_text("utf-8"))
        assert codex["hooks"] == {
            "PostCompact": [{"hooks": [handler()]}],
            "PostToolUse": [{"matcher": "Bash", "hooks": [handler()]}],
            "UserPromptSubmit": [{"hooks": [handler()]}],
        }, f"Expected Codex hooks with the Bash matcher, got {codex!r}"
        copilot = home / ".copilot/hooks/skill-context-copilot.json"
        assert (
            copilot.read_bytes()
            == (library / "hooks/skill-context-copilot.json").read_bytes()
        ), "Expected the Copilot hook file copied as written"
        assert not (home / ".copilot/hooks/skill-context-claude.json").exists(), (
            "Expected each harness to get only its own hook file"
        )
        assert "Skill context for" in (home / ".codex/AGENTS.md").read_text("utf-8"), (
            "Expected the fallback instruction in Codex's AGENTS.md"
        )
        assert (home / ".claude/rules/skill-context.md").is_file(), (
            "Expected the fallback instruction as a Claude rule"
        )
        assert (
            home / ".copilot/instructions/skill-context.instructions.md"
        ).is_file(), "Expected the fallback instruction for Copilot CLI"
        assert not (home / ".codex/config.toml").exists(), (
            "Expected Codex hooks kept out of config.toml"
        )
        status, report = organization.run("plan", "--json")
        assert status == 0, f"Expected a clean plan, got {report}"
        assert all(
            not destination["changes"]
            for destination in json.loads(report)["destinations"]
        ), f"Expected convergence, got {report}"

    def test_disabling_a_context_removes_only_it(self, organization: Sandbox) -> None:
        """A sub-organization disables files/acme-java and keeps the rest."""
        assert organization.run("sync")[0] == 0, "Expected the first sync"
        text = organization.config_path.read_text("utf-8").replace(
            '"acme": { "path": "./library" },',
            '"acme": { "path": "./library", "disabled": ["files/acme-java"] },',
        )
        organization.config_path.write_text(text, encoding="utf-8")

        status, output = organization.run("sync")

        context = organization.environment.home / ".agents/context"
        assert status == 0, f"Expected a clean sync, got {status}: {output}"
        assert not (context / "acme-java").exists(), "Expected acme-java removed"
        assert (context / "acme/acme-jira/CONTEXT.md").is_file(), (
            "Expected the rest of the organization's contexts kept"
        )

    def test_outer_destination_may_not_write_inside_a_files_destination(
        self, sandbox: Sandbox
    ) -> None:
        """A generic destination around a files destination is blocked on a clash."""
        outer = sandbox.environment.home / "out"
        (sandbox.library / "files/acme").mkdir(parents=True)
        (sandbox.library / "files/acme/a.md").write_text("A\n", encoding="utf-8")
        config = {
            "version": 1,
            "sources": {"library": {"path": sandbox.library.as_posix()}},
            "destinations": {
                "outer": {"profile": "generic", "path": outer.as_posix()},
                "inner": {"profile": "files", "path": (outer / "files").as_posix()},
            },
            "routes": [
                {
                    "sources": ["library"],
                    "destinations": ["outer"],
                    "include": ["files/*"],
                },
                {
                    "sources": ["library"],
                    "destinations": ["inner"],
                    "include": ["files/*"],
                },
            ],
        }
        sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected the outer destination blocked, got {output}"
        assert "inside or around destination 'inner'" in output, (
            f"Expected the nested clash reported, got {output}"
        )
        assert (outer / "files/acme/a.md").read_text("utf-8") == "A\n", (
            "Expected the inner destination still synced"
        )

    def test_removing_the_nested_destination_cleans_it_up(
        self, organization: Sandbox
    ) -> None:
        """A retired files destination inside a kept one is destroyed normally."""
        assert organization.run("sync")[0] == 0, "Expected the first sync"
        text = organization.config_path.read_text("utf-8")
        text = text.replace(
            '"context": { "profile": "files", "path": "~/.agents/context" },', ""
        ).replace(
            '{ "sources": ["acme"], "destinations": ["context"],'
            ' "include": ["files/*"] },',
            "",
        )
        organization.config_path.write_text(text, encoding="utf-8")

        status, output = organization.run("sync")

        home = organization.environment.home
        assert status == 0, f"Expected a clean sync, got {status}: {output}"
        assert not (home / ".agents/context/acme-java").exists(), (
            "Expected the retired destination's files removed"
        )
        assert (home / ".agents").is_dir(), "Expected the agents destination kept"


class TestFilesLayoutClashes:
    """Plans refuse layouts that would fail halfway through applying."""

    @staticmethod
    def configure(sandbox: Sandbox, config: dict[str, object]) -> None:
        """Write ``config`` as the sandbox configuration."""
        sandbox.config_path.parent.mkdir(parents=True, exist_ok=True)
        sandbox.config_path.write_text(json.dumps(config), encoding="utf-8")

    def test_file_and_folder_of_one_name_block_the_destination(
        self, sandbox: Sandbox, tmp_path: Path
    ) -> None:
        """One source's file ``acme`` leaves no folder for another's ``acme/``."""
        first, second = tmp_path / "first", tmp_path / "second"
        (first / "files").mkdir(parents=True)
        (first / "files/acme").write_text("file\n", encoding="utf-8")
        (second / "files/acme").mkdir(parents=True)
        (second / "files/acme/context.md").write_text("folder\n", encoding="utf-8")
        target = sandbox.environment.home / "ctx"
        self.configure(
            sandbox,
            {
                "version": 1,
                "sources": {
                    "first": {"path": first.as_posix()},
                    "second": {"path": second.as_posix()},
                },
                "destinations": {
                    "ctx": {"profile": "files", "path": target.as_posix()}
                },
                "routes": [{"sources": ["first", "second"], "destinations": ["ctx"]}],
            },
        )

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected the destination blocked, got {output}"
        assert "needs a folder" in output, f"Expected the clash named, got {output}"
        assert not target.exists(), "Expected nothing written"

    @pytest.mark.parametrize(
        ("first_file", "second_file", "message"),
        [
            ("Acme", "acme/context.md", "needs a folder"),
            ("Acme.md", "acme.md", "differ only in letter case"),
        ],
    )
    def test_case_only_differences_collide(
        self,
        sandbox: Sandbox,
        tmp_path: Path,
        first_file: str,
        second_file: str,
        message: str,
    ) -> None:
        """Paths are compared as case-insensitive file systems see them."""
        first, second = tmp_path / "first", tmp_path / "second"
        for root, relative in ((first, first_file), (second, second_file)):
            path = root / "files" / relative
            path.parent.mkdir(parents=True)
            path.write_text("x\n", encoding="utf-8")
        target = sandbox.environment.home / "ctx"
        self.configure(
            sandbox,
            {
                "version": 1,
                "sources": {
                    "first": {"path": first.as_posix()},
                    "second": {"path": second.as_posix()},
                },
                "destinations": {
                    "ctx": {"profile": "files", "path": target.as_posix()}
                },
                "routes": [{"sources": ["first", "second"], "destinations": ["ctx"]}],
            },
        )

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected the destination blocked, got {output}"
        assert message in output, f"Expected {message!r}, got {output}"
        assert not target.exists(), "Expected nothing written"

    def test_outer_file_around_a_nested_destination_blocks_it(
        self, sandbox: Sandbox
    ) -> None:
        """An outer file ``acme`` would stop ``acme/context`` from being created."""
        (sandbox.library / "files").mkdir()
        (sandbox.library / "files/acme").write_text("file\n", encoding="utf-8")
        outer = sandbox.environment.home / "out"
        self.configure(
            sandbox,
            {
                "version": 1,
                "sources": {"library": {"path": sandbox.library.as_posix()}},
                "destinations": {
                    "outer": {"profile": "files", "path": outer.as_posix()},
                    "inner": {
                        "profile": "files",
                        "path": (outer / "acme/context").as_posix(),
                    },
                },
                "routes": [
                    {
                        "sources": ["library"],
                        "destinations": ["outer"],
                        "include": ["files/acme"],
                    }
                ],
            },
        )

        status, output = sandbox.run("sync")

        assert status == 1, f"Expected the outer destination blocked, got {output}"
        assert "inside or around destination 'inner'" in output, (
            f"Expected the clash named, got {output}"
        )
        assert not (outer / "acme").exists(), "Expected no outer file written"
