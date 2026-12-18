from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from recgit.git import (
    DEFAULT_PULL_BRANCHES,
    PullOutcome,
    RepoStatus,
    fetch_all,
    find_repos,
    pull_all,
    repo_status,
)

app = typer.Typer(
    help="Check and update every git repo under a folder, recursively.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console(highlight=False)

RootArg = Annotated[
    Path,
    typer.Argument(
        help="Folder to scan. Defaults to the current folder.",
        exists=True,
        file_okay=False,
        resolve_path=True,
    ),
]


def _repos_or_exit(root: Path) -> list[Path]:
    repos = find_repos(root)
    if not repos:
        console.print(f"No git repos found under {root}")
        raise typer.Exit()
    return repos


def _name(repo: Path, root: Path) -> str:
    return str(repo.relative_to(root)) if repo != root else "."


def _table() -> Table:
    return Table(box=None, show_header=False, pad_edge=False, padding=(0, 2, 0, 0))


def _status_notes(s: RepoStatus) -> str:
    notes = []
    if s.conflicted:
        notes.append(f"[red]{s.conflicted} conflicted[/]")
    if s.staged:
        notes.append(f"[green]{s.staged} staged[/]")
    if s.modified:
        notes.append(f"[yellow]{s.modified} modified[/]")
    if s.untracked:
        notes.append(f"[yellow]{s.untracked} untracked[/]")
    if s.ahead:
        notes.append(f"[blue]{s.ahead} to push[/]")
    if s.behind:
        notes.append(f"[red]{s.behind} to pull[/]")
    if s.branch is not None and s.upstream is None:
        notes.append("[red]no upstream[/]")
    if s.stashes:
        notes.append(f"[dim]{s.stashes} stashed[/]")
    return ", ".join(notes) or "[green]ok[/]"


def _show_status(root: Path, fetch: bool, show_all: bool) -> None:
    repos = _repos_or_exit(root)

    if fetch:
        with console.status(f"Fetching {len(repos)} repos..."):
            errors = fetch_all(repos)
        for repo, err in errors.items():
            console.print(f"[red]fetch failed:[/] {_name(repo, root)}: {err}")

    table = _table()
    attention = 0
    for repo in repos:
        s = repo_status(repo)
        attention += s.needs_attention
        if s.needs_attention or show_all:
            branch = s.branch or f"(detached {s.head})"
            name = f"[bold]{_name(repo, root)}[/]" if s.needs_attention else _name(repo, root)
            table.add_row(name, f"[dim]{branch}[/]", _status_notes(s))

    if table.row_count:
        console.print(table)
        console.print()
    console.print(
        f"{len(repos)} repos: {attention} need attention, "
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
) -> None:
    """Show what to commit, push or pull in every repo."""
    _show_status(root, fetch, show_all)


@app.command()
def fetch(
    root: RootArg = Path("."),
    show_all: Annotated[
        bool, typer.Option("--all", "-a", help="Also list repos that are clean and in sync.")
    ] = False,
) -> None:
    """Fetch every repo, then show what to commit, push or pull (same as status --fetch)."""
    _show_status(root, fetch=True, show_all=show_all)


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
            help=f"Branch that may be pulled; repeat for several. Default: {', '.join(DEFAULT_PULL_BRANCHES)}.",
        ),
    ] = None,
) -> None:
    """Fast-forward every repo from origin, when that is safe.

    A repo is pulled only when it is on one of the allowed branches, has no
    merge, rebase, cherry-pick, revert or bisect in progress, has nothing to
    commit (untracked files included), has an origin remote that the branch
    tracks (or tracks nothing), and has nothing to push. The update is a
    fast-forward, never a merge commit or rebase.
    """
    branches = tuple(branch) if branch else DEFAULT_PULL_BRANCHES
    repos = _repos_or_exit(root)

    with console.status("Checking and fetching repos..."):
        results = pull_all(repos, branches=branches, dry_run=dry_run)

    style = {
        PullOutcome.PULLED: "green",
        PullOutcome.WOULD_PULL: "green",
        PullOutcome.UP_TO_DATE: "dim",
        PullOutcome.SKIPPED: "yellow",
        PullOutcome.FAILED: "red",
    }
    table = _table()
    counts = {outcome: 0 for outcome in PullOutcome}
    for r in results:
        counts[r.outcome] += 1
        if r.outcome in (PullOutcome.PULLED, PullOutcome.WOULD_PULL):
            text = f"[green]{r.outcome.value} {r.commits} commit(s)[/]"
        elif r.detail:
            text = f"[{style[r.outcome]}]{r.outcome.value}:[/] {r.detail}"
        else:
            text = f"[{style[r.outcome]}]{r.outcome.value}[/]"
        table.add_row(_name(r.path, root), text)

    console.print(table)
    console.print()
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
