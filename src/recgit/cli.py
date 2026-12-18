from __future__ import annotations

import json
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.table import Table

from recgit.config import CONFIG_FILE, TEMPLATE, Config, ConfigError, load_config
from recgit.git import (
    DEFAULT_FETCH_TIMEOUT,
    PullOutcome,
    PullResult,
    RepoFilter,
    RepoStatus,
    fetch_all,
    find_repos,
    pull_all,
    repo_statuses,
)

app = typer.Typer(
    help="Check and update every git repo under a folder, recursively.",
    no_args_is_help=True,
)
# Tables and summaries go to stdout; messages, warnings and spinners go to
# stderr, so --json output on stdout stays machine-readable.
console = Console(highlight=False)
err_console = Console(stderr=True, highlight=False)


def _version() -> str:
    try:
        return version("recgit")
    except PackageNotFoundError:
        return "unknown"


def _print_version(value: bool) -> None:
    if value:
        console.print(f"recgit {_version()}")
        raise typer.Exit()


@app.callback()
def _main(
    show_version: Annotated[
        bool,
        typer.Option("--version", "-V", callback=_print_version, is_eager=True, help="Show the version and exit."),
    ] = False,
) -> None:
    pass

TimeoutOpt = Annotated[
    float,
    typer.Option(
        "--timeout",
        "-t",
        min=1,
        help="Seconds to wait for each repo's fetch before giving up on it.",
    ),
]

JsonOpt = Annotated[
    bool,
    typer.Option("--json", help="Print one JSON object per repo (JSON Lines) instead of a table."),
]

CheckOpt = Annotated[
    bool,
    typer.Option("--check", help="Exit with status 1 if any repo needs attention, 0 if all are clean."),
]

DirtyOpt = Annotated[
    bool, typer.Option("--dirty", help="Only repos with staged, modified, conflicted or untracked files.")
]
AheadOpt = Annotated[bool, typer.Option("--ahead", help="Only repos with commits to push.")]
BehindOpt = Annotated[bool, typer.Option("--behind", help="Only repos with commits to pull.")]
BranchFilterOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--branch",
        "-b",
        help="Only repos on this branch; patterns like 'feature/*' work; repeat for several.",
    ),
]
GroupOpt = Annotated[
    bool, typer.Option("--group", "-g", help="Show repos under their parent folder instead of repeating it.")
]

QuietOpt = Annotated[
    bool,
    typer.Option(
        "--quiet",
        "-q",
        help="Print one summary line, e.g. '3 dirty · 2 to push', or nothing when all is clean.",
    ),
]

RootArg = Annotated[
    Path,
    typer.Argument(
        help="Folder to scan. Defaults to the current folder.",
        exists=True,
        file_okay=False,
        resolve_path=True,
    ),
]


def _config_or_exit(root: Path, quiet: bool = False) -> Config:
    try:
        config = load_config(root)
    except ConfigError as e:
        err_console.print(f"[red]Invalid config:[/] {e}")
        raise typer.Exit(2) from e
    if config.path and not quiet:
        err_console.print(f"[dim]Using {config.path}[/]")
    return config


def _repos_or_exit(root: Path, config: Config) -> list[Path]:
    repos = find_repos(root, config.scan)
    if not repos:
        err_console.print(f"No git repos found under {root}")
        raise typer.Exit()
    return repos


def _name(repo: Path, root: Path) -> str:
    return str(repo.relative_to(root)) if repo != root else "."


DASH = "[dim]-[/]"


# Column name -> layout. Numbers align right and never wrap; long names fold
# onto a second line rather than being cut off; free text wraps.
COLUMNS = {
    "Repository": dict(overflow="fold"),
    "Branch": dict(overflow="fold"),
    "Changes": dict(),
    "Push": dict(justify="right", no_wrap=True),
    "Pull": dict(justify="right", no_wrap=True),
    "Notes": dict(),
    "Result": dict(no_wrap=True),
    "Details": dict(),
}


def _table(*columns: str) -> Table:
    table = Table(box=box.ROUNDED, header_style="bold")
    for col in columns:
        table.add_column(col, **COLUMNS[col])
    return table


def _add_rows(table: Table, rows: list[tuple[Path, bool, list[str]]], root: Path, group: bool) -> None:
    """Add (repo, bold, other cells) rows. With group, repos sit under a
    header row for their parent folder, and only their own folder name is
    shown; top-level repos come first, with no header."""
    if not group:
        for repo, bold, cells in rows:
            name = _name(repo, root)
            table.add_row(f"[bold]{name}[/]" if bold else name, *cells)
        return

    def split(repo: Path) -> tuple[str, str]:
        parent, _, leaf = _name(repo, root).rpartition("/")
        return parent, leaf

    # Grouped names are short, so give the column a fixed width that keeps
    # each on one line (up to half the screen) and let the other columns
    # wrap. A fixed width, rather than a minimum, keeps rich from pushing
    # the last column off the screen.
    longest = max(
        len(f"  {leaf}" if parent else leaf) for parent, leaf in (split(row[0]) for row in rows)
    )
    table.columns[0].width = min(max(longest, len("Repository")), console.width // 2)

    current: str | None = None
    for repo, bold, cells in sorted(rows, key=lambda row: split(row[0])):
        parent, leaf = split(repo)
        if parent != current:
            if table.row_count:
                table.add_section()
            if parent:
                table.add_row(f"[bold]{parent}/[/]", *[""] * len(cells))
            current = parent
        name = f"  {leaf}" if parent else leaf
        table.add_row(f"[bold]{name}[/]" if bold else name, *cells)


def _one_line(statuses: list[RepoStatus], errors: dict[Path, str]) -> str:
    """'3 dirty · 2 to push · 5 to pull', counting repos; empty when none
    needs attention."""
    counts = [
        (sum(s.has_changes for s in statuses), "dirty"),
        (sum(s.ahead > 0 for s in statuses), "to push"),
        (sum(s.behind > 0 for s in statuses), "to pull"),
        (sum(s.branch is not None and s.compared_with is None for s in statuses), "no upstream"),
        (sum(s.stashes > 0 for s in statuses), "stashed"),
        (len(errors), "fetch failed"),
    ]
    return " · ".join(f"{n} {label}" for n, label in counts if n)


def _repo_count(shown: int, total: int, filtered: bool) -> str:
    return f"{shown} of {total} repos match" if filtered else f"{total} repos"


def _count(n: int, style: str) -> str:
    return f"[{style}]{n}[/]" if n else DASH


def _changes(s: RepoStatus) -> str:
    parts = []
    if s.conflicted:
        parts.append(f"[red]{s.conflicted} conflicted[/]")
    if s.staged:
        parts.append(f"[green]{s.staged} staged[/]")
    if s.modified:
        parts.append(f"[yellow]{s.modified} modified[/]")
    if s.untracked:
        parts.append(f"[yellow]{s.untracked} untracked[/]")
    return ", ".join(parts) or DASH


def _notes(s: RepoStatus, fetch_error: str | None = None) -> str:
    notes = []
    if fetch_error:
        notes.append(f"[red]fetch failed: {fetch_error}[/]")
    if s.branch is not None and s.compared_with is None:
        notes.append("[red]no upstream[/]")
    elif s.upstream and s.compared_with != s.upstream:
        notes.append(f"[dim]tracks {s.upstream}[/]")
    if s.stashes:
        notes.append(f"[dim]{s.stashes} stashed[/]")
    if not notes and not s.needs_attention:
        notes.append("[green]ok[/]")
    return ", ".join(notes)


def _print_json(record: dict) -> None:
    typer.echo(json.dumps(record))


def _status_record(repo: Path, root: Path, s: RepoStatus, fetch_error: str | None) -> dict:
    return {
        "repo": _name(repo, root),
        "path": str(repo),
        "branch": s.branch,
        "head": s.head,
        "upstream": s.upstream,
        "compared_with": s.compared_with,
        "ahead": s.ahead,
        "behind": s.behind,
        "staged": s.staged,
        "modified": s.modified,
        "untracked": s.untracked,
        "conflicted": s.conflicted,
        "stashes": s.stashes,
        "fetch_error": fetch_error,
        "needs_attention": s.needs_attention or fetch_error is not None,
    }


def _pull_record(r: PullResult, root: Path) -> dict:
    return {
        "repo": _name(r.path, root),
        "path": str(r.path),
        "branch": r.branch,
        "outcome": r.outcome.name.lower(),
        "commits": r.commits,
        "detail": r.detail or None,
        "override": r.override,
        "applied": list(r.applied),
        "hook_error": r.hook_error,
        "hook": r.hook,
        "hooks_failed": r.hooks_failed,
        "submodule_error": r.submodule_error,
        "submodules_failed": r.submodules_failed,
    }


def _details_with_override(r: PullResult) -> str:
    detail = r.detail or ""
    if r.applied:
        info = f"override: {', '.join(r.applied)}"
        if r.override:
            info = f"{info} ({r.override})"
        detail = f"{detail}; {info}" if detail else info
    if r.hook_error:
        detail = f"{detail}; hook failed: {r.hook_error}" if detail else f"hook failed: {r.hook_error}"
    if r.submodule_error:
        detail = f"{detail}; submodule update failed: {r.submodule_error}" if detail else f"submodule update failed: {r.submodule_error}"
    return detail


def _show_status(
    root: Path,
    fetch: bool,
    show_all: bool,
    timeout: float = DEFAULT_FETCH_TIMEOUT,
    as_json: bool = False,
    filt: RepoFilter = RepoFilter(),
    group: bool = False,
    quiet: bool = False,
) -> int:
    """Print the status table (or JSON, or one summary line) and return how
    many repos need attention."""
    if quiet and as_json:
        err_console.print("[red]--quiet and --json can't be used together.[/]")
        raise typer.Exit(2)
    config = _config_or_exit(root, quiet)
    remote = config.pull.remote
    repos = _repos_or_exit(root, config)

    errors: dict[Path, str] = {}
    if fetch:
        with err_console.status(f"Fetching {len(repos)} repos..."):
            errors = fetch_all(repos, remote=remote, timeout=timeout)

    matched = [
        (repo, s) for repo, s in zip(repos, repo_statuses(repos, remote)) if filt.matches(s)
    ]
    if quiet:
        matched_repos = {repo for repo, _ in matched}
        matched_errors = {repo: e for repo, e in errors.items() if repo in matched_repos}
        line = _one_line([s for _, s in matched], matched_errors)
        if line:
            typer.echo(line)
        return sum(s.needs_attention or repo in matched_errors for repo, s in matched)
    rows: list[tuple[Path, bool, list[str]]] = []
    attention = 0
    for repo, s in matched:
        flagged = s.needs_attention or repo in errors
        attention += flagged
        if not (flagged or show_all):
            continue
        if as_json:
            _print_json(_status_record(repo, root, s, errors.get(repo)))
            continue
        rows.append((
            repo,
            flagged,
            [
                f"[cyan]{s.branch}[/]" if s.branch else f"[magenta]detached {s.head}[/]",
                _changes(s),
                _count(s.ahead, "blue"),
                _count(s.behind, "red"),
                _notes(s, errors.get(repo)),
            ],
        ))

    if as_json:
        return attention
    if rows:
        table = _table("Repository", "Branch", "Changes", "Push", "Pull", "Notes")
        _add_rows(table, rows, root, group)
        console.print(table)
    console.print(
        f"[bold]{_repo_count(len(matched), len(repos), filt.active)}:[/] {attention} need attention, "
        f"{len(matched) - attention} clean and in sync."
    )
    if not fetch:
        console.print("[dim](Remote state not refreshed; use --fetch to check for new commits to pull.)[/]")
    return attention


@app.command()
def status(
    root: RootArg = Path("."),
    fetch: Annotated[
        bool, typer.Option("--fetch", "-f", help="Fetch every repo first, so 'to pull' counts are current.")
    ] = False,
    show_all: Annotated[
        bool, typer.Option("--all", "-a", help="Also list repos that are clean and in sync.")
    ] = False,
    timeout: TimeoutOpt = DEFAULT_FETCH_TIMEOUT,
    as_json: JsonOpt = False,
    check: CheckOpt = False,
    dirty: DirtyOpt = False,
    ahead: AheadOpt = False,
    behind: BehindOpt = False,
    branch: BranchFilterOpt = None,
    group: GroupOpt = False,
    quiet: QuietOpt = False,
) -> None:
    """Show what to commit, push or pull in every repo."""
    filt = RepoFilter(dirty, ahead, behind, tuple(branch or ()))
    attention = _show_status(root, fetch, show_all, timeout, as_json, filt, group, quiet)
    if check and attention:
        raise typer.Exit(1)


@app.command()
def fetch(
    root: RootArg = Path("."),
    show_all: Annotated[
        bool, typer.Option("--all", "-a", help="Also list repos that are clean and in sync.")
    ] = False,
    timeout: TimeoutOpt = DEFAULT_FETCH_TIMEOUT,
    as_json: JsonOpt = False,
    check: CheckOpt = False,
    dirty: DirtyOpt = False,
    ahead: AheadOpt = False,
    behind: BehindOpt = False,
    branch: BranchFilterOpt = None,
    group: GroupOpt = False,
    quiet: QuietOpt = False,
) -> None:
    """Fetch every repo, then show what to commit, push or pull (same as status --fetch)."""
    filt = RepoFilter(dirty, ahead, behind, tuple(branch or ()))
    attention = _show_status(root, True, show_all, timeout, as_json, filt, group, quiet)
    if check and attention:
        raise typer.Exit(1)


@app.command()
def pull(
    root: RootArg = Path("."),
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Fetch and report what would be pulled; change nothing.")
    ] = False,
    branch: Annotated[
        list[str] | None,
        typer.Option(
            "--branch",
            "-b",
            help="Branch that may be pulled; repeat for several. Overrides pull.branches in recgit.yaml (default: main, develop).",
        ),
    ] = None,
    timeout: TimeoutOpt = DEFAULT_FETCH_TIMEOUT,
    as_json: JsonOpt = False,
    dirty: DirtyOpt = False,
    ahead: AheadOpt = False,
    behind: BehindOpt = False,
    group: GroupOpt = False,
) -> None:
    """Fast-forward every repo from origin, when that is safe.

    A repo is pulled only when it isn't excluded in recgit.yaml, is on one of
    the allowed branches, has no merge, rebase, cherry-pick, revert or bisect
    in progress, has nothing to commit (untracked files included, unless
    allowed), has the remote (origin by default) that the branch tracks or
    tracks nothing, and has nothing to push. The update is a fast-forward,
    never a merge commit or rebase.

    --dirty, --ahead and --behind choose repos by their state before pull
    fetches; run `recgit fetch` first for current --behind counts.
    """
    config = _config_or_exit(root)
    policy = config.pull
    if branch:
        policy = replace(policy, branches=tuple(branch))
    repos = _repos_or_exit(root, config)
    total = len(repos)
    filt = RepoFilter(dirty, ahead, behind)
    if filt.active:
        statuses = repo_statuses(repos, policy.remote)
        repos = [repo for repo, s in zip(repos, statuses) if filt.matches(s)]
        if not repos:
            err_console.print("No repos match the filters.")
            raise typer.Exit()

    with err_console.status("Checking and fetching repos..."):
        results = pull_all(
            repos, root, policy=policy, dry_run=dry_run, fetch_timeout=timeout, overrides=config.repos
        )

    failed = any(r.outcome is PullOutcome.FAILED for r in results)
    if as_json:
        for r in results:
            _print_json(_pull_record(r, root))
        if failed:
            raise typer.Exit(1)
        return

    style = {
        PullOutcome.PULLED: "green",
        PullOutcome.WOULD_PULL: "green",
        PullOutcome.UP_TO_DATE: "dim",
        PullOutcome.SKIPPED: "yellow",
        PullOutcome.FAILED: "red",
    }
    counts = {outcome: 0 for outcome in PullOutcome}
    rows: list[tuple[Path, bool, list[str]]] = []
    for r in results:
        counts[r.outcome] += 1
        rows.append((
            r.path,
            False,
            [
                f"[cyan]{r.branch}[/]" if r.branch else "[magenta]detached[/]",
                f"[{style[r.outcome]}]{r.outcome.value}"
                + (f" {r.commits}" if r.commits else "")
                + "[/]",
                _details_with_override(r),
            ],
        ))

    table = _table("Repository", "Branch", "Result", "Details")
    _add_rows(table, rows, root, group)
    console.print(table)
    done = PullOutcome.WOULD_PULL if dry_run else PullOutcome.PULLED
    summary = (
        f"[bold]{_repo_count(len(results), total, filt.active)}:[/] {counts[done]} {done.value}, "
        f"{counts[PullOutcome.UP_TO_DATE]} up to date, {counts[PullOutcome.SKIPPED]} skipped"
    )
    if counts[PullOutcome.FAILED]:
        summary += f", [red]{counts[PullOutcome.FAILED]} failed[/]"
    console.print(summary + ".")
    if counts[PullOutcome.FAILED]:
        raise typer.Exit(1)


@app.command()
def init(
    root: RootArg = Path("."),
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing recgit.yaml.")] = False,
) -> None:
    """Write a recgit.yaml with every setting and its default, ready to edit."""
    path = root / CONFIG_FILE
    if path.exists() and not force:
        console.print(f"[yellow]{path} already exists.[/] Use --force to overwrite it.")
        raise typer.Exit(1)
    path.write_text(TEMPLATE)
    console.print(f"Wrote {path}")


@app.command()
def config(root: RootArg = Path(".")) -> None:
    """Show the settings in effect for a folder and where each came from."""
    cfg = _config_or_exit(root)
    table = Table(box=box.ROUNDED, header_style="bold")
    table.add_column("Setting")
    table.add_column("Value", overflow="fold")
    table.add_column("Source")
    rows = [
        ("scan.max_depth", cfg.scan.max_depth, cfg.sources.get("scan.max_depth", "default")),
        ("scan.ignore", cfg.scan.ignore, cfg.sources.get("scan.ignore", "default")),
        ("pull.branches", cfg.pull.branches, cfg.sources.get("pull.branches", "default")),
        ("pull.remote", cfg.pull.remote, cfg.sources.get("pull.remote", "default")),
        ("pull.allow_untracked", cfg.pull.allow_untracked, cfg.sources.get("pull.allow_untracked", "default")),
        ("pull.exclude", cfg.pull.exclude, cfg.sources.get("pull.exclude", "default")),
        ("pull.hooks", cfg.pull.hooks, cfg.sources.get("pull.hooks", "default")),
        ("repos", cfg.repos, cfg.sources.get("repos", "default")),
    ]
    for setting, value, source in rows:
        table.add_row(setting, repr(value), source)
    console.print(table)
