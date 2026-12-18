from __future__ import annotations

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
console = Console(highlight=False)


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

RootArg = Annotated[
    Path,
    typer.Argument(
        help="Folder to scan. Defaults to the current folder.",
        exists=True,
        file_okay=False,
        resolve_path=True,
    ),
]


def _config_or_exit(root: Path) -> Config:
    try:
        config = load_config(root)
    except ConfigError as e:
        console.print(f"[red]Invalid config:[/] {e}")
        raise typer.Exit(2) from e
    if config.path:
        console.print(f"[dim]Using {config.path}[/]")
    return config


def _repos_or_exit(root: Path, config: Config) -> list[Path]:
    repos = find_repos(root, config.scan)
    if not repos:
        console.print(f"No git repos found under {root}")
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


def _show_status(root: Path, fetch: bool, show_all: bool, timeout: float = DEFAULT_FETCH_TIMEOUT) -> None:
    config = _config_or_exit(root)
    remote = config.pull.remote
    repos = _repos_or_exit(root, config)

    errors: dict[Path, str] = {}
    if fetch:
        with console.status(f"Fetching {len(repos)} repos..."):
            errors = fetch_all(repos, remote=remote, timeout=timeout)

    table = _table("Repository", "Branch", "Changes", "Push", "Pull", "Notes")
    attention = 0
    for repo, s in zip(repos, repo_statuses(repos, remote)):
        flagged = s.needs_attention or repo in errors
        attention += flagged
        if flagged or show_all:
            table.add_row(
                f"[bold]{_name(repo, root)}[/]" if flagged else _name(repo, root),
                f"[cyan]{s.branch}[/]" if s.branch else f"[magenta]detached {s.head}[/]",
                _changes(s),
                _count(s.ahead, "blue"),
                _count(s.behind, "red"),
                _notes(s, errors.get(repo)),
            )

    if table.row_count:
        console.print(table)
    console.print(
        f"[bold]{len(repos)} repos:[/] {attention} need attention, "
        f"{len(repos) - attention} clean and in sync."
    )
    if not fetch:
        console.print("[dim](Remote state not refreshed; use --fetch to check for new commits to pull.)[/]")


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
) -> None:
    """Show what to commit, push or pull in every repo."""
    _show_status(root, fetch, show_all, timeout)


@app.command()
def fetch(
    root: RootArg = Path("."),
    show_all: Annotated[
        bool, typer.Option("--all", "-a", help="Also list repos that are clean and in sync.")
    ] = False,
    timeout: TimeoutOpt = DEFAULT_FETCH_TIMEOUT,
) -> None:
    """Fetch every repo, then show what to commit, push or pull (same as status --fetch)."""
    _show_status(root, fetch=True, show_all=show_all, timeout=timeout)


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
) -> None:
    """Fast-forward every repo from origin, when that is safe.

    A repo is pulled only when it isn't excluded in recgit.yaml, is on one of
    the allowed branches, has no merge, rebase, cherry-pick, revert or bisect
    in progress, has nothing to commit (untracked files included, unless
    allowed), has the remote (origin by default) that the branch tracks or
    tracks nothing, and has nothing to push. The update is a fast-forward,
    never a merge commit or rebase.
    """
    config = _config_or_exit(root)
    policy = config.pull
    if branch:
        policy = replace(policy, branches=tuple(branch))
    repos = _repos_or_exit(root, config)

    with console.status("Checking and fetching repos..."):
        results = pull_all(repos, root, policy=policy, dry_run=dry_run, fetch_timeout=timeout)

    style = {
        PullOutcome.PULLED: "green",
        PullOutcome.WOULD_PULL: "green",
        PullOutcome.UP_TO_DATE: "dim",
        PullOutcome.SKIPPED: "yellow",
        PullOutcome.FAILED: "red",
    }
    table = _table("Repository", "Branch", "Result", "Details")
    counts = {outcome: 0 for outcome in PullOutcome}
    for r in results:
        counts[r.outcome] += 1
        table.add_row(
            _name(r.path, root),
            f"[cyan]{r.branch}[/]" if r.branch else "[magenta]detached[/]",
            f"[{style[r.outcome]}]{r.outcome.value}"
            + (f" {r.commits}" if r.commits else "")
            + "[/]",
            r.detail,
        )

    console.print(table)
    done = PullOutcome.WOULD_PULL if dry_run else PullOutcome.PULLED
    summary = (
        f"[bold]{len(results)} repos:[/] {counts[done]} {done.value}, "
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
