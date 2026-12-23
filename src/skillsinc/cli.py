"""Command-line parsing into typed command settings."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Final

from skillsinc.history import Trigger
from skillsinc.paths import PROJECT_CONFIG, Environment
from skillsinc.schedule import (
    DEFAULT_INTERVAL,
    Scheduler,
    format_interval,
    parse_interval,
)
from skillsinc.settings import (
    HarnessesSettings,
    HistorySettings,
    InitSettings,
    McpImportSettings,
    PlanSettings,
    ProfilesSettings,
    ScheduleSettings,
    Settings,
    StatusSettings,
    TraySettings,
)

LOG_LEVELS: Final = ("DEBUG", "INFO", "WARNING", "ERROR")


class CommandLine:
    """Parser for the ``skillsinc`` command."""

    def __init__(self, environment: Environment) -> None:
        self._environment = environment
        self._parser = self._build_parser()

    def parse(self, argv: Sequence[str] | None = None) -> Settings:  # noqa: PLR0911
        """Parse ``argv`` into the settings for one command."""
        args = self._parser.parse_args(argv)
        command = str(args.command)
        log_level = str(args.log_level or ("INFO" if command == "tray" else "WARNING"))
        if command == "harnesses":
            return HarnessesSettings(log_level=log_level)
        if command == "tray":
            return TraySettings(self._tray_request(args), log_level)
        if command == "schedule":
            return ScheduleSettings(
                action=args.action,
                scheduler=args.scheduler,
                interval=getattr(args, "interval", DEFAULT_INTERVAL),
                config_path=self._environment.expand(args.config, Path.cwd())
                if getattr(args, "config", None)
                else None,
                dry_run=bool(getattr(args, "dry_run", False)),
                log_level=log_level,
            )

        if command == "init":
            return self._init(args, log_level)
        if args.config and args.user:
            self._parser.error("--config and --user cannot be combined")
        config_path = (
            Path(args.config)
            if args.config
            else self._environment.config_file(user=bool(args.user))
        )
        if command == "status":
            return StatusSettings(config_path, bool(args.json), log_level)
        if command == "mcp":
            return self._mcp_import(args, config_path, log_level)
        if command == "history":
            return HistorySettings(
                config_path, bool(args.json), int(args.limit), log_level
            )
        profiles = tuple(args.profile or ())
        if command == "profiles":
            return ProfilesSettings(config_path, bool(args.json), log_level, profiles)
        return PlanSettings(
            config_path=config_path,
            apply=command == "sync",
            destinations=tuple(args.destination or ()),
            adopt=bool(args.adopt),
            json_output=bool(args.json),
            verbose=bool(args.verbose),
            log_level=log_level,
            log_file=Path(args.log_file) if args.log_file else None,
            echo=bool(args.echo),
            profiles=profiles,
            trigger=Trigger(getattr(args, "trigger", Trigger.MANUAL.value)),
        )

    @staticmethod
    def _mcp_import(
        args: argparse.Namespace, config_path: Path, log_level: str
    ) -> McpImportSettings:
        """Return ``mcp import`` settings."""
        return McpImportSettings(
            config_path=config_path,
            name=str(args.name),
            destination=str(args.origin),
            log_level=log_level,
            source=args.into,
            rename=args.rename,
            secrets=tuple(args.secret or ()),
            force=bool(args.force),
            dry_run=bool(args.dry_run),
        )

    def _init(self, args: argparse.Namespace, log_level: str) -> InitSettings:
        """Return ``init`` settings; ``--project`` targets the working directory."""
        source = Path(args.source) if args.source else None
        if source is not None and not source.expanduser().is_dir():
            self._parser.error(f"--source is not a directory: {source}")
        project = bool(args.project)
        if args.config:
            config_path = Path(args.config)
        elif project:
            directory = self._environment.working_directory / PROJECT_CONFIG
            config_path = directory / "config.json"
        else:
            config_path = self._environment.default_config_file
        return InitSettings(
            config_path,
            source,
            bool(args.force),
            log_level,
            bool(args.with_guidance),
            project,
        )

    def _build_parser(self) -> argparse.ArgumentParser:
        """Define the commands and their options."""
        parser = argparse.ArgumentParser(
            prog="skillsinc",
            description=(
                "Sync one library of agent skills, instructions, agents, and prompts"
                " into every AI harness you use."
            ),
        )
        parser.add_argument(
            "--version", action="version", version=f"%(prog)s {version('skillsinc')}"
        )
        common = argparse.ArgumentParser(add_help=False)
        common.add_argument(
            "--log-level",
            default=None,
            choices=LOG_LEVELS,
            help="diagnostic verbosity on stderr (default: WARNING; tray: INFO)",
        )
        configured = argparse.ArgumentParser(add_help=False, parents=[common])
        configured.add_argument(
            "--config",
            metavar="PATH",
            help="config file (default: the nearest"
            f" {PROJECT_CONFIG.as_posix()}/config.json above the working directory,"
            f" else {self._environment.default_config_file})",
        )
        discovered = argparse.ArgumentParser(add_help=False)
        discovered.add_argument(
            "--user",
            action="store_true",
            help="use the user config even inside a project",
        )
        selected = argparse.ArgumentParser(add_help=False)
        selected.add_argument(
            "-p",
            "--profile",
            action="append",
            metavar="NAME",
            help="apply only these sync profiles (repeatable, comma-separated, globs"
            " such as '*'); default: $SKILLSINC_PROFILES, else each profile's"
            " default and when conditions",
        )

        commands = parser.add_subparsers(
            dest="command", required=True, metavar="COMMAND"
        )
        init = commands.add_parser(
            "init", parents=[configured], help="write a starter configuration"
        )
        init.add_argument("--source", metavar="DIR", help="your customization library")
        init.add_argument(
            "--project",
            action="store_true",
            help="write a project config at"
            f" ./{PROJECT_CONFIG.as_posix()}/config.json that syncs into this"
            " directory",
        )
        init.add_argument(
            "--with-guidance",
            action="store_true",
            help="add a SkillSinc skill and instruction to the source library",
        )
        init.add_argument(
            "--force", action="store_true", help="overwrite an existing file"
        )

        for name, summary in (
            ("plan", "show what a sync would change, without writing"),
            ("sync", "apply the plan to every enabled destination"),
        ):
            command = commands.add_parser(
                name, parents=[configured, discovered, selected], help=summary
            )
            command.add_argument(
                "-d",
                "--destination",
                action="append",
                metavar="NAME",
                help="limit to this destination (repeatable)",
            )
            command.add_argument(
                "--adopt",
                action="store_true",
                help="take ownership of existing files listed as unmanaged",
            )
            command.add_argument(
                "--json", action="store_true", help="print a JSON report"
            )
            command.add_argument(
                "-v",
                "--verbose",
                action="store_true",
                help="also list unsupported items",
            )
            command.add_argument(
                "--log-file",
                metavar="PATH",
                help="append the report and diagnostics to PATH instead of"
                " printing them",
            )
            command.add_argument(
                "--echo",
                action="store_true",
                help="with --log-file, also print the report and diagnostics",
            )
            if name == "sync":
                command.add_argument(
                    "--trigger",
                    choices=[trigger.value for trigger in Trigger],
                    default=Trigger.MANUAL.value,
                    help="what started this sync, as `skillsinc history` shows it"
                    " (default: %(default)s; schedulers set it)",
                )

        status = commands.add_parser(
            "status",
            parents=[configured, discovered],
            help="show each source's state, including remote refresh failures",
        )
        status.add_argument("--json", action="store_true", help="print a JSON report")
        history = commands.add_parser(
            "history",
            parents=[configured, discovered],
            help="list recent syncs: when, what started them, and how they went",
        )
        history.add_argument(
            "-n",
            "--limit",
            type=CommandLine._count,
            default=20,
            metavar="N",
            help="show the newest N runs (default: %(default)s)",
        )
        history.add_argument("--json", action="store_true", help="print a JSON report")
        profiles = commands.add_parser(
            "profiles",
            parents=[configured, discovered, selected],
            help="list the configuration's sync profiles and which apply here",
        )
        profiles.add_argument("--json", action="store_true", help="print a JSON report")
        commands.add_parser(
            "harnesses",
            parents=[common],
            help="list harness profiles and what they support",
        )
        self._add_mcp(commands, configured, discovered)
        self._add_schedule(commands, configured, common)
        self._add_tray(commands, common)
        return parser

    @staticmethod
    def _add_mcp(
        commands: argparse._SubParsersAction[argparse.ArgumentParser],
        configured: argparse.ArgumentParser,
        discovered: argparse.ArgumentParser,
    ) -> None:
        """Define ``mcp import``."""
        mcp = commands.add_parser("mcp", help="manage MCP server definitions")
        actions = mcp.add_subparsers(dest="action", required=True, metavar="ACTION")
        imported = actions.add_parser(
            "import",
            parents=[configured, discovered],
            help="copy an MCP server from a harness into a source library",
        )
        imported.add_argument("name", help="the server's name in the harness")
        imported.add_argument(
            "--from",
            dest="origin",
            required=True,
            metavar="DESTINATION",
            help="the configured destination whose harness has the server",
        )
        imported.add_argument(
            "--into",
            metavar="SOURCE",
            help="the local source to write mcp/<name>.json into (default: the"
            " only local source)",
        )
        imported.add_argument(
            "--as",
            dest="rename",
            metavar="NAME",
            help="name the library definition differently",
        )
        imported.add_argument(
            "--secret",
            action="append",
            metavar="FIELD[=NAME]",
            help="move a text field (url, env.API_KEY, headers.Authorization,"
            " args.2) into this machine's secrets file and write ${secret:NAME}"
            " in its place (repeatable)",
        )
        imported.add_argument(
            "--force", action="store_true", help="replace an existing definition"
        )
        imported.add_argument(
            "--dry-run",
            action="store_true",
            help="print the definition without writing anything",
        )

    @staticmethod
    def _add_tray(
        commands: argparse._SubParsersAction[argparse.ArgumentParser],
        common: argparse.ArgumentParser,
    ) -> None:
        """Define ``tray``."""
        tray = commands.add_parser(
            "tray",
            parents=[common],
            help="run SkillSinc as its own scheduler in the system tray"
            " (needs the tray extra)",
        )
        actions = tray.add_mutually_exclusive_group()
        actions.add_argument(
            "--sync",
            nargs="*",
            metavar="PROFILE",
            help="sync now in the running tray (or start it and sync): the"
            " scheduled profiles, or these",
        )
        actions.add_argument(
            "--show",
            choices=["popup", "history", "settings", "about"],
            help="open a tray window",
        )
        actions.add_argument(
            "--quit", action="store_true", help="exit the running tray"
        )

    @staticmethod
    def _tray_request(args: argparse.Namespace) -> tuple[str, ...]:
        """Return the request ``skillsinc tray`` passes to the tray."""
        if args.sync is not None:
            return ("sync", *(str(name) for name in args.sync))
        if args.show is not None:
            return ("show", str(args.show))
        if args.quit:
            return ("quit",)
        return ()

    @staticmethod
    def _add_schedule(
        commands: argparse._SubParsersAction[argparse.ArgumentParser],
        configured: argparse.ArgumentParser,
        common: argparse.ArgumentParser,
    ) -> None:
        """Define ``schedule install|remove|status``."""
        schedule = commands.add_parser(
            "schedule",
            help="run sync on a schedule with the operating system's scheduler",
        )
        which = argparse.ArgumentParser(add_help=False)
        which.add_argument(
            "--scheduler",
            choices=[scheduler.value for scheduler in Scheduler],
            help="scheduler to use (default: Task Scheduler on Windows, launchd on"
            " macOS, a systemd user timer on Linux, else cron; hotkit adds a"
            " schedule to Hotkit's config.json)",
        )
        actions = schedule.add_subparsers(
            dest="action", required=True, metavar="ACTION"
        )
        install = actions.add_parser(
            "install",
            parents=[configured, which],
            help="register sync, or replace an earlier registration",
        )
        install.add_argument(
            "--interval",
            type=CommandLine._interval,
            default=DEFAULT_INTERVAL,
            metavar="DURATION",
            help="time between runs, such as 5m, 1h, or 00:05:00 (default:"
            f" {format_interval(DEFAULT_INTERVAL)})",
        )
        install.add_argument(
            "--dry-run",
            action="store_true",
            help="print the definition without registering it",
        )
        actions.add_parser(
            "remove", parents=[common, which], help="unregister the scheduled sync"
        )
        actions.add_parser(
            "status",
            parents=[common, which],
            help="show the scheduled sync and its last result",
        )

    @staticmethod
    def _count(text: str) -> int:
        """Parse a positive whole number for argparse."""
        try:
            count = int(text)
        except ValueError:
            count = 0
        if count < 1:
            msg = f"expected a positive whole number, got {text!r}"
            raise argparse.ArgumentTypeError(msg)
        return count

    @staticmethod
    def _interval(text: str) -> timedelta:
        """Parse ``--interval`` for argparse."""
        try:
            return parse_interval(text)
        except ValueError as err:
            raise argparse.ArgumentTypeError(str(err)) from err
