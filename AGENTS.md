# recgit

Python CLI (Typer + Rich) that scans a folder tree for git repos and reports
commit/push/pull state; can safely fast-forward repos that are only behind.
Source is `src/recgit` (`config.py`, `git.py`, `cli.py`); entry point
`recgit = recgit:main` (hatchling, src layout).

## Setup

```bash
uv sync                          # create .venv with dev deps
uv tool install --editable .     # put `recgit` on PATH (or use `uv run recgit`)
```

Requires Python >=3.12, uv, git. No env vars or services needed.

## Commands

```bash
uv run pytest                    # all tests
uv run recgit --help             # CLI help
uv run git-cliff -o CHANGELOG.md # refresh Unreleased section
uv run git-cliff --bumped-version # next version from commits
```

Single test: `uv run pytest tests/test_config.py::test_no_file_means_defaults`
or `uv run pytest -k "name"`. Tests build throwaway repos in a temp folder and
isolate git config; no external services.

Lint/typecheck: none configured yet (roadmap plans ruff + a type checker). Do
not invent commands.

## Architecture notes

- Version is derived from git tags (`vX.Y.Z`) via hatch-vcs; there is no
  version string to edit. Commits after a tag get a dev version
  (`1.2.1.dev3+g...`). Only `vMAJOR.MINOR.PATCH` tags count (`v1` ignored).
- `recgit.yaml` loading: a missing file = defaults; an invalid file exits 2.
  `scan.ignore` *replaces* the defaults (keep the ones you still want).
- stdout holds tables/JSON; messages, warnings and spinners go to stderr, so
  `--json` output stays parseable. Messages such as "Using recgit.yaml" go to
  stderr.
- `TEMPLATE` in `config.py` must produce exactly the defaults; a test checks it.

## Git workflow (git flow)

- Branches: `master` = `main`, `develop` = `develop`, prefixes `feature/`,
  `bugfix/`, `release/`, `hotfix/`, `support/`, version tag prefix `v`.
- Work happens on `feature/*` (or `bugfix/*`) branches started from `develop`.
- One-time per clone:
  ```bash
  git config core.hooksPath .githooks
  git flow init -d
  git config gitflow.prefix.versiontag v
  ```
- Release (from a clean `develop` up to date with origin):
  ```bash
  scripts/release           # suggests version, asks before releasing
  scripts/release 1.5.0     # or choose the version
  ```
  Starts `release/X.Y.Z`, regenerates `CHANGELOG.md`, finishes into `main`
  (tagged `vX.Y.Z`) and merges back into `develop`. Pushes nothing; prints the
  push command at the end.

## Commits

Conventional Commits enforced by `.githooks/commit-msg` (types:
`feat|fix|perf|refactor|docs|test|build|ci|chore|style|revert`). Merge commits
from git flow and fixup/autosquash commits are accepted. Format:
`<type>(<optional scope>)!: <summary>` (`!` = breaking change).

- Keep commits small and focused: one logical change per commit ("baby steps").
  Prefer several small commits over one large one.
- Do not edit `CHANGELOG.md` by hand; the release script / `git-cliff` owns it.
- Commit types map to changelog sections; `test/build/ci/chore/style` are left
  out unless breaking.

Semantic versioning: breaking change -> major, at least one `feat` -> minor,
otherwise patch. `uv run git-cliff --bumped-version` shows the next number.

## Conventions / gotchas

- `--quiet` and `--json` cannot be used together.
- `pull` chooses repos before fetching; run `recgit fetch` first for current
  `--behind` counts.
- `pull` never merges or rebases: `git merge --ff-only`; never updates
  submodules or deps.
- Default ignored folders: `node_modules`, `scratch`, `**/.claude/worktrees`.
  Default pull branches: `main`, `develop`. Default remote: `origin`.
- A folder with a `.git` entry that isn't a usable repo (e.g. an empty
  `.git` file left by a tool cache) is skipped rather than crashing the scan.
- ROADMAP.md tracks planned work; tick boxes when a feature lands in develop.
