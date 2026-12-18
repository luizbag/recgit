from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from recgit.cli import app
from recgit.config import PullConfig
from recgit.git import PullOutcome, find_repos, pull_all, repo_status


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the user's git config (signing, hooks, pull.rebase...) out of the tests."""
    config = tmp_path / "gitconfig"
    config.write_text(
        "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n"
        # Lets tests fake slow or prompting remotes with ext:: URLs.
        "[protocol \"ext\"]\n\tallow = always\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")


def run(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


class Origin:
    """A bare origin with main and develop, and a working copy to push from."""

    def __init__(self, base: Path) -> None:
        self.bare = base / "origin.git"
        self.seed = base / "seed"
        run(base, "init", "--quiet", "--bare", str(self.bare))
        run(base, "clone", "--quiet", str(self.bare), str(self.seed))
        (self.seed / "f").write_text("a\n")
        run(self.seed, "add", "f")
        run(self.seed, "commit", "--quiet", "-m", "first")
        run(self.seed, "push", "--quiet", "origin", "main", "main:develop")

    def clone(self, dest: Path, branch: str = "main") -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(dest.parent, "clone", "--quiet", "--branch", branch, str(self.bare), str(dest))
        return dest

    def advance(self, commits: int = 2) -> None:
        for i in range(commits):
            run(self.seed, "commit", "--quiet", "--allow-empty", "-m", f"remote {i}")
        run(self.seed, "push", "--quiet", "--force", "origin", "main", "main:develop")


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return Origin(tmp_path)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "repos"
    path.mkdir()
    return path


def outcome_of(root: Path, name: str, dry_run: bool = False, policy: PullConfig = PullConfig()):
    results = {r.path.name: r for r in pull_all(find_repos(root), root, policy, dry_run=dry_run)}
    return results[name]


# --- discovery ---------------------------------------------------------------


def test_finds_nested_repos_and_skips_scratch_worktrees_and_node_modules(origin, root):
    origin.clone(root / "top")
    (root / "group").mkdir()
    origin.clone(root / "group" / "nested")
    origin.clone(root / "top" / "scratch" / "ignored")
    (root / "top" / "node_modules").mkdir()
    origin.clone(root / "top" / "node_modules" / "ignored")
    (root / "top" / ".claude").mkdir()
    run(root / "top", "worktree", "add", "--quiet", "-b", "wt", ".claude/worktrees/wt")

    assert [p.relative_to(root).as_posix() for p in find_repos(root)] == ["group/nested", "top"]


def test_finds_worktrees_outside_claude_folder(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "worktree", "add", "--quiet", "-b", "wt", str(root / "wt"))
    assert {p.name for p in find_repos(root)} == {"repo", "wt"}


# --- status ------------------------------------------------------------------


def test_status_counts_changes_commits_and_stashes(origin, root):
    repo = origin.clone(root / "repo")
    (repo / "f").write_text("stash me\n")
    run(repo, "stash", "--quiet")
    run(repo, "commit", "--quiet", "--allow-empty", "-m", "local")
    (repo / "g").write_text("staged\n")
    run(repo, "add", "g")
    (repo / "f").write_text("modified\n")
    (repo / "new").write_text("untracked\n")
    origin.advance(3)
    run(repo, "fetch", "--quiet")

    s = repo_status(repo)
    assert (s.branch, s.upstream) == ("main", "origin/main")
    assert (s.staged, s.modified, s.untracked, s.stashes) == (1, 1, 1, 1)
    assert (s.ahead, s.behind) == (1, 3)
    assert s.needs_attention


def test_clean_repo_needs_no_attention(origin, root):
    s = repo_status(origin.clone(root / "repo"))
    assert not s.needs_attention


def test_branch_without_upstream_needs_attention(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "-b", "local-only")
    s = repo_status(repo)
    assert s.upstream is None and s.needs_attention


# --- pull: the happy paths ---------------------------------------------------


def test_pulls_main_that_is_behind(origin, root):
    repo = origin.clone(root / "repo")
    origin.advance(2)
    result = outcome_of(root, "repo")
    assert (result.outcome, result.commits) == (PullOutcome.PULLED, 2)
    assert repo_status(repo).behind == 0
    assert run(repo, "rev-parse", "HEAD") == run(origin.seed, "rev-parse", "HEAD")


def test_pulls_develop_too(origin, root):
    origin.clone(root / "repo", branch="develop")
    origin.advance(1)
    assert outcome_of(root, "repo").outcome is PullOutcome.PULLED


def test_up_to_date(origin, root):
    origin.clone(root / "repo")
    assert outcome_of(root, "repo").outcome is PullOutcome.UP_TO_DATE


def test_dry_run_changes_nothing(origin, root):
    repo = origin.clone(root / "repo")
    before = run(repo, "rev-parse", "HEAD")
    origin.advance(2)
    result = outcome_of(root, "repo", dry_run=True)
    assert (result.outcome, result.commits) == (PullOutcome.WOULD_PULL, 2)
    assert run(repo, "rev-parse", "HEAD") == before


def test_fast_forwards_even_when_pull_rebase_is_set(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "config", "pull.rebase", "true")
    origin.advance(1)
    assert outcome_of(root, "repo").outcome is PullOutcome.PULLED


# --- pull: every reason to skip ----------------------------------------------


def skipped_because(root: Path, name: str) -> str:
    result = outcome_of(root, name)
    assert result.outcome is PullOutcome.SKIPPED
    return result.detail


def test_skips_other_branches(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "-b", "feature/x")
    origin.advance()
    assert skipped_because(root, "repo") == "on feature/x, not main or develop"


def test_skips_detached_head(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "--detach")
    assert skipped_because(root, "repo").startswith("on detached HEAD at ")


def test_skips_modified_files(origin, root):
    repo = origin.clone(root / "repo")
    (repo / "f").write_text("changed\n")
    origin.advance()
    assert skipped_because(root, "repo") == "has changes to commit"
    assert (repo / "f").read_text() == "changed\n"


def test_skips_untracked_files(origin, root):
    repo = origin.clone(root / "repo")
    (repo / "new").write_text("x\n")
    origin.advance()
    assert skipped_because(root, "repo") == "has untracked files"


def test_skips_commits_to_push(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "commit", "--quiet", "--allow-empty", "-m", "local")
    assert skipped_because(root, "repo") == "1 commit(s) to push"


def test_skips_diverged(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "commit", "--quiet", "--allow-empty", "-m", "local")
    origin.advance(2)
    assert skipped_because(root, "repo") == "1 commit(s) to push, 2 to pull (diverged)"


def test_skips_merge_in_progress_even_with_conflicts_resolved(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "-b", "side")
    (repo / "f").write_text("side\n")
    run(repo, "commit", "--quiet", "-am", "side")
    run(repo, "checkout", "--quiet", "main")
    (repo / "f").write_text("main\n")
    run(repo, "commit", "--quiet", "-am", "main")
    subprocess.run(["git", "merge", "side"], cwd=repo, capture_output=True)
    (repo / "f").write_text("resolved\n")
    run(repo, "add", "f")
    run(repo, "commit", "--quiet", "-m", "wip")  # leaves a clean tree...
    run(repo, "update-ref", "MERGE_HEAD", "side")  # ...with the merge still marked open
    assert skipped_because(root, "repo") == "operation in progress (MERGE_HEAD)"


def test_skips_rebase_in_progress(origin, root):
    repo = origin.clone(root / "repo")
    git_dir = repo / ".git" / "rebase-merge"
    git_dir.mkdir()
    assert skipped_because(root, "repo") == "operation in progress (rebase-merge)"


def test_skips_repo_without_origin(root):
    repo = root / "repo"
    repo.mkdir()
    run(repo, "init", "--quiet")
    run(repo, "commit", "--quiet", "--allow-empty", "-m", "x")
    assert skipped_because(root, "repo") == "no origin remote"


def test_skips_branch_tracking_another_remote(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "remote", "add", "fork", str(origin.bare))
    run(repo, "fetch", "--quiet", "fork")
    run(repo, "branch", "--quiet", "--set-upstream-to", "fork/main")
    assert skipped_because(root, "repo") == "tracks fork/main, not origin/main"


def test_skips_when_origin_has_no_such_branch(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "-b", "develop-local")
    run(repo, "branch", "--quiet", "-m", "develop-local", "main2")
    result = pull_all([repo], root, PullConfig(branches=("main2",)))[0]
    assert (result.outcome, result.detail) == (PullOutcome.SKIPPED, "origin/main2 not found")


# --- CLI ---------------------------------------------------------------------


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch):
    """Invoke recgit on a wide, colourless console so table rows stay on one line."""
    from rich.console import Console

    import recgit.cli

    monkeypatch.setattr(recgit.cli, "console", Console(width=200, no_color=True, highlight=False))
    monkeypatch.setattr(
        recgit.cli, "err_console", Console(stderr=True, width=200, no_color=True, highlight=False)
    )
    runner = CliRunner()

    def invoke(*args: str):
        result = runner.invoke(app, list(args))
        return result

    return invoke


def cells(output: str, repo: str) -> list[str]:
    """The cells of the table row for repo."""
    for line in output.splitlines():
        parts = [c.strip() for c in line.strip().strip("│").split("│")]
        if parts and parts[0] == repo:
            return parts
    raise AssertionError(f"no row for {repo!r} in:\n{output}")


def test_cli_status_table(origin, root, cli):
    origin.clone(root / "behind")
    dirty = origin.clone(root / "dirty")
    (dirty / "f").write_text("changed\n")
    run(dirty, "commit", "--quiet", "--allow-empty", "-m", "local")
    origin.advance(2)
    origin.clone(root / "clean")

    result = cli("fetch", str(root))
    assert result.exit_code == 0, result.output
    header = cells(result.output, "Repository")
    assert header == ["Repository", "Branch", "Changes", "Push", "Pull", "Notes"]
    assert cells(result.output, "behind") == ["behind", "main", "-", "-", "2", ""]
    assert cells(result.output, "dirty") == ["dirty", "main", "1 modified", "1", "2", ""]
    assert "│ clean" not in result.output
    assert "3 repos: 2 need attention, 1 clean and in sync." in result.output

    result = cli("status", "--all", str(root))
    assert cells(result.output, "clean") == ["clean", "main", "-", "-", "-", "ok"]


def test_cli_pull_table(origin, root, cli):
    origin.clone(root / "behind")
    dirty = origin.clone(root / "dirty")
    (dirty / "f").write_text("changed\n")
    origin.advance(2)

    result = cli("pull", "--dry-run", str(root))
    assert result.exit_code == 0, result.output
    assert cells(result.output, "Repository") == ["Repository", "Branch", "Result", "Details"]
    assert cells(result.output, "behind") == ["behind", "main", "would pull 2", ""]
    assert cells(result.output, "dirty") == ["dirty", "main", "skipped", "has changes to commit"]

    result = cli("pull", str(root))
    assert result.exit_code == 0, result.output
    assert cells(result.output, "behind") == ["behind", "main", "pulled 2", ""]
    assert "2 repos: 1 pulled, 0 up to date, 1 skipped." in result.output


def test_cli_branch_option(origin, root, cli):
    repo = origin.clone(root / "repo")
    run(repo, "checkout", "--quiet", "-b", "release")
    result = cli("pull", "-b", "release", str(root))
    assert cells(result.output, "repo") == ["repo", "release", "skipped", "origin/release not found"]


# --- recgit.yaml -------------------------------------------------------------

from recgit.config import CONFIG_FILE, TEMPLATE, ScanConfig  # noqa: E402


def names(root: Path, scan: ScanConfig) -> list[str]:
    return [p.relative_to(root).as_posix() for p in find_repos(root, scan)]


def test_max_depth_limits_how_deep_repos_are_found(origin, root):
    origin.clone(root / "top")
    origin.clone(root / "a" / "two")
    origin.clone(root / "a" / "b" / "three")
    assert names(root, ScanConfig(max_depth=1)) == ["top"]
    assert names(root, ScanConfig(max_depth=2)) == ["a/two", "top"]
    assert names(root, ScanConfig(max_depth=None)) == ["a/b/three", "a/two", "top"]


def test_ignore_replaces_the_defaults(origin, root):
    origin.clone(root / "scratch" / "kept")
    origin.clone(root / "vendor" / "skipped")
    origin.clone(root / "team" / "archive" / "old")
    assert names(root, ScanConfig(ignore=("vendor", "team/archive"))) == ["scratch/kept"]


def test_exclude_keeps_a_repo_from_being_pulled(origin, root):
    origin.clone(root / "team" / "legacy")
    origin.clone(root / "team" / "app")
    origin.advance()
    results = {r.path.name: r for r in pull_all(find_repos(root), root, PullConfig(exclude=("team/legacy",)))}
    assert (results["legacy"].outcome, results["legacy"].detail) == (PullOutcome.SKIPPED, "excluded in recgit.yaml")
    assert results["app"].outcome is PullOutcome.PULLED


def test_allow_untracked(origin, root):
    repo = origin.clone(root / "repo")
    (repo / "notes.txt").write_text("mine\n")
    origin.advance()
    result = outcome_of(root, "repo", policy=PullConfig(allow_untracked=True))
    assert result.outcome is PullOutcome.PULLED
    assert (repo / "notes.txt").read_text() == "mine\n"


def test_allow_untracked_still_blocks_modified_files(origin, root):
    repo = origin.clone(root / "repo")
    (repo / "f").write_text("changed\n")
    assert skipped_because_with(root, "repo", PullConfig(allow_untracked=True)) == "has changes to commit"


def test_custom_remote(origin, root):
    repo = origin.clone(root / "repo")
    run(repo, "remote", "rename", "origin", "upstream")
    origin.advance(2)
    assert skipped_because(root, "repo") == "no origin remote"
    result = outcome_of(root, "repo", policy=PullConfig(remote="upstream"))
    assert (result.outcome, result.commits) == (PullOutcome.PULLED, 2)


def skipped_because_with(root: Path, name: str, policy: PullConfig) -> str:
    result = outcome_of(root, name, policy=policy)
    assert result.outcome is PullOutcome.SKIPPED
    return result.detail


def test_cli_reads_config_and_branch_flag_overrides_it(origin, root, cli):
    repo = origin.clone(root / "repo", branch="develop")
    origin.clone(root / "deep" / "er" / "hidden")
    (root / CONFIG_FILE).write_text("scan:\n  max_depth: 2\npull:\n  branches: [main]\n")
    origin.advance()

    result = cli("pull", "--dry-run", str(root))
    assert result.exit_code == 0, result.output
    assert f"Using {root / CONFIG_FILE}" in result.output
    assert "hidden" not in result.output
    assert cells(result.output, "repo")[2:] == ["skipped", "on develop, not main"]

    result = cli("pull", "--dry-run", "-b", "develop", str(root))
    assert cells(result.output, "repo")[2] == "would pull 2"
    assert run(repo, "rev-parse", "HEAD") != run(origin.seed, "rev-parse", "HEAD")


def test_cli_rejects_invalid_config(root, cli):
    (root / CONFIG_FILE).write_text("scan:\n  depth: 2\n")
    for command in ("status", "pull"):
        result = cli(command, str(root))
        assert result.exit_code == 2
        assert "unknown setting scan.depth" in result.output


def test_cli_init_writes_template_and_refuses_to_overwrite(root, cli):
    result = cli("init", str(root))
    assert result.exit_code == 0, result.output
    assert (root / CONFIG_FILE).read_text() == TEMPLATE

    (root / CONFIG_FILE).write_text("pull:\n  branches: [main]\n")
    result = cli("init", str(root))
    assert result.exit_code == 1 and "already exists" in result.output
    assert (root / CONFIG_FILE).read_text() == "pull:\n  branches: [main]\n"

    assert cli("init", "--force", str(root)).exit_code == 0
    assert (root / CONFIG_FILE).read_text() == TEMPLATE


# --- fetches never hang --------------------------------------------------------

import time  # noqa: E402

from recgit.git import NO_PROMPT_ENV, fetch_all  # noqa: E402


def test_hanging_remote_times_out_and_others_still_fetch(origin, root):
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    fine = origin.clone(root / "fine")
    origin.advance(2)

    started = time.monotonic()
    errors = fetch_all([stuck, fine], timeout=1)
    assert time.monotonic() - started < 10
    assert errors == {stuck: "timed out after 1s"}
    assert repo_status(fine).behind == 2


def test_remote_that_wants_input_fails_at_once(origin, root):
    repo = origin.clone(root / "repo")
    # Reads from the terminal, as ssh does for a passphrase or host key.
    run(repo, "remote", "set-url", "origin", "ext::sh -c cat% /dev/tty")
    started = time.monotonic()
    errors = fetch_all([repo], timeout=20)
    assert time.monotonic() - started < 10
    assert repo in errors


def test_git_never_prompts(root):
    from recgit.git import git

    assert NO_PROMPT_ENV == {"GIT_TERMINAL_PROMPT": "0", "SSH_ASKPASS_REQUIRE": "never"}
    # ...and git really runs with it, plus the current environment.
    out = git(root, "-c", "alias.env=!env", "env")
    assert "GIT_TERMINAL_PROMPT=0" in out and "GIT_CONFIG_NOSYSTEM=1" in out


def test_failed_fetch_is_a_row_in_the_status_table(origin, root, cli):
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    origin.clone(root / "fine")
    origin.advance(1)

    result = cli("fetch", "--timeout", "1", str(root))
    assert result.exit_code == 0, result.output
    assert cells(result.output, "stuck")[-1] == "fetch failed: timed out after 1s"
    assert cells(result.output, "fine")[4] == "1"


def test_failed_fetch_is_a_failed_row_in_pull(origin, root, cli):
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    result = cli("pull", "-t", "1", str(root))
    assert result.exit_code == 1
    assert cells(result.output, "stuck")[2:] == ["failed", "fetch failed: timed out after 1s"]


# --- version and completion -----------------------------------------------------


def test_version(cli):
    from importlib.metadata import version

    for flag in ("--version", "-V"):
        result = cli(flag)
        assert result.exit_code == 0, result.output
        assert result.output.strip() == f"recgit {version('recgit')}"


def test_shell_completion_script(cli):
    result = cli("--show-completion", "zsh")
    assert result.exit_code == 0, result.output
    assert "complete_zsh" in result.output


# --- status uses pull.remote ----------------------------------------------------


@pytest.fixture
def two_remotes(origin, root, tmp_path):
    """A repo whose main tracks origin/main, plus an "upstream" remote that is
    3 commits ahead of origin."""
    upstream = tmp_path / "upstream.git"
    run(tmp_path, "clone", "--quiet", "--bare", str(origin.bare), str(upstream))
    for i in range(3):
        run(origin.seed, "commit", "--quiet", "--allow-empty", "-m", f"upstream {i}")
    run(origin.seed, "push", "--quiet", str(upstream), "main")
    repo = origin.clone(root / "repo")
    run(repo, "remote", "add", "upstream", str(upstream))
    return repo


def test_status_counts_against_the_configured_remote(two_remotes, root, cli):
    (root / CONFIG_FILE).write_text("pull:\n  remote: upstream\n")
    result = cli("fetch", str(root))  # must fetch upstream for the 3 to show
    assert result.exit_code == 0, result.output
    assert cells(result.output, "repo")[3:] == ["-", "3", "tracks origin/main"]


def test_status_without_config_counts_against_origin(two_remotes, root, cli):
    result = cli("fetch", "--all", str(root))
    assert cells(result.output, "repo")[3:] == ["-", "-", "ok"]


def test_configured_remote_missing_falls_back_to_upstream(origin, root, cli):
    origin.clone(root / "repo")
    origin.advance(2)
    (root / CONFIG_FILE).write_text("pull:\n  remote: upstream\n")
    result = cli("fetch", str(root))
    assert result.exit_code == 0, result.output
    assert cells(result.output, "repo")[3:] == ["-", "2", ""]


def test_repo_status_compared_with(two_remotes):
    run(two_remotes, "fetch", "--quiet", "upstream")
    s = repo_status(two_remotes, remote="upstream")
    assert (s.upstream, s.compared_with, s.behind) == ("origin/main", "upstream/main", 3)
    s = repo_status(two_remotes)
    assert (s.compared_with, s.behind) == ("origin/main", 0)


# --- JSON output ----------------------------------------------------------------

import json  # noqa: E402

STATUS_KEYS = {
    "repo", "path", "branch", "head", "upstream", "compared_with", "ahead", "behind",
    "staged", "modified", "untracked", "conflicted", "stashes", "fetch_error",
    "needs_attention",
}


def json_lines(result) -> dict[str, dict]:
    """Parse stdout as JSON Lines, keyed by repo; stdout must hold nothing else."""
    records = [json.loads(line) for line in result.stdout.splitlines()]
    return {r["repo"]: r for r in records}


def test_status_json(origin, root, cli):
    dirty = origin.clone(root / "team" / "dirty")
    (dirty / "f").write_text("changed\n")
    (dirty / "new").write_text("x\n")
    run(dirty, "commit", "--quiet", "--allow-empty", "-m", "local")
    origin.advance(2)
    origin.clone(root / "clean")
    (root / CONFIG_FILE).write_text("scan:\n  max_depth: 3\n")  # a stderr message

    result = cli("fetch", "--json", str(root))
    assert result.exit_code == 0, result.output
    records = json_lines(result)
    assert list(records) == ["team/dirty"]  # like the table: clean repos need --all
    r = records["team/dirty"]
    assert set(r) == STATUS_KEYS
    assert r == r | {
        "path": str(dirty),
        "branch": "main",
        "upstream": "origin/main",
        "compared_with": "origin/main",
        "ahead": 1,
        "behind": 2,
        "staged": 0,
        "modified": 1,
        "untracked": 1,
        "conflicted": 0,
        "stashes": 0,
        "fetch_error": None,
        "needs_attention": True,
    }
    assert len(r["head"]) == 7
    assert "Using" in result.stderr

    records = json_lines(cli("status", "--json", "--all", str(root)))
    assert records["clean"]["needs_attention"] is False


def test_status_json_reports_fetch_errors_and_detached_head(origin, root, cli):
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    detached = origin.clone(root / "detached")
    run(detached, "checkout", "--quiet", "--detach")

    records = json_lines(cli("fetch", "--json", "--all", "-t", "1", str(root)))
    assert records["stuck"]["fetch_error"] == "timed out after 1s"
    assert records["stuck"]["needs_attention"] is True
    assert records["detached"]["branch"] is None


def test_pull_json(origin, root, cli):
    origin.clone(root / "behind")
    dirty = origin.clone(root / "dirty")
    (dirty / "f").write_text("changed\n")
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    origin.advance(2)

    result = cli("pull", "--json", "--dry-run", "-t", "1", str(root))
    assert result.exit_code == 1  # the stuck fetch failed
    records = json_lines(result)
    assert records["behind"] == {
        "repo": "behind",
        "path": str(root / "behind"),
        "branch": "main",
        "outcome": "would_pull",
        "commits": 2,
        "detail": None,
        "override": None,
        "applied": [],
        "hook_error": None,
        "hook": None,
        "hooks_failed": False,
        "submodule_error": None,
        "submodules_failed": False,
    }
    assert (records["dirty"]["outcome"], records["dirty"]["detail"]) == ("skipped", "has changes to commit")
    assert records["stuck"]["outcome"] == "failed"


def test_json_with_no_repos_prints_nothing_on_stdout(root, cli):
    result = cli("status", "--json", str(root))
    assert result.exit_code == 0
    assert result.stdout == ""
    assert "No git repos found" in result.stderr


# --- exit codes -----------------------------------------------------------------


def test_check_exits_1_only_when_something_needs_attention(origin, root, cli):
    repo = origin.clone(root / "repo")
    assert cli("status", "--check", str(root)).exit_code == 0
    assert cli("status", str(root)).exit_code == 0

    (repo / "new").write_text("x\n")
    assert cli("status", "--check", str(root)).exit_code == 1
    assert cli("status", "--check", "--json", str(root)).exit_code == 1
    assert cli("status", str(root)).exit_code == 0  # without --check, still 0
    (repo / "new").unlink()

    origin.advance(1)
    assert cli("status", "--check", str(root)).exit_code == 0  # not fetched yet
    assert cli("fetch", "--check", str(root)).exit_code == 1


def test_check_counts_a_failed_fetch(origin, root, cli):
    stuck = origin.clone(root / "stuck")
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    assert cli("fetch", "--check", "-t", "1", str(root)).exit_code == 1


def test_invalid_config_exits_2(root, cli):
    (root / CONFIG_FILE).write_text("nope: 1\n")
    assert cli("status", "--check", str(root)).exit_code == 2


# --- filters and grouping -------------------------------------------------------

from recgit.git import RepoFilter, RepoStatus  # noqa: E402


def make_status(**kw) -> RepoStatus:
    return RepoStatus(path=Path("x"), branch=kw.pop("branch", "main"), head="abc1234",
                      upstream="origin/main", compared_with="origin/main", **kw)


@pytest.mark.parametrize(
    ("filt", "status", "expected"),
    [
        (RepoFilter(), make_status(), True),
        (RepoFilter(dirty=True), make_status(untracked=1), True),
        (RepoFilter(dirty=True), make_status(conflicted=1), True),
        (RepoFilter(dirty=True), make_status(ahead=1), False),
        (RepoFilter(dirty=True, behind=True), make_status(behind=2), True),  # either
        (RepoFilter(dirty=True, behind=True), make_status(ahead=1), False),
        (RepoFilter(ahead=True), make_status(ahead=1), True),
        (RepoFilter(branches=("develop",)), make_status(branch="develop"), True),
        (RepoFilter(branches=("feature/*",)), make_status(branch="feature/x"), True),
        (RepoFilter(branches=("feature/*",)), make_status(branch="main"), False),
        (RepoFilter(branches=("main",)), make_status(branch=None), False),
        # --branch narrows the state filters
        (RepoFilter(dirty=True, branches=("develop",)), make_status(branch="develop", modified=1), True),
        (RepoFilter(dirty=True, branches=("develop",)), make_status(branch="main", modified=1), False),
        (RepoFilter(dirty=True, branches=("develop",)), make_status(branch="develop"), False),
    ],
)
def test_repo_filter(filt, status, expected):
    assert filt.matches(status) is expected


@pytest.fixture
def mixed(origin, root):
    """dirty (modified), ahead (local commit), behind (after fetch), feat (on
    feature/x, clean) and clean."""
    dirty = origin.clone(root / "team" / "dirty")
    (dirty / "f").write_text("changed\n")
    ahead = origin.clone(root / "team" / "ahead")
    run(ahead, "commit", "--quiet", "--allow-empty", "-m", "local")
    behind = origin.clone(root / "behind")
    feat = origin.clone(root / "feat")
    run(feat, "checkout", "--quiet", "-b", "feature/x")
    run(feat, "push", "--quiet", "-u", "origin", "feature/x")
    origin.advance(1)
    run(behind, "fetch", "--quiet")
    origin.clone(root / "clean")
    return root


def listed(result) -> set[str]:
    return set(json_lines(result))


def test_status_filters(mixed, cli):
    root = str(mixed)
    assert listed(cli("status", "--json", "--dirty", root)) == {"team/dirty"}
    assert listed(cli("status", "--json", "--ahead", root)) == {"team/ahead"}
    assert listed(cli("status", "--json", "--behind", root)) == {"behind"}  # the only one fetched
    assert listed(cli("status", "--json", "--dirty", "--ahead", root)) == {"team/dirty", "team/ahead"}
    # --branch lists clean repos too, with --all
    assert listed(cli("status", "--json", "--all", "-b", "feature/*", root)) == {"feat"}
    assert listed(cli("status", "--json", "--all", "-b", "main", "--dirty", root)) == {"team/dirty"}


def test_filtered_summary_and_check(mixed, cli):
    result = cli("status", "--dirty", "--check", str(mixed))
    assert result.exit_code == 1
    assert "1 of 5 repos match: 1 need attention, 0 clean and in sync." in result.output
    result = cli("status", "--all", "-b", "feature/*", "--check", str(mixed))
    assert result.exit_code == 0
    assert "1 of 5 repos match: 0 need attention, 1 clean and in sync." in result.output


def test_fetch_filters_after_fetching(origin, root, cli):
    origin.clone(root / "behind")
    origin.clone(root / "clean")
    origin.advance(1)
    run(root / "clean", "pull", "--quiet", "--ff-only")
    assert listed(cli("status", "--json", "--behind", str(root))) == set()  # not fetched yet
    assert listed(cli("fetch", "--json", "--behind", str(root))) == {"behind"}


def test_pull_filters_choose_repos_before_fetching(origin, root, cli):
    origin.clone(root / "fetched")
    origin.clone(root / "unfetched")
    origin.advance(2)
    run(root / "fetched", "fetch", "--quiet")

    result = cli("pull", "--json", "--behind", str(root))
    assert result.exit_code == 0, result.output
    records = json_lines(result)
    assert list(records) == ["fetched"]
    assert records["fetched"]["outcome"] == "pulled"
    assert repo_status(root / "unfetched").behind == 0  # left alone

    result = cli("pull", "--behind", str(root))
    assert "No repos match the filters." in result.output


def test_group_shows_repos_under_their_folder(mixed, cli):
    result = cli("status", "--all", "--group", str(mixed))
    assert result.exit_code == 0, result.output
    names = [cells_of[0] for cells_of in (
        [c.strip() for c in line.strip().strip("│").split("│")]
        for line in result.output.splitlines() if line.startswith("│")
    )]
    assert names == ["Repository", "behind", "clean", "feat", "team/", "ahead", "dirty"]
    assert "│   ahead" in result.output  # indented under team/


def test_group_fits_80_columns(mixed, monkeypatch):
    from rich.console import Console

    import recgit.cli

    long = mixed / "a-folder-with-a-rather-long-name" / "and-a-repository-with-one-too"
    run(mixed / "team" / "dirty", "checkout", "--quiet", "-b", "feature/a-really-long-branch-name-here")
    subprocess.run(["git", "clone", "--quiet", str(mixed / "clean"), str(long)], check=True)
    monkeypatch.setattr(recgit.cli, "console", Console(width=80, no_color=True))
    for args in (["status", "--all", "--group"], ["pull", "--dry-run", "--group"]):
        result = CliRunner().invoke(app, [*args, str(mixed)])
        widths = [len(line) for line in result.stdout.splitlines()]
        assert max(widths) <= 80, result.stdout
        assert "and-a-repository-with-one-too" in result.stdout


# --- one-line summary -----------------------------------------------------------


def test_quiet_prints_one_line(mixed, cli):
    (mixed / CONFIG_FILE).write_text("scan:\n  max_depth: 3\n")
    result = cli("status", "-q", str(mixed))
    assert result.exit_code == 0, result.output
    # team/dirty has changes, team/ahead a commit to push, behind a commit
    # to pull; feat and clean need no attention.
    assert result.stdout == "1 dirty · 1 to push · 1 to pull\n"
    assert result.stderr == ""  # no "Using recgit.yaml" in a prompt


def test_quiet_prints_nothing_when_clean(origin, root, cli):
    origin.clone(root / "repo")
    result = cli("status", "-q", "--check", str(root))
    assert (result.exit_code, result.stdout) == (0, "")


def test_quiet_counts_what_check_counts(origin, root, cli):
    repo = origin.clone(root / "repo")
    (repo / "f").write_text("stash me\n")
    run(repo, "stash", "--quiet")
    local = origin.clone(root / "local")
    run(local, "checkout", "--quiet", "-b", "mine")
    result = cli("status", "-q", "--check", str(root))
    assert result.exit_code == 1
    assert result.stdout == "1 no upstream · 1 stashed\n"


def test_quiet_with_filters_and_fetch_errors(mixed, cli):
    stuck = mixed / "team" / "dirty"
    run(stuck, "remote", "set-url", "origin", "ext::sh -c sleep% 30")
    result = cli("fetch", "-q", "--dirty", "-t", "1", str(mixed))
    assert result.stdout == "1 dirty · 1 fetch failed\n"


def test_quiet_and_json_conflict(root, cli):
    assert cli("status", "-q", "--json", str(root)).exit_code == 2
