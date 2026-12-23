"""Run ``skillsinc`` as a separate process the way users and schedulers do."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from tests.e2e.conftest import Cli, Harnesses

from skillsinc.jsonc import Jsonc


def _files(root: Path) -> list[str]:
    """Return every file under ``root`` as a sorted relative POSIX path."""
    return sorted(
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    )


class TestEntryPoint:
    """Process-level behavior that needs no configuration."""

    def test_version_matches_package_metadata(self, cli: Cli) -> None:
        """``--version`` prints the installed distribution's version."""
        result = cli.run("--version")

        expected = f"skillsinc {version('skillsinc')}"
        assert (result.status, result.stdout.strip()) == (0, expected), (
            f"Expected exit 0 and {expected!r}, got {result.status}: {result!r}"
        )

    def test_harnesses_lists_every_harness(self, cli: Cli) -> None:
        """``harnesses`` prints a row for each built-in harness."""
        result = cli.run("harnesses")

        names = {line.split()[0] for line in result.stdout.splitlines()[1:] if line}
        expected = {
            "claude",
            "copilot",
            "vscode",
            "codex",
            "agents",
            "generic",
            "files",
        }
        assert (result.status, names) == (0, expected), (
            f"Expected exit 0 and {expected!r}, got {result.status}: {names!r}"
        )

    def test_unknown_command_is_a_usage_error(self, cli: Cli) -> None:
        """An unknown command exits 2 with usage on stderr and nothing on stdout."""
        result = cli.run("frobnicate")

        assert (result.status, result.stdout) == (2, ""), (
            f"Expected exit 2 with empty stdout, got {result.status}: {result!r}"
        )
        assert "usage:" in result.stderr, f"Expected usage text, got {result.stderr!r}"

    def test_plan_without_configuration_is_a_configuration_error(
        self, cli: Cli
    ) -> None:
        """``plan`` before ``init`` exits 2, names the missing file, writes nothing."""
        result = cli.run("plan")

        assert result.status == 2, f"Expected exit 2, got {result.status}: {result!r}"
        assert "config.json" in result.stderr, (
            f"Expected the missing file named on stderr, got {result.stderr!r}"
        )
        assert _files(cli.home) == [], (
            f"Expected no files written, got {_files(cli.home)!r}"
        )


class TestFirstRun:
    """Process-level onboarding, explicit distribution, and convergence."""

    def test_inherited_harness_overrides_cannot_escape_the_test_home(
        self, home: Path, library: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Process fixtures isolate user-specific harness paths and Python imports."""
        outside = home.parent / "inherited-harness"
        outside.mkdir()
        for name in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "CODEX_HOME"):
            monkeypatch.setenv(name, str(outside))
        monkeypatch.setenv("PYTHONPATH", str(outside))
        (home / ".codex").mkdir()
        cli = Cli(home)

        result = cli.run("init", "--source", str(library))

        assert result.status == 0, f"Expected isolated initialization: {result!r}"
        assert cli.run("sync").status == 0, "Expected isolated sync"
        assert list(outside.iterdir()) == [], "Expected inherited paths untouched"
        assert (home / ".agents/skills/review/SKILL.md").is_file(), (
            "Expected synthetic home skill discovery"
        )

    def test_codex_only_init_installs_authored_skills(
        self, cli: Cli, library: Path
    ) -> None:
        """Ordinary initialization connects Codex to shared skill discovery."""
        (cli.home / ".codex").mkdir()
        before = (library / "skills/review/SKILL.md").read_bytes()

        init = cli.run("init", "--source", str(library))
        assert init.status == 0, f"Expected first-run init: {init!r}"
        assert not (cli.home / ".agents").exists(), "Expected no implicit sync"
        sync = cli.run("sync")

        assert sync.status == 0, f"Expected first-run sync: {sync!r}"
        assert (cli.home / ".agents/skills/review/SKILL.md").read_bytes() == before, (
            "Expected Codex's shared skill installed without optional guidance"
        )

    def test_sync_preserves_unmanaged_staging_name(
        self, cli: Cli, library: Path
    ) -> None:
        """A new skill cannot consume an existing unowned temporary-looking file."""
        (cli.home / ".agents").mkdir()
        assert cli.run("init", "--source", str(library)).status == 0
        existing = cli.home / ".agents/skills/review/.SKILL.md.skillsinc-tmp"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"Unmanaged user content")

        result = cli.run("sync")

        assert result.status == 0, f"Expected safe first sync: {result!r}"
        assert existing.read_bytes() == b"Unmanaged user content", (
            "Expected the unowned file preserved without --adopt"
        )
        assert (existing.parent / "SKILL.md").read_bytes() == (
            library / "skills/review/SKILL.md"
        ).read_bytes(), "Expected authored content installed"

    def test_aliased_config_cannot_overwrite_guidance(self, cli: Cli) -> None:
        """Reject parent-component aliases before creating either guidance file."""
        root = cli.home / "library"
        root.mkdir()
        config = root / "instructions/../instructions/skillsinc.instructions.md"

        result = cli.run(
            "init", "--source", str(root), "--config", str(config), "--with-guidance"
        )

        assert result.status == 2, f"Expected alias conflict, got {result!r}"
        assert "overlaps" in result.stderr, f"Expected overlap detail, got {result!r}"
        assert list(root.iterdir()) == [], "Expected no config or guidance writes"

    def test_codex_only_bootstrap_distributes_the_skill(self, cli: Cli) -> None:
        """Onboarding connects Codex's instructions and shared skill discovery."""
        (cli.home / ".codex").mkdir()

        init = cli.run("init", "--with-guidance")

        assert init.status == 0, f"Expected bootstrap success, got {init!r}"
        assert not (cli.home / ".agents").exists(), "Expected no implicit sync"
        result = cli.run("sync")
        assert result.status == 0, f"Expected bootstrap sync, got {result!r}"
        assert (cli.home / ".agents/skills/skillsinc/SKILL.md").is_file(), (
            "Expected Codex's shared SkillSinc skill"
        )
        assert "Manage shared guidance with SkillSinc" in (
            cli.home / ".codex/AGENTS.md"
        ).read_text(encoding="utf-8"), "Expected the companion instruction"

    def test_optional_guidance_and_conflicting_repeat(self, cli: Cli) -> None:
        """Opt-in writes source assets only and refuses later customizations."""
        Harnesses.install(cli.home)
        first = cli.run("init", "--with-guidance")
        root = cli.home / ".config/skillsinc/library"
        instruction = root / "instructions/skillsinc.instructions.md"
        config_before = cli.config_file.read_bytes()
        repeat = cli.run("init", "--force", "--with-guidance")

        assert first.status == repeat.status == 0, (
            f"Expected repeatable opt-in, got {first!r}, {repeat!r}"
        )
        assert not cli.state_directory.exists(), "Expected no implicit sync state"
        assert _files(cli.home / ".codex") == [], "Expected no implicit harness edit"
        assert not (root / ".git").exists(), "Expected no Git initialization"
        instruction.write_text("User customization", encoding="utf-8")
        conflict = cli.run("init", "--force", "--with-guidance")

        assert conflict.status == 2, f"Expected configuration error, got {conflict!r}"
        assert "guidance conflicts" in conflict.stderr, (
            f"Expected actionable configuration error, got {conflict!r}"
        )
        assert cli.config_file.read_bytes() == config_before, (
            "Expected conflict to preserve existing configuration"
        )
        assert instruction.read_text(encoding="utf-8") == "User customization", (
            "Expected customized guidance preserved"
        )

    def test_init_detects_every_installed_harness(
        self, cli: Cli, library: Path
    ) -> None:
        """``init`` routes the library to each harness whose folder exists."""
        Harnesses.install(cli.home)

        result = cli.run("init", "--source", str(library))

        text = cli.config_file.read_text(encoding="utf-8")
        config = json.loads(Jsonc.blank_trailing_commas(Jsonc.blank_comments(text)))
        routes = config["routes"][0]["destinations"]
        expected = ["claude", "copilot", "vscode", "codex", "agents"]
        assert (result.status, routes) == (0, expected), (
            f"Expected exit 0 routing to {expected!r}, got {result.status}: {routes!r}"
        )

    def test_plan_previews_without_writing(self, cli: Cli, library: Path) -> None:
        """``plan`` lists creates for every harness and leaves them empty."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0

        result = cli.run("plan")

        assert result.status == 0, f"Expected exit 0, got {result.status}: {result!r}"
        assert "create" in result.stdout, f"Expected creates, got {result.stdout!r}"
        written = [
            name
            for name in (".claude", ".copilot", ".codex", ".agents")
            if any((cli.home / name).iterdir())
        ]
        assert written == [], f"Expected no harness written, got {written!r}"

    def test_sync_writes_each_harness_then_converges(
        self, cli: Cli, library: Path
    ) -> None:
        """``sync`` writes every harness's layout; the next ``plan`` is empty."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0

        sync = cli.run("sync")
        after = cli.run("plan", "--json")

        assert sync.status == 0, f"Expected exit 0, got {sync.status}: {sync!r}"
        expected = {
            ".claude": [
                "agents/reviewer.md",
                "commands/explain.md",
                "rules/python.md",
                "skills/review/SKILL.md",
                "skills/review/references/checklist.md",
            ],
            ".copilot": [
                "agents/reviewer.agent.md",
                "instructions/python.instructions.md",
                "mcp-config.json",
            ],
            ".agents": [
                "skills/review/SKILL.md",
                "skills/review/references/checklist.md",
            ],
        }
        # Copilot CLI reads skills from ~/.agents, so it gets no copy of its own
        actual = {name: _files(cli.home / name) for name in expected}
        assert actual == expected, f"Expected {expected!r}, got {actual!r}"
        claude_json = json.loads((cli.home / ".claude.json").read_text("utf-8"))
        assert claude_json["mcpServers"]["github"]["command"] == "gh-mcp", (
            f"Expected the server in ~/.claude.json, got {claude_json!r}"
        )
        report = after.json()
        changes = [d["changes"] for d in report["destinations"] if d["changes"]]
        assert (after.status, report["ok"], changes) == (0, True, []), (
            f"Expected a converged plan, got {after.status}: {report!r}"
        )

    def test_intent_files_are_never_distributed(self, cli: Cli, library: Path) -> None:
        """``INTENT.md`` in the library reaches no harness."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0

        assert cli.run("sync").status == 0

        leaked = [path for path in _files(cli.home) if path.endswith("INTENT.md")]
        assert leaked == [], f"Expected no INTENT.md copies, got {leaked!r}"


class TestLibraryChanges:
    """Later syncs follow edits and removals in the library."""

    def test_edit_then_removal_reaches_every_harness(
        self, cli: Cli, library: Path
    ) -> None:
        """An edited skill is rewritten; a removed agent is deleted everywhere."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        assert cli.run("sync").status == 0
        skill = library / "skills/review/SKILL.md"
        skill.write_text(
            "---\nname: review\ndescription: Review a change\n---\nUpdated.\n",
            encoding="utf-8",
            newline="\n",
        )
        (library / "agents/reviewer.agent.md").unlink()

        result = cli.run("sync")

        body = (cli.home / ".claude/skills/review/SKILL.md").read_text("utf-8")
        assert (result.status, body.endswith("Updated.\n")) == (0, True), (
            f"Expected the edit synced, got {result.status}: {body!r}"
        )
        remaining = [
            path
            for path in (
                cli.home / ".claude/agents/reviewer.md",
                cli.home / ".copilot/agents/reviewer.agent.md",
                cli.home / ".codex/agents/reviewer.toml",
            )
            if path.exists()
        ]
        assert remaining == [], f"Expected agent copies deleted, got {remaining!r}"

    def test_unreadable_library_deletes_nothing(self, cli: Cli, library: Path) -> None:
        """A missing library fails the run and leaves every synced file in place."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        assert cli.run("sync").status == 0
        before = _files(cli.home / ".claude")
        shutil.rmtree(library)

        result = cli.run("sync")

        assert result.status == 1, f"Expected exit 1, got {result.status}: {result!r}"
        after = _files(cli.home / ".claude")
        assert after == before, f"Expected {before!r} untouched, got {after!r}"


class TestSafety:
    """Files SkillSinc does not own are never overwritten silently."""

    def test_unmanaged_file_blocks_until_adopted(self, cli: Cli, library: Path) -> None:
        """A user's file at a target path blocks ``sync``; ``--adopt`` takes it."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        mine = cli.home / ".claude/agents/reviewer.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("my own agent\n", encoding="utf-8")

        blocked = cli.run("sync")
        kept = mine.read_text(encoding="utf-8")
        adopted = cli.run("sync", "--adopt")

        assert (blocked.status, kept) == (1, "my own agent\n"), (
            f"Expected exit 1 with the file kept, got {blocked.status}: {kept!r}"
        )
        assert adopted.status == 0, (
            f"Expected --adopt to succeed, got {adopted.status}: {adopted!r}"
        )
        assert "Review carefully." in mine.read_text(encoding="utf-8"), (
            "Expected the adopted file replaced by the library's agent"
        )

    def test_user_settings_survive_a_shared_config_edit(
        self, cli: Cli, library: Path
    ) -> None:
        """Keys a user wrote in ``~/.claude.json`` survive adding a server."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        shared = cli.home / ".claude.json"
        shared.write_text(
            json.dumps({"theme": "dark", "mcpServers": {"mine": {"command": "x"}}}),
            encoding="utf-8",
        )

        result = cli.run("sync")

        data = json.loads(shared.read_text(encoding="utf-8"))
        assert result.status == 0, f"Expected exit 0, got {result.status}: {result!r}"
        assert data["theme"] == "dark", f"Expected user key kept, got {data!r}"
        assert set(data["mcpServers"]) == {"mine", "github"}, (
            f"Expected both servers, got {data['mcpServers']!r}"
        )

    def test_held_lock_refuses_a_second_run(self, cli: Cli, library: Path) -> None:
        """A live lock file makes ``sync`` exit 1 without writing."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        cli.state_directory.mkdir(parents=True)
        (cli.state_directory / "sync.lock").write_text(
            f"{os.getpid()}\n", encoding="utf-8"
        )

        result = cli.run("sync")

        assert result.status == 1, f"Expected exit 1, got {result.status}: {result!r}"
        assert "in progress" in result.stderr, (
            f"Expected the lock named on stderr, got {result.stderr!r}"
        )
        assert _files(cli.home / ".claude") == [], "Expected no writes under a lock"


class TestScheduling:
    """What a scheduler runs, and what ``schedule`` would register."""

    def test_scheduled_sync_writes_only_the_log(self, cli: Cli, library: Path) -> None:
        """``sync --log-file`` prints nothing and appends the report to the log."""
        Harnesses.install(cli.home)
        cli.run("init", "--source", str(library))
        log = cli.state_directory / "sync.log"

        result = cli.run("sync", "--log-file", str(log))

        assert (result.status, result.stdout, result.stderr) == (0, "", ""), (
            f"Expected a silent run, got {result!r}"
        )
        text = log.read_text(encoding="utf-8")
        assert "skillsinc sync" in text, f"Expected a run header in {text}"
        assert "claude" in text, f"Expected the report in {text}"

    def test_echoed_sync_prints_and_logs(self, cli: Cli, library: Path) -> None:
        """``--echo`` prints the logged report as UTF-8 whatever the locale."""
        Harnesses.install(cli.home)
        skill = library / "skills" / "café"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: café\ndescription: Test.\n---\n", encoding="utf-8"
        )
        cli.run("init", "--source", str(library))
        log = cli.state_directory / "sync.log"
        cli.environment["PYTHONIOENCODING"] = "cp1252"

        result = cli.run("sync", "--log-file", str(log), "--echo")

        text = log.read_text(encoding="utf-8")
        assert result.status == 1, f"Expected the name refused, got {result!r}"
        assert "café" in result.stdout, f"Expected UTF-8 text, got {result.stdout}"
        assert result.stdout in text, f"Expected the printed report in {text}"

    @pytest.mark.skipif(sys.platform == "win32", reason="closes POSIX descriptors")
    @pytest.mark.parametrize("redirect", [">&- 2>&-", "| true"])
    def test_echo_without_a_reader_still_syncs(
        self, cli: Cli, library: Path, redirect: str
    ) -> None:
        """Missing streams and a broken pipe leave the run and its log intact."""
        Harnesses.install(cli.home)
        cli.run("init", "--source", str(library))
        log = cli.state_directory / "sync.log"
        code = cli.home / "code"
        argv = [*cli.command, "sync", "--log-file", str(log), "--echo"]
        # The delay lets `true` exit first, so the first write breaks
        script = f"(sleep 0.3; {shlex.join(argv)}; echo $? >{code}) {redirect}"

        subprocess.run(  # noqa: S602 - the test builds the script
            script, shell=True, check=False, cwd=cli.home, env=cli.environment
        )

        assert code.read_text(encoding="utf-8").strip() == "0", "Expected exit 0"
        text = log.read_text(encoding="utf-8")
        assert "claude" in text, f"Expected the whole report in {text}"

    def test_dry_run_shows_the_launchd_agent(self, cli: Cli) -> None:
        """``schedule install --dry-run`` prints the agent and registers nothing."""
        result = cli.run(
            "schedule",
            "install",
            "--scheduler",
            "launchd",
            "--interval",
            "5m",
            "--dry-run",
        )

        assert result.status == 0, f"Expected exit 0, got {result!r}"
        assert "<integer>300</integer>" in result.stdout, (
            f"Expected a 300-second interval, got {result.stdout}"
        )
        agents = cli.home / "Library" / "LaunchAgents"
        assert not agents.exists(), f"Expected nothing written to {agents}"

    def test_invalid_interval_is_a_usage_error(self, cli: Cli) -> None:
        """An interval below one minute exits 2 before touching any scheduler."""
        result = cli.run("schedule", "install", "--interval", "10s")

        assert result.status == 2, f"Expected exit 2, got {result!r}"
        assert "from 1m to 31d" in result.stderr, f"Expected the range: {result!r}"


class TestRemoteSource:
    """A Git remote as a source, through the installed command (decision 0019)."""

    @staticmethod
    def _publish(library: Path, remote: Path) -> None:
        """Commit ``library`` and push it to a new bare repository."""
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        for argv in (
            ["init", "--quiet", "--initial-branch=main", str(library)],
            ["-C", str(library), "add", "--all"],
            ["-C", str(library), *identity, "commit", "--quiet", "-m", "library"],
            ["clone", "--quiet", "--bare", str(library), str(remote)],
        ):
            subprocess.run(["git", *argv], check=True, capture_output=True)  # noqa: S603, S607

    def test_sync_from_remote_survives_an_outage(
        self, cli: Cli, library: Path, tmp_path: Path
    ) -> None:
        """Remote items sync; an unreachable remote keeps them and exits 1."""
        remote = tmp_path / "remote.git"
        self._publish(library, remote)
        config = {
            "version": 1,
            "sources": {"shared": {"git": str(remote)}},
            "destinations": {"claude": {}},
            "routes": [{"sources": ["shared"], "destinations": ["claude"]}],
        }
        cli.config_file.parent.mkdir(parents=True)
        cli.config_file.write_text(json.dumps(config), encoding="utf-8")

        first = cli.run("sync")
        healthy = cli.run("status", "--json")

        assert first.status == 0, f"Expected exit 0, got {first!r}"
        skill = cli.home / ".claude" / "skills" / "review" / "SKILL.md"
        assert skill.is_file(), f"Expected {skill} synced from the remote"
        assert healthy.json()["ok"] is True, f"Expected healthy status: {healthy!r}"

        remote.rename(remote.with_name("moved.git"))
        outage = cli.run("sync")
        failing = cli.run("status")

        assert outage.status == 1, f"Expected exit 1, got {outage!r}"
        assert "Using cached commit" in outage.stdout, f"Expected a warning: {outage!r}"
        assert skill.is_file(), "Expected the cached copy to keep the skill"
        assert failing.status == 1, f"Expected status to exit 1: {failing!r}"
        assert "Needs attention: shared." in failing.stdout, f"Got {failing!r}"


class TestHistory:
    """Every sync process leaves a record that ``history`` reads back."""

    def test_syncs_from_any_trigger_are_listed_newest_first(
        self, cli: Cli, library: Path
    ) -> None:
        """A scheduled run, a failed run, and a manual run are all recorded."""
        Harnesses.install(cli.home)
        assert cli.run("init", "--source", str(library)).status == 0
        log = cli.state_directory / "sync.log"
        assert (
            cli.run("sync", "--trigger", "scheduled", "--log-file", str(log)).status
            == 0
        )
        (cli.state_directory / "sync.lock").write_text(
            f"{os.getpid()}\n", encoding="utf-8"
        )
        assert cli.run("sync", "--trigger", "tray").status == 1
        (cli.state_directory / "sync.lock").unlink()
        assert cli.run("sync").status == 0

        result = cli.run("history", "--json")

        runs = result.json()["runs"]
        assert result.status == 0, f"Expected exit 0, got {result!r}"
        assert [(run["trigger"], run["ok"]) for run in runs] == [
            ("manual", True),
            ("tray", False),
            ("scheduled", True),
        ], f"Got {runs}"
        assert runs[2]["counts"].get("create", 0) > 0, f"Got {runs[2]}"
        assert "in progress" in runs[1]["errors"][0], f"Got {runs[1]}"

    def test_history_text_before_any_sync(self, cli: Cli, library: Path) -> None:
        """A fresh install has nothing to show, and says so."""
        assert cli.run("init", "--source", str(library)).status == 0

        result = cli.run("history")

        assert (result.status, result.stdout) == (0, "No syncs recorded yet.\n")
