# Agent instructions

SkillSinc syncs one library of agent customizations (skills, instructions, agents, prompts) into AI harness folders. This repository contains the tool only; it must never contain anyone's personal skills or library content. Test libraries are synthetic and built in `tmp_path`.

## Start here

1. [Philosophy](docs/architecture/philosophy.md): goals and the safety rules every change must keep.
2. [Architecture](docs/architecture/overview.md): module map, ownership table, safety checks.
3. [Development guide](docs/guides/development.md): setup, code standards, tests, recipes.
4. [Roadmap](docs/planning/roadmap.md): what to work on next.

## Rules

- Never write without a plan, never touch files SkillSinc does not own, never delete after a failed source read.
- `uv run poe fix`, then `uv run poe check` must pass. Never weaken ruff, `ty`, or coverage settings.
- Tests never read or write the real home directory; use the `environment` fixture or `Sandbox`.
- Update the matching guide when behavior changes; record scope changes as a new file in `docs/decisions/`.
- After editing `README.md`, run `uv run poe pypi-readme`; PyPI publishes the generated `README.pypi.md`.
- Conventional Commit PR titles; they drive the version and the generated `CHANGELOG.md`, so never edit the changelog by hand ([releasing](docs/guides/releasing.md)).
- Workflows may use only GitHub-owned actions, `astral-sh/setup-uv`, `pypa/gh-action-pypi-publish`, `github/codeql-action`, `googleapis/release-please-action`, and the owner's shared `mikejhill/workflows` reusable workflows; put other CI logic in `scripts/` or run a pinned CLI. Release Please runs through the shared workflow ([decision 0034](docs/decisions/0034-shared-release-please-workflow.md)). The short release checks in `release.yml` stay inline ([decision 0033](docs/decisions/0033-tag-triggered-release.md)).
