"""Finding git repos under a folder, reading their status, and pulling them safely."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from recgit.config import (
    PullConfig,
    ScanConfig,
    matches_any,
    path_matches,
    resolve_pull_policy,
    RepoOverride,
    _repo_overrides,
)

# Files in the git dir that mean an operation is half done.
IN_PROGRESS_MARKERS = (
    "MERGE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)

FETCH_WORKERS = 8
# Status reads are local and quick, so more of them can run at once.
STATUS_WORKERS = min(32, (os.cpu_count() or 4) * 2)
DEFAULT_FETCH_TIMEOUT = 60.0  # seconds

# Git must never stop to ask for anything: recgit runs many commands at once
# behind a spinner, where a prompt would wait forever unseen. These are
# added to the environment of every git command.
NO_PROMPT_ENV = {
    # HTTPS: fail instead of asking for a username or password. Credential
    # helpers still work.
    "GIT_TERMINAL_PROMPT": "0",
    # SSH: never fall back to a graphical passphrase prompt. Keys in an
    # ssh-agent still work.
    "SSH_ASKPASS_REQUIRE": "never",
}

_running: set[subprocess.Popen[str]] = set()
_running_lock = threading.Lock()


class GitError(Exception):
    """A git command failed; the message is the first line of its stderr."""


def git(repo: Path, *args: str, timeout: float | None = None) -> str:
    """Run git in repo and return its output, raising GitError on failure.

    Git runs in a session of its own, with no terminal and no stdin, so
    neither git nor ssh can prompt: anything that needs input fails at once.
    After timeout seconds the whole process group (git and its ssh) is
    killed."""
    proc = subprocess.Popen(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **NO_PROMPT_ENV},
        start_new_session=True,
    )
    with _running_lock:
        _running.add(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        proc.communicate()
        raise GitError(f"timed out after {timeout:g}s") from None
    finally:
        with _running_lock:
            _running.discard(proc)
    if proc.returncode != 0:
        raise GitError(_explain(err) or f"git {args[0]} exited {proc.returncode}")
    return out.rstrip("\n")


def _explain(stderr: str) -> str:
    """The most useful line of git's stderr."""
    lines = [line.strip() for line in stderr.strip().splitlines() if line.strip()]
    if any("terminal prompts disabled" in line for line in lines):
        return "needs a username and password (set up a credential helper or use SSH)"
    return lines[0] if lines else ""


def _kill(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def kill_running() -> None:
    """Kill every git command still running, e.g. when the user presses
    Ctrl-C: they run in sessions of their own, so the terminal's interrupt
    doesn't reach them."""
    with _running_lock:
        procs = list(_running)
    for proc in procs:
        _kill(proc)


def relative(path: Path, root: Path) -> str:
    """path relative to root with / separators, "." for root itself."""
    return path.relative_to(root).as_posix()


def _is_git_repo(path: Path) -> bool:
    """Whether path is a usable git worktree/clone.

    A folder may contain a `.git` entry that is empty or malformed (for
    example left behind by a tool's cache); such folders are not repos and
    must not crash a scan. Ask git itself, since it is the source of truth.
    """
    try:
        git(path, "rev-parse", "--git-dir")
    except GitError:
        return False
    return True


def _include_covers(path: str, patterns: tuple[str, ...]) -> bool:
    """Whether an include pattern covers a path, or one of its ancestors."""
    if matches_any(path, patterns):
        return True
    parts = path.split("/")
    for i in range(1, len(parts)):
        ancestor = "/".join(parts[:i])
        if matches_any(ancestor, patterns):
            return True
    for pattern in patterns:
        # Descendants of a covered path are covered so we can descend into it.
        if pattern.startswith(path + "/"):
            return True
        if pattern.startswith("**/") and pattern[3:].startswith(path + "/"):
            return True
    return False


def find_repos(root: Path, scan: ScanConfig = ScanConfig()) -> list[Path]:
    """Every folder under root with a .git entry (a directory for clones, a
    file for worktrees), down to scan.max_depth and skipping folders that
    match scan.ignore."""
    repos = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        if (".git" in dirnames or ".git" in filenames) and _is_git_repo(here):
            repos.append(here)
        depth = len(here.relative_to(root).parts)
        if scan.max_depth is not None and depth >= scan.max_depth:
            dirnames[:] = []
            continue
        filtered: list[str] = []
        for d in dirnames:
            if d == ".git":
                continue
            child_rel = relative(here / d, root)
            if matches_any(child_rel, scan.ignore):
                continue
            # Hidden folders are skipped by default, unless an include pattern
            # explicitly covers them.
            if d.startswith(".") and not (
                scan.include and _include_covers(child_rel, scan.include)
            ):
                continue
            filtered.append(d)
        dirnames[:] = filtered
    if scan.include:
        repos = [repo for repo in repos if _include_covers(relative(repo, root), scan.include)]
    return sorted(repos)


@dataclass
class RepoStatus:
    path: Path
    branch: str | None  # None when HEAD is detached
    head: str  # short commit id
    upstream: str | None  # the branch's upstream in git config
    # What ahead and behind are counted against: <remote>/<branch> when a
    # remote was asked for and that branch exists, otherwise the upstream.
    compared_with: str | None = None
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    modified: int = 0
    untracked: int = 0
    conflicted: int = 0
    stashes: int = 0

    @property
    def has_changes(self) -> bool:
        return bool(self.staged or self.modified or self.untracked or self.conflicted)

    @property
    def needs_attention(self) -> bool:
        no_upstream = self.branch is not None and self.compared_with is None
        return bool(
            self.has_changes or self.ahead or self.behind or self.stashes or no_upstream
        )


@dataclass(frozen=True)
class RepoFilter:
    """Which repos a command works on. The state filters (dirty, ahead,
    behind) match a repo in any of those states; branches, glob patterns
    like feature/*, then narrow that down. No filters match every repo."""

    dirty: bool = False
    ahead: bool = False
    behind: bool = False
    branches: tuple[str, ...] = ()

    @property
    def active(self) -> bool:
        return bool(self.dirty or self.ahead or self.behind or self.branches)

    def matches(self, s: RepoStatus) -> bool:
        if self.branches and not (
            s.branch and any(fnmatchcase(s.branch, pattern) for pattern in self.branches)
        ):
            return False
        wanted = [
            state
            for enabled, state in (
                (self.dirty, s.has_changes),
                (self.ahead, s.ahead > 0),
                (self.behind, s.behind > 0),
            )
            if enabled
        ]
        return not wanted or any(wanted)


def repo_status(repo: Path, remote: str | None = None) -> RepoStatus:
    """Read a repo's branch, changes and stashes. With remote, ahead and
    behind are counted against <remote>/<branch> when it exists, whatever
    the branch's upstream is; otherwise against the upstream."""
    out = git(repo, "status", "--porcelain=v2", "--branch")
    branch: str | None = None
    head = ""
    upstream: str | None = None
    ahead = behind = staged = modified = untracked = conflicted = 0

    for line in out.splitlines():
        if line.startswith("# branch.oid "):
            head = line.split()[2][:7]
        elif line.startswith("# branch.head "):
            name = line.split(" ", 2)[2]
            branch = None if name == "(detached)" else name
        elif line.startswith("# branch.upstream "):
            upstream = line.split(" ", 2)[2]
        elif line.startswith("# branch.ab "):
            _, _, a, b = line.split()
            ahead, behind = int(a), -int(b)
        elif line.startswith(("1 ", "2 ")):
            xy = line.split()[1]
            staged += xy[0] != "."
            modified += xy[1] != "."
        elif line.startswith("u "):
            conflicted += 1
        elif line.startswith("? "):
            untracked += 1

    compared_with = upstream
    if remote and branch and upstream != f"{remote}/{branch}":
        target = f"{remote}/{branch}"
        try:
            git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{target}")
        except GitError:
            pass  # no such branch on that remote: keep the upstream's counts
        else:
            counts = git(repo, "rev-list", "--left-right", "--count", f"HEAD...{target}")
            ahead, behind = map(int, counts.split())
            compared_with = target

    stash_list = git(repo, "stash", "list")
    return RepoStatus(
        path=repo,
        branch=branch,
        head=head,
        upstream=upstream,
        compared_with=compared_with,
        ahead=ahead,
        behind=behind,
        staged=staged,
        modified=modified,
        untracked=untracked,
        conflicted=conflicted,
        stashes=len(stash_list.splitlines()),
    )


def repo_statuses(repos: list[Path], remote: str | None = None) -> list[RepoStatus]:
    """repo_status for every repo, read in parallel, in the same order."""
    with ThreadPoolExecutor(max_workers=STATUS_WORKERS) as pool:
        return list(pool.map(lambda repo: repo_status(repo, remote), repos))


def fetch_all(
    repos: list[Path], remote: str | None = None, timeout: float = DEFAULT_FETCH_TIMEOUT
) -> dict[Path, str]:
    """Fetch every repo in parallel: remote in the repos that have it, git's
    default remote in the others. Worktrees share their main repo's
    object store, so each shared git dir is fetched only once: fetching it
    twice at the same time fails on a lock. A fetch taking longer than
    timeout seconds is stopped. Returns {repo: error} for the fetches that
    failed."""
    by_common_dir: dict[str, Path] = {}
    for repo in repos:
        try:
            common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        except GitError:
            common = str(repo)
        by_common_dir.setdefault(common, repo)

    def fetch(repo: Path) -> tuple[Path, str | None]:
        # Fetch the asked-for remote when the repo has it; otherwise git's
        # default (the branch's upstream remote, or origin).
        args = ["fetch", "--quiet", "--prune"]
        try:
            if remote and remote in git(repo, "remote").split():
                args.append(remote)
            git(repo, *args, timeout=timeout)
            return repo, None
        except GitError as e:
            return repo, str(e)

    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        try:
            results = list(pool.map(fetch, by_common_dir.values()))
        except KeyboardInterrupt:
            kill_running()
            raise
    return {repo: err for repo, err in results if err}


class PullOutcome(Enum):
    PULLED = "pulled"
    WOULD_PULL = "would pull"
    UP_TO_DATE = "up to date"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class PullResult:
    path: Path
    outcome: PullOutcome
    detail: str = ""
    commits: int = 0
    branch: str | None = None  # None when HEAD is detached
    override: str | None = None  # matched per-repo override pattern, if any
    applied: tuple[str, ...] = ()  # pull settings the override changed
    hook_error: str | None = None  # post-pull hook failure, if any
    submodule_error: str | None = None  # submodule update failure, if any

    @property
    def hook(self) -> str | None:
        return self.hook_error

    @property
    def hooks_failed(self) -> bool:
        return self.hook_error is not None

    @property
    def submodules_failed(self) -> bool:
        return self.submodule_error is not None


def pull_blocker(repo: Path, policy: PullConfig, status: RepoStatus | None = None) -> str | None:
    """Why this repo must not be pulled, judged without contacting the
    remote, or None if it may be."""
    status = status or repo_status(repo)
    if status.branch not in policy.branches:
        current = status.branch or f"detached HEAD at {status.head}"
        return f"on {current}, not {' or '.join(policy.branches)}"

    git_dir = Path(git(repo, "rev-parse", "--absolute-git-dir"))
    for marker in IN_PROGRESS_MARKERS:
        if (git_dir / marker).exists():
            return f"operation in progress ({marker})"

    if status.staged or status.modified or status.conflicted:
        return "has changes to commit"
    if status.untracked and not policy.allow_untracked:
        return "has untracked files"

    try:
        git(repo, "remote", "get-url", policy.remote)
    except GitError:
        return f"no {policy.remote} remote"

    expected = f"{policy.remote}/{status.branch}"
    if status.upstream is not None and status.upstream != expected:
        return f"tracks {status.upstream}, not {expected}"

    return None


def fast_forward(repo: Path, remote: str, dry_run: bool, hooks: tuple[Any, ...] = (), submodules: bool = False) -> PullResult:
    """Fast-forward the current branch to <remote>/<branch>, after the repo
    passed pull_blocker and the remote was fetched. Never merges or rebases,
    whatever pull.rebase says, and skips the repo if it has commits to push."""
    branch = git(repo, "symbolic-ref", "--short", "HEAD")
    target = f"{remote}/{branch}"
    try:
        git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{target}")
    except GitError:
        return PullResult(repo, PullOutcome.SKIPPED, f"{target} not found")

    ahead, behind = map(int, git(repo, "rev-list", "--left-right", "--count", f"HEAD...{target}").split())
    if ahead:
        detail = f"{ahead} commit(s) to push"
        if behind:
            detail += f", {behind} to pull (diverged)"
        return PullResult(repo, PullOutcome.SKIPPED, detail)
    if not behind:
        return PullResult(repo, PullOutcome.UP_TO_DATE)
    if dry_run:
        return PullResult(repo, PullOutcome.WOULD_PULL, commits=behind)
    old_head = git(repo, "rev-parse", "HEAD")
    try:
        git(repo, "merge", "--ff-only", "--quiet", target)
    except GitError as e:
        return PullResult(repo, PullOutcome.FAILED, str(e))
    new_head = git(repo, "rev-parse", "HEAD")
    changed: list[str] = []
    if old_head and new_head and old_head != new_head:
        changed = git(repo, "diff", "--name-only", f"{old_head}..{new_head}").splitlines()

    submodule_error: str | None = None
    if submodules and not dry_run:
        try:
            git(repo, "submodule", "update", "--init", "--recursive", timeout=300)
        except GitError as e:
            submodule_error = str(e)

    hook_error: str | None = None
    if hooks and not dry_run:
        failures: list[str] = []
        for hook in hooks:
            if hook.files and not any(
                path_matches(changed_file, pattern)
                for changed_file in changed
                for pattern in hook.files
            ):
                continue
            try:
                proc = subprocess.run(
                    hook.run,
                    shell=True,
                    cwd=str(repo),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=300,
                )
            except Exception as e:  # noqa: BLE001
                failures.append(f"{hook.run}: {e}")
                continue
            if proc.returncode != 0:
                lines = (proc.stderr or proc.stdout or "").strip().splitlines()
                detail = lines[0] if lines else f"exit {proc.returncode}"
                failures.append(f"{hook.run}: {detail}")
        if failures:
            hook_error = "; ".join(failures)

    result = PullResult(repo, PullOutcome.PULLED, commits=behind)
    result.hook_error = hook_error
    result.submodule_error = submodule_error
    return result

def pull_all(
    repos: list[Path],
    root: Path,
    policy: PullConfig = PullConfig(),
    dry_run: bool = False,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
    overrides: Any = None,
    repos_overrides: Any = None,
    repo_overrides: Any = None,
    repo_config: Any = None,
    config: Any = None,
    **_kwargs: Any,
) -> list[PullResult]:
    if overrides is None:
        overrides = (
            repos_overrides
            or repo_overrides
            or repo_config
            or (getattr(config, "repos", None) if config is not None else None)
            or (getattr(config, "overrides", None) if config is not None else None)
            or ()
        )
    if isinstance(overrides, dict):
        overrides = _repo_overrides(overrides)
    elif isinstance(overrides, (list, tuple)) and overrides and isinstance(overrides[0], dict):
        overrides = _repo_overrides(list(overrides))
    overrides = tuple(overrides or ())

    statuses = dict(zip(repos, repo_statuses(repos)))
    effective_policy: dict[Path, PullConfig] = {}
    override_info: dict[Path, tuple[str | None, tuple[str, ...]]] = {}
    for repo in repos:
        eff, match, applied = resolve_pull_policy(policy, overrides, repo, root)
        effective_policy[repo] = eff
        override_info[repo] = (match, applied)

    blockers = {}
    for repo in repos:
        p = effective_policy[repo]
        blockers[repo] = (
            "excluded in recgit.yaml"
            if matches_any(relative(repo, root), policy.exclude)
            else pull_blocker(repo, p, statuses[repo])
        )
    candidates = [repo for repo, reason in blockers.items() if reason is None]

    fetch_errors: dict[Path, str] = {}
    by_remote: dict[str, list[Path]] = {}
    for repo in candidates:
        by_remote.setdefault(effective_policy[repo].remote, []).append(repo)
    for remote, rs in by_remote.items():
        fetch_errors.update(fetch_all(rs, remote=remote, timeout=fetch_timeout))

    results = []
    for repo in repos:
        match, applied = override_info[repo]
        if blockers[repo] is not None:
            r = PullResult(repo, PullOutcome.SKIPPED, blockers[repo])
        elif repo in fetch_errors:
            r = PullResult(repo, PullOutcome.FAILED, f"fetch failed: {fetch_errors[repo]}")
        else:
            r = fast_forward(
                repo,
                effective_policy[repo].remote,
                dry_run,
                hooks=effective_policy[repo].hooks,
                submodules=effective_policy[repo].submodules,
            )
        r.branch = statuses[repo].branch
        r.override = match
        r.applied = applied
        results.append(r)
    return results
