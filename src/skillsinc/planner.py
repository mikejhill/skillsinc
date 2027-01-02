"""Build a plan: read sources, render through profiles, compare with destinations."""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Final

from skillsinc.config import NESTABLE, Config, DestinationConfig, RouteConfig
from skillsinc.diff import ALL_PATHS, DestinationDiff
from skillsinc.exceptions import ConfigurationError, SourceError
from skillsinc.manifest import Manifest, ManifestStore
from skillsinc.models import (
    Customization,
    Digest,
    EntryOutput,
    FileOutput,
    Kind,
    Rendering,
)
from skillsinc.paths import Environment, absolute, destination_file
from skillsinc.plan import Change, DestinationPlan, ItemWithheld, Plan, Skip
from skillsinc.profiles.registry import ProfileRegistry
from skillsinc.sources import UNREADABLE, SourceReader

logger = logging.getLogger(__name__)


def _selects_everything(pattern: str) -> bool:
    """Return True if ``pattern`` holds only ``*`` and ``/``, so it matches any item."""
    return set(pattern) <= {"*", "/"}


WARNING_SAMPLE: Final = 5


@dataclass(frozen=True, slots=True)
class Covers:
    """Plans of destinations that may cover items, and which run applies."""

    plans: Mapping[str, DestinationPlan]
    applied: frozenset[str]


@dataclass(frozen=True, slots=True)
class Neighbour:
    """A configured destination or source a retired destination must not disturb."""

    label: str
    root: Path
    owned: frozenset[Path] = frozenset()
    """Absolute paths a destination's manifest owns; empty for a source."""
    nestable: bool = False
    """True for a ``files`` destination, which may sit inside another."""
    source: bool = False

    def clashes(self, root: Path, owned: frozenset[Path]) -> bool:
        """Return True if retiring ``root``, which owns ``owned``, would touch this.

        Equal roots always clash (usually a rename). A retired root inside a
        configured destination is safe while that destination owns nothing
        under it; a configured files destination inside the retired root is
        safe while the retired one owns nothing under it.
        """
        if root == self.root:
            return True
        if root.is_relative_to(self.root):
            return self.source or any(path.is_relative_to(root) for path in self.owned)
        if self.root.is_relative_to(root):
            return not self.nestable or any(
                path.is_relative_to(self.root) for path in owned
            )
        return False


@dataclass(frozen=True, slots=True)
class CopiedFolder:
    """A plugin folder an earlier sync copied, by the destination that owns it."""

    destination: str
    path: Path


@dataclass(slots=True)
class DesiredState:
    """Everything one destination should contain (accumulated while rendering)."""

    files: dict[str, FileOutput] = field(default_factory=dict)
    blocks: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    entries: dict[str, dict[str, EntryOutput]] = field(default_factory=dict)
    origins: dict[str, str] = field(default_factory=dict)
    contributors: dict[str, set[str]] = field(default_factory=dict)
    skipped: list[Skip] = field(default_factory=list)
    withheld: list[ItemWithheld] = field(default_factory=list)
    delivered: list[str] = field(default_factory=list)
    depends_on: set[str] = field(default_factory=set)
    requires: list[tuple[Path, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    identities: dict[str, str] = field(default_factory=dict)
    folders: dict[str, str] = field(default_factory=dict)
    """Each folder one item owns alone, by the item's label."""

    def deliver(self, label: str, item: Customization) -> None:
        """Record that ``item`` arrives, and what its folder holds that does not."""
        self.delivered.append(label)
        if item.withheld:
            self.withheld.append(ItemWithheld(label, item.withheld))


class Planner:
    """Turn configuration plus current disk state into a ``Plan``."""

    def __init__(
        self,
        profiles: ProfileRegistry,
        reader: SourceReader,
        store: ManifestStore,
        environment: Environment,
    ) -> None:
        self._profiles = profiles
        self._reader = reader
        self._store = store
        self._environment = environment

    def plan(
        self, config: Config, *, only: Sequence[str] = (), adopt: bool = False
    ) -> Plan:
        """Return the plan for every enabled destination (or just ``only``).

        Raises:
            ConfigurationError: If ``only`` names an unknown destination.
        """
        targets = self._targets(config, only)
        order = self._covering_order(config, targets)
        routes = [
            route
            for route in config.routes
            if any(name in route.destinations for name in order)
        ]
        items, failures, unmatched = self._read_sources(config, routes)
        copied = self._copied_folders()
        planned: dict[str, DestinationPlan] = {}
        for name in order:
            covers = Covers(planned, applied=frozenset(targets))
            plan = self._plan_destination(
                config,
                config.destinations[name],
                routes,
                items,
                failures,
                covers=covers,
                copied=copied,
                adopt=adopt,
            )
            planned[name] = self._sparing(config, plan)
        retired, unknown = ((), ()) if only else self._retired(config)
        plans = tuple(planned[name] for name in targets)
        retired = tuple(self._sparing(config, plan) for plan in retired)
        used = {
            source
            for route in config.routes
            if any(name in route.destinations for name in targets)
            for source in route.sources
        }
        return Plan(
            destinations=(*plans, *retired),
            # Sources read only to check coverage do not fail this run
            source_errors={
                name: error for name, error in failures.items() if name in used
            },
            warnings=(
                *(warning for name, warning in unmatched if name in used),
                *(
                    f"source '{name}': {notice}"
                    for name, notices in self._reader.notices.items()
                    if name in used
                    for notice in notices
                ),
                *self._duplicates(plans),
                *unknown,
            ),
            config=self._config_key(config),
            project="" if config.project is None else str(config.project),
            source_warnings={
                name: warning
                for name, warning in self._reader.warnings.items()
                if name in used
            },
        )

    # Steps

    @staticmethod
    def _sparing(config: Config, plan: DestinationPlan) -> DestinationPlan:
        """Block ``plan`` if it would change a configuration file in use.

        An included file may sit in a folder a destination owned earlier, and
        deleting it would leave every later run without its configuration.
        """
        files = (config.path,) if config.layers is None else config.layers.named
        names = {file.name.casefold() for file in (*files, *map(Path.resolve, files))}
        for change in plan.changes:
            target = destination_file(plan.destination.path, change.path)
            if not target.exists():
                # Applying creates missing folders, after which ``..`` leads here
                target = absolute(target)
            # Comparing names first keeps the disk out of every other change
            if (
                change.writes
                and target.name.casefold() in names
                and target.exists()
                and any(target.samefile(file) for file in files if file.exists())
            ):
                reason = (
                    f"would {change.action.value} {target}, a configuration file this"
                    " run reads; move that file out of the destination"
                )
                return replace(plan, changes=(), errors=(*plan.errors, reason))
        return plan

    @staticmethod
    def _config_key(config: Config) -> str:
        """Return how manifests name the configuration that owns them."""
        return str(config.path.resolve())

    def _retired(
        self, config: Config
    ) -> tuple[tuple[DestinationPlan, ...], tuple[str, ...]]:
        """Plan removal of everything owned by destinations this config dropped.

        Like a resource deleted from a Terraform configuration, a destination
        removed from this configuration file is destroyed: its manifest is
        compared with an empty desired state, so unedited owned output is
        deleted and edited output is released. Only manifests this
        configuration file recorded qualify; another configuration's are left
        alone, and ones without a live owner are reported instead.
        """
        owner = self._config_key(config)
        configured = [
            Neighbour(
                f"destination '{destination.name}'",
                destination.path.resolve(),
                self._owned(destination),
                nestable=destination.profile == NESTABLE,
            )
            for destination in config.destinations.values()
        ] + [
            Neighbour(f"source '{source.name}'", source.path.resolve(), source=True)
            for source in config.sources.values()
        ]
        plans: list[DestinationPlan] = []
        unknown: list[str] = []
        for name in self._store.names():
            if name in config.destinations:
                continue
            try:
                manifest = self._store.recorded(name)
            except ConfigurationError as err:
                unknown.append(str(err))
                continue
            if manifest.config != owner:
                if not manifest.config or not Path(manifest.config).is_file():
                    unknown.append(
                        f"state for destination '{name}' ({manifest.root}) belongs"
                        " to no known configuration; sync once with the"
                        " configuration that owns it, or delete"
                        f" {self._store.path(name)} to release its files"
                    )
                continue
            plans.append(self._retire(manifest, configured))
        return tuple(plans), tuple(unknown)

    def _owned(self, destination: DestinationConfig) -> frozenset[Path]:
        """Return the absolute paths a configured destination's manifest owns."""
        try:
            manifest = self._store.recorded(destination.name)
        except ConfigurationError:
            return frozenset[Path]()
        return self._paths(destination.path.resolve(), manifest)

    @staticmethod
    def _paths(root: Path, manifest: Manifest) -> frozenset[Path]:
        """Return every path ``manifest`` owns, made absolute against ``root``."""
        return frozenset(
            Path(os.path.normpath(root / path))
            for path in (*manifest.files, *manifest.blocks, *manifest.entries)
        )

    def _retire(
        self, manifest: Manifest, configured: Sequence[Neighbour]
    ) -> DestinationPlan:
        """Plan the destruction of one removed destination's owned output.

        A root that overlaps a configured destination (usually a rename) or
        a configured source (an output directory turned into a library) is
        blocked rather than destroyed. Nesting a ``files`` destination allows
        (decision 0037) is not an overlap while neither destination owns a
        path inside the other's root.
        """
        root = Path(manifest.root)
        destination = DestinationConfig(manifest.destination, "", root)
        resolved = root.resolve()
        mine = self._paths(resolved, manifest)
        for other in configured:
            if other.clashes(resolved, mine):
                manifest_path = self._store.path(manifest.destination)
                reason = (
                    f"removed destination '{manifest.destination}' owns files under"
                    f" {root}, which configured {other.label} also uses. If you renamed"
                    f" the destination, rename {manifest_path} to the new name;"
                    " otherwise delete it to release the files"
                )
                return DestinationPlan(destination, errors=(reason,), retired=True)
        beside = frozenset(
            path
            for path in (*manifest.files, *manifest.blocks, *manifest.entries)
            if len(Path(path).parts) == 2 and Path(path).parts[0] == ".."  # noqa: PLR2004 — ``../name``
        )
        diff = DestinationDiff(root, manifest, adopt=False, outside=beside)
        changes, errors = diff.compare({}, {}, {})
        return DestinationPlan(
            destination,
            changes=() if errors else changes,
            errors=errors,
            retired=True,
        )

    @staticmethod
    def _targets(config: Config, only: Sequence[str]) -> list[str]:
        """Return the destination names to plan, in configuration order."""
        unknown = [name for name in only if name not in config.destinations]
        if unknown:
            msg = f"unknown destination(s): {', '.join(unknown)}"
            raise ConfigurationError(msg)
        return [
            name
            for name, destination in config.destinations.items()
            if destination.enabled and (not only or name in only)
        ]

    def _read_sources(
        self, config: Config, routes: Iterable[RouteConfig]
    ) -> tuple[
        dict[str, tuple[Customization, ...]], dict[str, str], list[tuple[str, str]]
    ]:
        """Read every routed source once, collecting failures instead of raising.

        Each source offers only the items its ``include`` selects, so an item
        left out is planned exactly like one deleted from the library. Returns
        the items, the failures, and a warning per ``include`` selector or
        ``rename`` key that matches nothing, since a typo or an upstream
        rename would otherwise change the result silently. A selector made
        only of ``*`` and ``/`` (the default ``*/*``) cannot be a typo, so an
        empty source, such as a placeholder folder, reads silently.
        """
        names = sorted({name for route in routes for name in route.sources})
        items: dict[str, tuple[Customization, ...]] = {}
        failures: dict[str, str] = {}
        unmatched: list[tuple[str, str]] = []
        for name in names:
            source = config.sources[name]
            # Every active route counts, so ``--destination`` reads plugins alike
            copies = any(
                route.copies and name in route.sources for route in config.routes
            )
            try:
                found = self._reader.read(replace(source, copies=copies))
            except SourceError as err:
                logger.warning("%s", err)
                failures[name] = str(err)
                continue
            # A plugin that cannot be expanded blocks routes whatever they select,
            # because the items it would have given them are unknown
            items[name] = tuple(
                item
                for item in found
                if source.includes(item) or item.unexpanded is not None
            )
            unmatched.extend(
                (
                    name,
                    f"sources.{name}.include: {pattern!r} matches no item"
                    " in the source",
                )
                for pattern in source.include
                if not _selects_everything(pattern)
                and not any(
                    fnmatchcase(selector, pattern)
                    for item in found
                    for selector in item.selectors
                )
            )
            renamed = {item.renamed_by for item in found}
            unmatched.extend(
                (name, f"sources.{name}.rename: {key!r} matches no item in the source")
                for key in source.rename
                if key not in renamed
            )
        return items, failures, unmatched

    def _covering_order(self, config: Config, targets: Sequence[str]) -> list[str]:
        """Return ``targets`` plus the destinations that may cover their items.

        Covering destinations come first, so their plans exist when a
        destination that relies on them is planned.
        """
        order: list[str] = []

        def visit(name: str, path: tuple[str, ...]) -> None:
            if name in order or name in path:
                return
            for other in self._candidates(config, config.destinations[name]):
                visit(other.name, (*path, name))
            order.append(name)

        for name in targets:
            visit(name, ())
        return order

    def _candidates(
        self, config: Config, destination: DestinationConfig
    ) -> list[DestinationConfig]:
        """Return enabled default-path destinations that may cover this one's items."""
        covered_by = self._profiles.get(destination.profile).covering()
        if not covered_by or not self._at_default(destination):
            return []
        return [
            other
            for other in config.destinations.values()
            if other is not destination
            and other.enabled
            and other.profile in covered_by
            and self._searched(other)
        ]

    def _plan_destination(  # noqa: PLR0913 — the planning context for one destination
        self,
        config: Config,
        destination: DestinationConfig,
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
        failures: Mapping[str, str],
        *,
        covers: Covers,
        copied: Sequence[CopiedFolder],
        adopt: bool,
    ) -> DestinationPlan:
        """Plan one destination, refusing to touch it if any of its sources failed."""
        own_routes = [
            route for route in routes if destination.name in route.destinations
        ]
        failed = sorted(
            {name for route in own_routes for name in route.sources if name in failures}
        )
        if failed:
            reason = (
                f"source(s) {', '.join(failed)} could not be read;"
                " destination left unchanged"
            )
            return DestinationPlan(destination, errors=(reason,))

        # Routes inactive profiles left out still guard the libraries they read
        guarded = [
            *own_routes,
            *(
                route
                for route in config.inactive_routes
                if destination.name in route.destinations
            ),
        ]
        overlap = self._source_overlap(config, destination, guarded)
        if overlap is not None:
            return DestinationPlan(destination, errors=(overlap,))

        desired = self._render(config, destination, own_routes, items, covers)
        desired.errors.extend(self._shadowed(desired))
        desired.errors.extend(self._intruders(desired))
        if desired.errors:
            return DestinationPlan(destination, errors=tuple(desired.errors))

        try:
            manifest = self._store.load(destination.name, destination.path)
        except ConfigurationError as err:
            return DestinationPlan(destination, errors=(str(err),))
        nested = (
            *self._nested_writes(config, destination, desired, manifest),
            *self._enclosing_plugins(destination, copied),
        )
        if nested:
            return DestinationPlan(destination, errors=nested)
        outside = self._profiles.get(destination.profile).outside
        diff = DestinationDiff(
            destination.path,
            manifest,
            adopt=adopt,
            outside=outside,
            protect_edits=self._disabled_paths(
                config, destination, own_routes, items, manifest
            ),
        )
        entries = {
            path: tuple(found.values()) for path, found in desired.entries.items()
        }
        changes, errors = diff.compare(desired.files, desired.blocks, entries)
        return DestinationPlan(
            destination,
            changes=() if errors else changes,
            skipped=tuple(desired.skipped),
            withheld=tuple(desired.withheld),
            notes=tuple(desired.notes),
            errors=errors,
            delivered=tuple(desired.delivered),
            pending=self._pending(desired, changes),
            depends_on=tuple(sorted(desired.depends_on)),
            outputs=self._outputs(desired),
            folders=tuple(sorted(set(desired.folders.values()))),
            requires=tuple(desired.requires),
        )

    @staticmethod
    def _shadowed(desired: DesiredState) -> list[str]:
        """Return errors for outputs that collide on disk though their paths differ.

        Two items may write ``acme`` (a file) and ``acme/context.md``: the
        paths differ, but the first leaves no folder for the second. Paths
        are compared ignoring letter case, as Windows and macOS do, so
        ``Acme.md`` and ``acme.md`` collide too.
        """
        paths: dict[str, str] = {}
        errors: list[str] = []
        for path in sorted({*desired.files, *desired.blocks, *desired.entries}):
            other = paths.setdefault(path.casefold(), path)
            if other != path:
                errors.append(
                    f"{path}: {desired.origins.get(other, other)} and"
                    f" {desired.origins.get(path, path)} write paths that differ"
                    " only in letter case"
                )
        for key, path in sorted(paths.items()):
            for parent in PurePosixPath(key).parents:
                folder = paths.get(parent.as_posix())
                if folder is not None:
                    owner = desired.origins.get(folder, folder)
                    other = desired.origins.get(path, path)
                    errors.append(
                        f"{folder}: {owner} writes a file where {other} needs"
                        f" a folder for {path}"
                    )
                    break
        return errors

    @staticmethod
    def _intruders(desired: DesiredState) -> list[str]:
        """Return errors for items that write into a folder another item owns.

        A copied plugin and a skill of the same name would both land in
        ``skills/<name>/`` and merge into something neither author wrote.
        """
        errors: list[str] = []
        for label, folder in sorted(desired.folders.items()):
            prefix = f"{folder}/".casefold()
            # Another source may deliver the same plugin, file for file
            others = {
                other
                for path, labels in desired.contributors.items()
                if path.casefold().startswith(prefix)
                for other in labels
                if other != label
                and (label not in labels or desired.folders.get(other) != folder)
            }
            errors.extend(
                f"{folder}/: {label} and {other} both write into this folder;"
                " rename one of them or exclude it here"
                for other in sorted(others)
            )
        return errors

    def _nested_writes(
        self,
        config: Config,
        destination: DestinationConfig,
        desired: DesiredState,
        manifest: Manifest,
    ) -> tuple[str, ...]:
        """Return errors for paths this destination would touch in a nested one.

        A ``files`` destination may sit inside another destination (decision
        0037), but the outer one must never write, or still own, a path inside
        it: two owners of one file would fight over it on every run.
        """
        root = destination.path.resolve()
        inner = sorted(
            (other.path.resolve(), other.name)
            for other in config.destinations.values()
            if other.name != destination.name
            and other.path.resolve() != root
            and other.path.resolve().is_relative_to(root)
        )
        if not inner:
            return ()
        paths = {
            *desired.files,
            *desired.blocks,
            *desired.entries,
            *desired.folders.values(),
            *manifest.files,
            *manifest.blocks,
            *manifest.entries,
        }
        errors: list[str] = []
        for path in sorted(paths):
            target = Path(os.path.normpath(root / path))
            for folder, name in inner:
                if target.is_relative_to(folder) or folder.is_relative_to(target):
                    errors.append(
                        f"{path}: lies inside or around destination '{name}'"
                        f" ({folder}); move that destination or exclude the item here"
                    )
                    break
        return tuple(errors)

    @staticmethod
    def _enclosing_plugins(
        destination: DestinationConfig, copied: Sequence[CopiedFolder]
    ) -> tuple[str, ...]:
        """Return an error if this destination sits in a plugin another one copied.

        The outer destination's plan is blocked too, but an earlier sync may
        have put the plugin there, and ``--destination`` can plan this one alone.
        """
        root = destination.path.resolve()
        # Letter case is ignored, as Windows and macOS do
        inside = f"{root.as_posix()}/".casefold()
        return tuple(
            f"{root}: lies inside the plugin destination '{folder.destination}'"
            f" copied to {folder.path}; move this destination"
            for folder in copied
            if inside.startswith(f"{folder.path.as_posix()}/".casefold())
        )

    def _copied_folders(self) -> tuple[CopiedFolder, ...]:
        """Return every plugin folder the saved state records.

        Destinations since renamed or removed count, as their files remain.
        """
        found: list[CopiedFolder] = []
        for name in self._store.names():
            try:
                manifest = self._store.recorded(name)
            except ConfigurationError:
                # Reported by that destination's own plan
                continue
            if not manifest.folders:
                continue
            root = Path(manifest.root)
            # A root that is now a looping link holds nothing to protect
            with suppress(OSError, RuntimeError):
                root = root.resolve()
            found.extend(
                CopiedFolder(name, root / folder) for folder in manifest.folders
            )
        return tuple(found)

    def _disabled_paths(
        self,
        config: Config,
        destination: DestinationConfig,
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
        manifest: Manifest,
    ) -> frozenset[str]:
        """Return the paths disabled items would write in this destination.

        Disabling an item that shares a file (a managed block, a config file)
        with enabled items must not overwrite local edits to that file, so
        those paths are protected. Route filters are ignored: an item a route
        now also excludes may still own part of the file from earlier syncs.
        A disabled item that cannot be read has unknown paths, so every path
        is protected (``ALL_PATHS``). A copied plugin's paths come from the
        manifest, since its source may no longer offer the folder.
        """
        profile = self._profiles.get(destination.profile)
        paths: set[str] = set()
        for name in sorted({name for route in routes for name in route.sources}):
            source = config.sources[name]
            for folder in manifest.folders:
                plugin = PurePosixPath(folder).name
                item = Customization(
                    Kind.PLUGIN, plugin, name, UNREADABLE, plugin, plugin=plugin
                )
                if source.disables(item):
                    paths.update(manifest.inside(folder))
            for item in items.get(name, ()):
                if not source.disables(item):
                    continue
                if item.error is not None:
                    return ALL_PATHS
                rendering = profile.render(item)
                paths.update(output.path for output in rendering.files)
                paths.update(block.path for block in rendering.blocks)
                paths.update(
                    profile.locate(entry.path, destination.path, self._environment)
                    for entry in rendering.entries
                )
        return frozenset(paths)

    @staticmethod
    def _source_overlap(
        config: Config, destination: DestinationConfig, routes: Sequence[RouteConfig]
    ) -> str | None:
        """Return an error if the destination resolves into or around a routed source.

        Links are followed, so a destination linked into the library is caught.
        """
        target = destination.path.resolve()
        for name in sorted({name for route in routes for name in route.sources}):
            source = config.sources[name].path.resolve()
            if target.is_relative_to(source) or source.is_relative_to(target):
                return (
                    f"destination {destination.path} overlaps source '{name}'"
                    f" ({source}); a sync would write into the library"
                )
        return None

    def _duplicates(self, plans: Sequence[DestinationPlan]) -> tuple[str, ...]:
        """Warn when one harness would load the same item from two destinations.

        A harness reads its own destination plus the kinds its profile lists in
        ``also_reads``, but only from destinations at that profile's default
        directory, since harnesses search their documented folders only.
        """
        warnings: list[str] = []
        for reader in plans:
            profile = self._profiles.get(reader.destination.profile)
            if not profile.harness:
                continue
            seen = self._loads(reader, plans)
            groups: dict[tuple[str, ...], list[str]] = defaultdict(list)
            for label, names in seen.items():
                if len(names) > 1:
                    groups[tuple(names)].append(label.partition(":")[2])
            warnings.extend(
                f"{profile.harness} loads {len(labels)} item(s) from both"
                f" {' and '.join(names)}: {self._sample(labels)};"
                " exclude them from one route"
                for names, labels in sorted(groups.items())
            )
        return tuple(warnings)

    def _loads(
        self, reader: DestinationPlan, plans: Sequence[DestinationPlan]
    ) -> dict[str, list[str]]:
        """Map each item ``reader``'s harness loads to the destinations it is in."""
        also_reads = self._profiles.get(reader.destination.profile).reads_with(
            self._environment
        )
        seen: dict[str, list[str]] = defaultdict(list)
        if self._at_default(reader.destination):
            for label in reader.delivered:
                seen[label].append(reader.destination.name)
        for other in plans:
            kinds = also_reads.get(other.destination.profile)
            if other is reader or kinds is None:
                continue
            if not self._searched(other.destination):
                continue
            for label in other.delivered:
                if self._kind(label) in kinds:
                    seen[label].append(other.destination.name)
        return seen

    def _covering(
        self,
        config: Config,
        destination: DestinationConfig,
        label: str,
        covers: Covers,
    ) -> str | None:
        """Return the destination that verifiably delivers ``item`` to this harness.

        The covering destination's plan must be unblocked and include the item.
        If it is not applied in this run, the item must already be in place
        there, so a copy is never removed before its replacement exists.
        """
        for other in self._candidates(config, destination):
            kinds = self._profiles.get(destination.profile).covering()[other.profile]
            plan = covers.plans.get(other.name)
            if (
                plan is None
                or plan.blocked
                or self._kind(label) not in kinds
                or label not in plan.delivered
            ):
                continue
            if other.name in covers.applied or label not in plan.pending:
                return other.name
        return None

    @staticmethod
    def _pending(desired: DesiredState, changes: Sequence[Change]) -> frozenset[str]:
        """Return the labels whose rendered files or blocks ``changes`` touch.

        Only file and block items can cover another destination, so entry
        changes are not traced.
        """
        labels: set[str] = set()
        for change in changes:
            if change.block:
                labels.update(label for label, _ in desired.blocks.get(change.path, ()))
            elif not change.entry:
                labels.update(desired.contributors.get(change.path, ()))
        return frozenset(labels)

    @staticmethod
    def _outputs(desired: DesiredState) -> dict[str, tuple[tuple[str, str], ...]]:
        """Return each label's rendered files with their content digests."""
        found: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for path, labels in desired.contributors.items():
            digest = Digest.of(desired.files[path].content)
            for label in labels:
                found[label].append((path, digest))
        return {label: tuple(sorted(files)) for label, files in found.items()}

    def _searched(self, destination: DestinationConfig) -> bool:
        """Return True if other harnesses search this destination's directory.

        Harnesses look in fixed home-relative folders, so a default moved by
        ``COPILOT_HOME`` or similar is the writer's choice, not theirs.
        """
        home = Environment(self._environment.home, {}, self._environment.platform)
        default = self._profiles.get(destination.profile).default_path(home)
        return default is not None and default == destination.path

    def _at_default(self, destination: DestinationConfig) -> bool:
        """Return True if the destination is its profile's default directory."""
        default = self._profiles.get(destination.profile).default_path(
            self._environment
        )
        return default is not None and default == destination.path

    @staticmethod
    def _sample(labels: list[str]) -> str:
        """Return up to five sorted item names, counting the rest."""
        shown = sorted(labels)[:WARNING_SAMPLE]
        rest = len(labels) - len(shown)
        return ", ".join(shown) + (f" and {rest} more" if rest else "")

    @staticmethod
    def _kind(label: str) -> str:
        """Return the kind directory named in a ``source:kind/name`` label."""
        return label.partition(":")[2].partition("/")[0]

    def _render(
        self,
        config: Config,
        destination: DestinationConfig,
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
        covers: Covers,
    ) -> DesiredState:
        """Render every routed item through the destination's profile."""
        profile = self._profiles.get(destination.profile)
        copied = self._copied(config, routes, items)
        selected = self._select(routes, items, copied)
        desired = DesiredState()
        desired.errors.extend(self._unexpanded(routes, items, copied))
        for label, (item, allow_lossy) in sorted(selected.items()):
            if config.sources[item.source].disables(item):
                reason = f"disabled by sources.{item.source}.disabled"
                desired.skipped.append(Skip(label, reason))
                continue
            if item.error is not None:
                desired.errors.append(f"{label}: {item.error}")
                continue
            if item.refusal is not None:
                desired.skipped.append(Skip(label, item.refusal))
                continue
            cover = self._covering(config, destination, label, covers)
            if cover is not None:
                reason = f"{profile.harness} already loads it from destination {cover}"
                desired.skipped.append(Skip(label, reason))
                desired.depends_on.add(cover)
                plan = covers.plans[cover]
                desired.requires.extend(
                    (plan.destination.path / path, digest)
                    for path, digest in plan.outputs.get(label, ())
                )
                continue
            rendering = profile.render(item)
            if rendering.unsupported is not None:
                desired.skipped.append(Skip(label, rendering.unsupported))
                continue
            losses = (*rendering.losses, *item.losses)
            if losses and not allow_lossy:
                desired.skipped.append(Skip(label, "; ".join(losses), lossy=True))
                continue
            if not self._claim(desired, label, rendering.identity):
                continue
            desired.notes.extend(f"{label}: {note}" for note in (*losses, *item.notes))
            desired.deliver(label, item)
            self._add_files(desired, label, rendering)
            for block in rendering.blocks:
                desired.blocks.setdefault(block.path, []).append((label, block.text))
            entries = (
                replace(
                    entry,
                    path=profile.locate(
                        entry.path, destination.path, self._environment
                    ),
                )
                for entry in rendering.entries
            )
            self._add_entries(desired, label, entries)
        return desired

    @staticmethod
    def _claim(desired: DesiredState, label: str, identity: str | None) -> bool:
        """Record ``identity`` for ``label``; report it when another item has it."""
        if identity is None:
            return True
        other = desired.identities.setdefault(identity, label)
        if other == label:
            return True
        desired.errors.append(
            f"{label}: {other} uses the same {identity}; rename one of them"
        )
        return False

    @staticmethod
    def _copied(
        config: Config,
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
    ) -> frozenset[tuple[str, str]]:
        """Return the ``(source, plugin)`` pairs a route copies to this destination."""
        return frozenset(
            (source, item.name)
            for route in routes
            if route.copies
            for source in route.sources
            for item in items.get(source, ())
            if item.kind is Kind.PLUGIN
            and config.sources[source].includes(item)
            and route.selects(item)
        )

    @staticmethod
    def _unexpanded(
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
        copied: frozenset[tuple[str, str]],
    ) -> list[str]:
        """Return an error per plugin these routes would expand but cannot."""
        return sorted(
            {
                f"{source}:{item.selector}: {item.unexpanded}; or copy the plugin"
                f" here, or exclude 'plugins/{item.name}/*' from the route"
                for route in routes
                if not route.copies
                for source in route.sources
                for item in items.get(source, ())
                if item.unexpanded is not None
                and (source, item.name) not in copied
                and not route.drops_plugin(item.name)
            }
        )

    @staticmethod
    def _select(
        routes: Sequence[RouteConfig],
        items: Mapping[str, tuple[Customization, ...]],
        copied: frozenset[tuple[str, str]],
    ) -> dict[str, tuple[Customization, bool]]:
        """Return routed items keyed by ``source:kind/name`` with loss permission.

        A plugin reaches a destination either copied or expanded, never both:
        a route that copies it wins over one that would expand it.
        """
        allow: dict[str, bool] = defaultdict(bool)
        found: dict[str, Customization] = {}
        for route in routes:
            for source in route.sources:
                for item in items.get(source, ()):
                    if item.kind is Kind.PLUGIN:
                        wanted = route.copies and (source, item.name) in copied
                    else:
                        wanted = item.plugin is None or not (
                            route.copies or (source, item.plugin) in copied
                        )
                    if wanted and route.selects(item):
                        key = f"{item.source}:{item.selector}"
                        found[key] = item
                        allow[key] = allow[key] or route.allow_lossy
        return {key: (item, allow[key]) for key, item in found.items()}

    @staticmethod
    def _add_files(desired: DesiredState, label: str, rendering: Rendering) -> None:
        """Add rendered files, deduplicating identical outputs and flagging clashes."""
        if rendering.folder is not None:
            desired.folders[label] = rendering.folder
        for output in rendering.files:
            previous = desired.files.get(output.path)
            if previous is not None and previous != output:
                other = desired.origins[output.path]
                desired.errors.append(
                    f"{output.path}: {other} and {label} produce different content"
                )
                continue
            desired.files[output.path] = output
            desired.origins.setdefault(output.path, label)
            desired.contributors.setdefault(output.path, set()).add(label)

    @staticmethod
    def _add_entries(
        desired: DesiredState, label: str, entries: Iterable[EntryOutput]
    ) -> None:
        """Add rendered config entries, flagging items that set one key differently.

        Mergeable list entries are concatenated, skipping elements already present.
        """
        for output in entries:
            found = desired.entries.setdefault(output.path, {})
            origin = f"{output.path}#{output.entry}"
            previous = found.get(output.entry)
            if (
                previous is not None
                and previous.merge
                and output.merge
                and isinstance(previous.value, list)
                and isinstance(output.value, list)
            ):
                merged = list(previous.value)
                merged.extend(value for value in output.value if value not in merged)
                found[output.entry] = replace(previous, value=merged)
                continue
            if previous is not None and previous != output:
                other = desired.origins[origin]
                desired.errors.append(
                    f"{output.path}: entry {output.entry}: {other} and {label}"
                    " produce different content"
                )
                continue
            found[output.entry] = output
            desired.origins.setdefault(origin, label)
