# recgit

Check and update every git repo under a folder, however deeply nested.

`recgit` answers "is there anything to commit, push or pull anywhere in
here?" in one table, and can safely fast-forward the repos that are only
behind their remote.

## Install

Requires [uv](https://docs.astral.sh/uv/) and git.

```bash
uv tool install --editable .
```

This puts `recgit` on your PATH. With `--editable`, changes to the code take
effect without reinstalling. To run it without installing, use
`uv run recgit` from this folder.

## Usage

Every command scans the current folder, or the folder you pass as the last
argument.

```bash
recgit status              # what to commit, push or pull, from what git already knows
recgit fetch               # fetch every repo first, then show the same table
recgit fetch --all         # also list repos that are clean and in sync
recgit pull --dry-run      # show what pull would do, change nothing
recgit pull                # fast-forward the repos it is safe to update
recgit pull -b main -b release   # choose which branches may be pulled
recgit init                # write a recgit.yaml to customise the folder
recgit status --json       # one JSON object per repo, for scripts
recgit status --check      # exit 1 if any repo needs attention
recgit status --dirty --behind    # only repos with changes or commits to pull
recgit status -a -b 'feature/*'   # every repo on a feature branch
recgit fetch --group       # repos under their parent folder
recgit status -q           # one line, e.g. "3 dirty · 2 to push", for a prompt
```

`recgit --help` and `recgit <command> --help` list every option, and
`recgit --version` shows the version.

For tab completion of commands and options, run `recgit --install-completion`
once; it supports bash, zsh, fish and PowerShell.

### `status` and `fetch`

```
╭──────────────────────┬──────────────────┬────────────┬──────┬──────┬─────────────╮
│ Repository           │ Branch           │ Changes    │ Push │ Pull │ Notes       │
├──────────────────────┼──────────────────┼────────────┼──────┼──────┼─────────────┤
│ team/api             │ main             │ -          │    - │    3 │             │
│ team/web             │ feature/login    │ 2 modified │    1 │    - │ 1 stashed   │
│ tools/scripts        │ main             │ -          │    - │    - │ no upstream │
╰──────────────────────┴──────────────────┴────────────┴──────┴──────┴─────────────╯
12 repos: 3 need attention, 9 clean and in sync.
```

Only repos that need attention are listed, unless you pass `--all`. A repo
needs attention when it has conflicted, staged, modified or untracked files,
commits to push or pull, stashes, or a branch with no upstream.

Push and Pull are counted against the branch of the same name on `origin`
(or on `pull.remote` from [`recgit.yaml`](#configuration-recgityaml)), and
`fetch` fetches that remote. A repo that doesn't have that remote, or that
branch, is counted against its own upstream. When the two differ, Notes
says which upstream the branch tracks.

`status` doesn't contact any remote, so its Pull column only knows about
commits from your last fetch. `fetch` updates every repo first: in parallel,
and only once per repo when several worktrees share it.

Fetching never stops to ask for anything. A repo whose remote needs a
password or passphrase that git can't get from a credential helper or
ssh-agent, or that doesn't answer within 60 seconds (`--timeout` to
change), gets `fetch failed` and the reason in its Notes, and the other
repos report as usual. `pull` shows the same repo as `failed`.

### `pull`

`pull` fetches origin and fast-forwards a repo only when all of these hold.
Otherwise it skips the repo and says why. The parts in brackets can be
changed in [`recgit.yaml`](#configuration-recgityaml).

- It isn't listed in `pull.exclude`.
- It is on `main` or `develop` (`pull.branches`, or `-b` on the command
  line). A detached HEAD is skipped.
- No merge, rebase, cherry-pick, revert or bisect is in progress.
- There is nothing to commit: no staged, modified or conflicted files, and
  no untracked files (unless `pull.allow_untracked` is on).
- It has an `origin` remote (`pull.remote`), and the branch tracks
  `origin/<branch>` or tracks nothing.
- There is nothing to push. This is checked after fetching, so a branch that
  has diverged from origin is skipped too.

The update is `git merge --ff-only`: it never creates a merge commit or
rebases, whatever your `pull.rebase` setting says. It doesn't update
submodules or reinstall dependencies.

### Filters and grouping

These options narrow the list for `status` and `fetch`:

| Option | Only repos that |
|---|---|
| `--dirty` | have staged, modified, conflicted or untracked files |
| `--ahead` | have commits to push |
| `--behind` | have commits to pull |
| `--branch NAME`, `-b` | are on that branch; patterns like `feature/*` work, and it can be repeated |

`--dirty`, `--ahead` and `--behind` together match repos in any of those
states, and `--branch` narrows that further: `--dirty --behind -b develop`
lists repos on `develop` that have changes or commits to pull. Clean repos
still need `--all` to be listed, and the summary counts only the repos that
match, as does `--check`.

`fetch` fetches every repo and then filters, so `--behind` counts are
current. `pull` takes `--dirty`, `--ahead` and `--behind` too, and leaves
other repos alone. It chooses them before it fetches, so run `recgit fetch`
first for current `--behind` counts. (`pull -b` keeps its own meaning: the
branches that may be pulled.)

`--group` (`-g`) shows repos under a header row for their parent folder,
instead of repeating the folder on every row. It works with `status`,
`fetch` and `pull`, and has no effect on `--json`.

### One-line summary

`recgit status -q` prints a single line counting the repos that need
attention, or nothing when all are clean, for a shell prompt or status bar:

```
3 dirty · 2 to push · 5 to pull · 1 no upstream · 1 stashed
```

Only the parts that apply are shown. It doesn't fetch (add `--fetch` if you
want it to, which adds `fetch failed` counts), prints no `Using recgit.yaml`
message, and works with the filters and `--check`. On 400 repos it takes
about a second.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | done; with `--check`, every repo is clean and in sync |
| 1 | with `--check`, at least one repo needs attention; for `pull`, at least one repo failed |
| 2 | invalid `recgit.yaml` or command-line options |

`status --check` and `fetch --check` still print the table, or JSON with
`--json`:

```bash
recgit status --check > /dev/null && echo "all clean"
```

### JSON output

`status`, `fetch` and `pull` take `--json` to print one JSON object per
line ([JSON Lines](https://jsonlines.org)) instead of a table. They list
the same repos as the table, so add `--all` to `status` or `fetch` to get
every repo. Messages such as `Using recgit.yaml` go to stderr, so stdout
holds only JSON.

```bash
recgit fetch --json | jq -r 'select(.behind > 0) | .path'
recgit pull --dry-run --json | jq -r 'select(.outcome == "skipped") | "\(.repo): \(.detail)"'
```

`status` and `fetch` objects:

| Field | Value |
|---|---|
| `repo` | path relative to the scanned folder |
| `path` | absolute path |
| `branch` | current branch, or `null` for a detached HEAD |
| `head` | short commit id |
| `upstream` | the branch's upstream, e.g. `origin/main`, or `null` |
| `compared_with` | what `ahead` and `behind` count against, or `null` |
| `ahead`, `behind` | commits to push and to pull |
| `staged`, `modified`, `untracked`, `conflicted` | file counts |
| `stashes` | number of stashes |
| `fetch_error` | why the fetch failed, or `null` |
| `needs_attention` | whether the table would list it without `--all` |

`pull` objects have `repo`, `path` and `branch` as above, plus `outcome`
(`pulled`, `would_pull`, `up_to_date`, `skipped` or `failed`), `commits`
(the number pulled, or that would be) and `detail` (why it was skipped or
failed, or `null`). `pull` still exits 1 when any repo failed.

### What gets scanned

Any folder with a `.git` entry is a repo, including worktrees and repos
nested inside other repos, at any depth. By default these folders are never
searched: `node_modules`, `scratch`, and `.claude/worktrees` anywhere.

## Configuration: `recgit.yaml`

recgit looks for a `recgit.yaml` in the folder it scans. Without one it uses
the defaults. `recgit init` writes the file with every setting, its default
and a comment explaining it:

```yaml
scan:
  max_depth: null        # how deep to look; a repo directly inside is depth 1
  ignore:                # folders never searched
    - node_modules
    - scratch
    - "**/.claude/worktrees"
  include: []            # folders to search; empty means everything not ignored

pull:
  branches: [main, develop]   # branches pull may update (-b overrides)
  remote: origin              # remote to pull from and compare with
  allow_untracked: false      # pull repos that have untracked files
  exclude: []                 # repos pull never updates
  hooks: []                   # post-pull commands, run when matching files changed
  submodules: false           # run `git submodule update --init --recursive` after a pull

repos: []  # per-repo pull overrides, matched like pull.exclude:
#  - match: team/legacy
#    pull:
#      branches: [master]
#      allow_untracked: true
```

Every setting is optional; leave out what you don't want to change.

Defaults can also come from a global file at `~/.config/recgit/config.yaml`,
which the folder's `recgit.yaml` overrides setting by setting. Run
`recgit config` to see the effective settings and where each came from.

Patterns in `scan.ignore` and `pull.exclude` work the same way:

- A plain name, like `node_modules` or `legacy-*`, matches a folder of that
  name at any depth.
- A path, like `clients/archive`, is relative to the folder holding
  `recgit.yaml`.
- `**/` in front, like `**/.claude/worktrees`, matches that path at any
  depth.

Setting `scan.ignore` replaces the defaults, so keep the ones you still
want.

Post-pull hooks: entries in `pull.hooks` (or top-level `hooks`) run a
command after a successful pull when any of its `files` patterns match a
file changed in the pulled commits. A failing hook is reported but doesn't
undo the pull, and hooks never run on a dry run.

Some checks can't be turned off: recgit never pulls a repo with staged,
modified or conflicted files, an operation in progress, or commits to push,
and never does anything but fast-forward.

A typo or a wrong type, such as `max_depth: two`, stops recgit with a message
naming the setting, rather than being silently ignored.

## Development

```bash
uv sync               # create .venv with the dev dependencies
uv run pytest         # run the tests
```

The tests build throwaway repos in a temporary folder and keep your own git
config out of them.

The code is in `src/recgit`: `config.py` reads and checks `recgit.yaml`,
`git.py` finds repos, reads their status and does the safe pull, and
`cli.py` defines the commands and tables.

Planned work is in [ROADMAP.md](ROADMAP.md).

This project uses [git flow](https://github.com/petervanderdoes/gitflow-avh):
work happens on `feature/*` branches started from `develop`.

### Commits and the changelog

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org):

```
<type>(<optional scope>)!: <summary>

feat: add recgit prune
fix(pull): skip repos with a rebase in progress
feat!: rename pull.remote to pull.from      # ! marks a breaking change
```

| Type | Use for | In the changelog |
|---|---|---|
| `feat` | new behaviour | Features |
| `fix` | bug fixes | Bug fixes |
| `perf` | speed-ups | Performance |
| `docs` | README, roadmap, help text | Documentation |
| `refactor` | code changes that keep behaviour | Refactoring |
| `revert` | undoing an earlier commit | Reverts |
| `test`, `build`, `ci`, `chore`, `style` | everything else | left out, unless breaking |

A hook rejects messages in any other format. Turn it on once per clone:

```bash
git config core.hooksPath .githooks
```

Merge commits from git flow are always accepted.

[CHANGELOG.md](CHANGELOG.md) is generated from these commits by
[git-cliff](https://git-cliff.org), configured in `pyproject.toml`. Don't
edit it by hand: the release script updates it, and
`uv run git-cliff -o CHANGELOG.md` refreshes the Unreleased section at any
time. Commits from before this convention are placed by their commit ids in
the git-cliff config.

### Versions and releases

recgit follows [semantic versioning](https://semver.org): releases are
tagged `vMAJOR.MINOR.PATCH`, and the commits since the last release decide
the next number:

| Commits since the last release | Next version |
|---|---|
| any breaking change (`!`) | major: 1.4.2 → 2.0.0 |
| at least one `feat` | minor: 1.4.2 → 1.5.0 |
| anything else | patch: 1.4.2 → 1.4.3 |

`uv run git-cliff --bumped-version` shows the next version. Between
releases, `recgit --version` shows a development version such as
`1.4.3.dev5+g1234abc`: 5 commits after 1.4.2. Only `vX.Y.Z` tags count, so
the original `v1` tag is ignored; `v1.0.0` marks the same commit.

To release, from a clean `develop` that is up to date with origin:

```bash
scripts/release           # suggests the version and asks before releasing
scripts/release 1.5.0     # or choose the version yourself
```

It runs a git flow release: starts `release/X.Y.Z`, regenerates
`CHANGELOG.md` and commits it, then finishes the release, which merges into
`main`, tags `vX.Y.Z` and merges back into `develop`. It pushes nothing and
prints the push command at the end.

Each clone needs git flow set up with the `v` tag prefix once:

```bash
git flow init -d
git config gitflow.prefix.versiontag v
```

The features released in 1.1.0 were committed before Conventional Commits,
so git-cliff counts them as patches: release that one as
`scripts/release 1.1.0`.
