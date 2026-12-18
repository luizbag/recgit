# Roadmap

Planned work for recgit, as milestones in the order we expect to do them.
Each feature lists what it does and when it counts as done. Tick the box
when its feature branch is finished into `develop`.

Sizes are rough: **S** is an afternoon, **M** a day or two, **L** more.

Released in v1: `status`, `fetch` and `pull`, with table output. On
`develop`, waiting for the next release: `recgit.yaml` with scan and pull
settings, and `recgit init`.

---

## Milestone 1: Reliability

Make what exists dependable before adding more.

- [x] **Fetches never hang** (S)
  A repo that needs a password or SSH passphrase currently makes `git fetch`
  wait forever behind the spinner. Run git with `GIT_TERMINAL_PROMPT=0` and
  SSH in batch mode, and give each fetch a timeout.
  *Done when:* a repo whose remote needs credentials, or doesn't answer,
  shows up as a `fetch failed` row with the reason, and the other repos
  still report.

- [x] **Parallel status reads** (S)
  Reading each repo's status runs one repo at a time; fetch is already
  parallel. Read statuses in parallel too, keeping the output order sorted.
  *Done when:* `recgit status` on 100 repos is several times faster, and the
  output is unchanged.

- [x] **`--version` and shell completion** (S)
  `recgit --version` prints the version, taken from the git tag. Turn on
  Typer's completion so `recgit --install-completion` works for bash and
  zsh.
  *Done when:* both work from an installed `recgit`.

- [x] **`status` uses `pull.remote`** (S)
  Only `pull` reads the configured remote today. `fetch` should fetch it and
  `status` should compare against it, so a repo using `upstream` reports
  correctly.
  *Done when:* with `pull.remote: upstream`, the Push and Pull columns are
  counted against `upstream/<branch>`.

## Milestone 2: Output for scripts and quick checks

- [x] **`--json` output** (S)
  `status`, `fetch` and `pull` can print one JSON object per repo instead of
  a table, with every field the table shows plus the full path.
  *Done when:* the output parses with `jq`, and its shape is covered by
  tests and documented in the README.

- [x] **Meaningful exit codes** (S)
  `recgit status --check` exits 1 when any repo needs attention, and 0 when
  everything is clean and in sync. `pull` already exits 1 on failures.
  *Done when:* `recgit status --check && echo all clean` works in a script,
  and the exit codes are documented.

- [x] **Filters and grouping** (M)
  `--dirty`, `--ahead`, `--behind` and `--branch NAME` narrow the list.
  `--group` shows repos under their parent folder, instead of repeating it
  on every row.
  *Done when:* the filters combine (`--dirty --behind` means either), work
  for `status`, `fetch` and `pull`, and grouping fits in 80 columns.

- [x] **One-line summary** (S)
  `recgit status -q` prints a single line, e.g. `3 dirty · 2 to push · 5 to
  pull`, or nothing when all is clean, for a shell prompt or status bar.
  *Done when:* it runs without fetching and stays quick on large folders.

## Milestone 3: Config growth

- [x] **Per-repo overrides** (M)
  A `repos:` section in `recgit.yaml` overrides pull settings for matching
  repos, e.g. a repo that pulls `master`, or one that allows untracked
  files.
  *Done when:* overrides use the same patterns as `exclude`, the most
  specific match wins, and `pull` reports which settings it applied.

- [x] **Post-pull hooks** (M)
  Run a command after a pull, only when certain files changed in the pulled
  commits, e.g. `npm install` when `package-lock.json` changed, or `uv sync`
  when `uv.lock` changed.
  *Done when:* hooks are set in `recgit.yaml`, run only after a real pull
  (not a dry run), and a failing hook is reported without undoing the pull.

- [x] **Global config** (S)
  Defaults from `~/.config/recgit/config.yaml`, which the folder's
  `recgit.yaml` overrides setting by setting.
  *Done when:* the precedence is documented and tested, and
  `recgit config` shows the settings in effect and where each came from.

- [x] **Submodule updates** (S)
  An opt-in `pull.submodules: true` runs `git submodule update --init
  --recursive` after a successful fast-forward.
  *Done when:* a repo with submodules has them at the right commits after
  `recgit pull`.

- [ ] **`scan.include` and hidden folders** (M)
  An `include:` list in `recgit.yaml` limits scanning to matching folders
  (the inverse of `ignore`), so recgit only looks where you want it.
  By default, folders whose name starts with `.` (other than `.git`) are
  not descended into, keeping caches and tool directories out of the way.
  *Done when:* `scan.include` narrows discovery like `scan.ignore` widens
  it, hidden folders are skipped unless explicitly included, and both are
  documented and tested.

- [ ] **Wildcard patterns in `scan.ignore` and `scan.include`** (S)
  Allow glob wildcards (`*`, `?`, `**`) in ignore/include entries, not just
  plain names and paths, e.g. `**/tmp-*` or `projects/*/legacy`.
  *Done when:* patterns are matched with the same rules as `pull.exclude`,
  and the README and `recgit init` template show examples.

## Milestone 4: New commands

- [ ] **`recgit prune`** (M)
  List local branches that are fully merged into `develop` or `main`, or
  whose remote branch is gone, in every repo. It's a dry run unless given
  `--delete`, and it only ever deletes fully merged branches (`git branch
  -d`, never `-D`). It never touches the current branch, `main` or
  `develop`.
  *Done when:* finished git flow feature branches across all repos can be
  cleaned up in one command, and an unmerged branch is never deleted.

- [ ] **`recgit run -- <command>`** (M)
  Run any command in every repo, or in the ones matching milestone 2's
  filters, and show each repo's output under its name, plus a summary of
  which commands failed.
  *Done when:* `recgit run --behind -- git log --oneline -3` works, and a
  failing command in one repo doesn't stop the others.

- [ ] **`recgit switch <branch>`** (M)
  Check out the same branch in every repo, with the same safety rules as
  `pull`: skip repos with changes or an operation in progress, or where the
  branch doesn't exist.
  *Done when:* `recgit switch develop` moves every clean repo to `develop`
  and says why it skipped the rest.

- [ ] **`recgit push`** (M)
  The mirror of the safe pull: push a branch only when it is ahead of its
  remote and not behind, never force, and only on branches allowed by a new
  `push.branches` setting. A dry run is the default; pushing needs
  `--yes`.
  *Done when:* a diverged branch or a branch outside `push.branches` is
  never pushed, and the dry run lists exactly what `--yes` would push.

- [ ] **`recgit clone` from a manifest** (L)
  A `repos:` list in `recgit.yaml` gives each repo's path and URL. `recgit
  clone` clones the ones that are missing, in parallel, and `status`
  flags repos that exist on disk but aren't in the list.
  *Done when:* a fresh machine gets the whole folder set up with `recgit
  clone`, and a second run does nothing.

## Milestone 5: Git flow awareness

- [ ] **Release and hotfix drift** (M)
  For repos that use git flow, show whether `develop` has commits not yet
  released to `main`, and whether `main` has hotfixes not yet merged back
  into `develop`.
  *Done when:* a `recgit flow` view, or a column in `status --flow`, shows
  both counts, using the git flow branch names from each repo's own config.

- [ ] **Feature branch overview** (S)
  Count each repo's open `feature/*`, `release/*` and `hotfix/*` branches,
  and flag ones whose remote branch is gone.
  *Done when:* stale feature branches are visible at a glance, and link
  naturally to `recgit prune`.

## Milestone 6: Integrations

- [ ] **PR and CI status via `gh`** (L)
  An opt-in `--prs` flag shows the open pull request for each repo's
  current branch and whether its checks pass, using the GitHub CLI.
  *Done when:* it works for GitHub repos, is skipped cleanly for others or
  when `gh` isn't signed in, and runs in parallel so it stays usable.

- [ ] **Watch mode or terminal UI** (L)
  `recgit watch` refreshes the status table every few minutes, or an
  interactive UI (e.g. Textual) lets you fetch, pull or open a repo from
  the list.
  *Done when:* it runs for hours without leaking or hammering the remotes,
  and every action uses the same safety rules as the commands.

## Milestone 7: Project hygiene

- [ ] **CI for recgit** (S)
  A GitHub Actions workflow runs the tests, `ruff` and a type checker on
  every push and pull request. Needs the repo pushed to a remote first.
  *Done when:* `develop` and `main` are protected by passing CI.

- [ ] **Publish to PyPI** (M)
  Release builds go to PyPI, so `uv tool install recgit` works anywhere.
  Version numbers come from git flow release tags. Depends on CI.
  *Done when:* finishing a git flow release publishes it, and the README's
  install section uses PyPI.
