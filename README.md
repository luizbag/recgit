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
```

`recgit --help` and `recgit <command> --help` list every option.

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

`status` doesn't contact any remote, so its Pull column only knows about
commits from your last fetch. `fetch` updates every repo first: in parallel,
and only once per repo when several worktrees share it.

### `pull`

`pull` fetches origin and fast-forwards a repo only when all of these hold.
Otherwise it skips the repo and says why.

- It is on `main` or `develop` (change this with `-b`). A detached HEAD is
  skipped.
- No merge, rebase, cherry-pick, revert or bisect is in progress.
- There is nothing to commit, untracked files included.
- It has an `origin` remote, and the branch tracks `origin/<branch>` or
  tracks nothing.
- There is nothing to push. This is checked after fetching, so a branch that
  has diverged from origin is skipped too.

The update is `git merge --ff-only`: it never creates a merge commit or
rebases, whatever your `pull.rebase` setting says. It doesn't update
submodules or reinstall dependencies.

### What gets scanned

Any folder with a `.git` entry is a repo, including worktrees and repos
nested inside other repos. These folders are never searched:

- `node_modules`
- `scratch`
- `.claude/worktrees`

## Development

```bash
uv sync               # create .venv with the dev dependencies
uv run pytest         # run the tests
```

The tests build throwaway repos in a temporary folder and keep your own git
config out of them.

The code is in `src/recgit`: `git.py` finds repos, reads their status and
does the safe pull, and `cli.py` defines the commands and tables.

This project uses [git flow](https://github.com/petervanderdoes/gitflow-avh):
work happens on `feature/*` branches started from `develop`.
