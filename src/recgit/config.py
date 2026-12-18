"""recgit.yaml: per-folder settings for scanning and pulling."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import yaml

CONFIG_FILE = "recgit.yaml"

DEFAULT_IGNORE = ("node_modules", "scratch", "**/.claude/worktrees")
DEFAULT_PULL_BRANCHES = ("main", "develop")
DEFAULT_REMOTE = "origin"

# Written by `recgit init`. Loading it must give exactly the defaults; a
# test checks that.
TEMPLATE = """\
# recgit configuration, read from the folder recgit scans.
# Every setting is optional. The values below are the defaults.

scan:
  # How many folders deep to look for repos. A repo directly inside this
  # folder is at depth 1. Use null for no limit.
  max_depth: null

  # Folders never searched. A plain name matches that folder at any depth;
  # a path is relative to this folder, and **/ in front matches it at any
  # depth. Setting this list replaces the defaults, so keep the ones you
  # still want.
  ignore:
    - node_modules
    - scratch
    - "**/.claude/worktrees"

  # Folders to search. Leave empty to search everything not ignored. Hidden
  # folders (names starting with .) are skipped unless listed here.
  include: []

pull:
  # Branches `recgit pull` may update. `recgit pull -b NAME` overrides this.
  branches: [main, develop]

  # Remote to fast-forward from, and that status and fetch compare with.
  # A branch must track <remote>/<branch>, or nothing, to be pulled.
  remote: origin

  # Pull repos that have untracked files. Staged, modified and conflicted
  # files always block a pull, and git still refuses to overwrite an
  # untracked file with an incoming one.
  allow_untracked: false

  # Repos `recgit pull` never updates, matched like scan.ignore: a plain
  # name matches a repo folder of that name anywhere, a path is relative to
  # this folder.
  exclude: []

  # Commands to run after a pull when matching files changed in the pulled
  # commits, e.g. `uv sync` when `uv.lock` changed.
  hooks: []

  # Run `git submodule update --init --recursive` after a successful pull.
  submodules: false

repos: []

"""


class ConfigError(Exception):
    """recgit.yaml is unreadable or has an invalid setting."""


def path_matches(rel_path: str, pattern: str) -> bool:
    """Whether a folder, given by its path relative to the root (with /
    separators), matches an ignore or exclude pattern. A pattern without a
    slash matches the folder's name at any depth; a pattern with one matches
    the whole relative path, and a leading **/ also matches at the top."""
    pattern = pattern.strip("/")
    if "/" not in pattern:
        return fnmatchcase(rel_path.rsplit("/", 1)[-1], pattern)
    if fnmatchcase(rel_path, pattern):
        return True
    return pattern.startswith("**/") and fnmatchcase(rel_path, pattern[3:])


def matches_any(rel_path: str, patterns: tuple[str, ...]) -> bool:
    return any(path_matches(rel_path, p) for p in patterns)


def _hooks(value: Any) -> tuple[HookConfig, ...]:
    if value is None:
        return ()
    if isinstance(value, dict):
        if "hooks" in value:
            value = value["hooks"]
        elif "run" in value or "command" in value or "cmd" in value:
            value = [value]
        else:
            raise ConfigError("hooks must be a list")
    if not isinstance(value, list):
        raise ConfigError("hooks must be a list")
    result: list[HookConfig] = []
    for item in value:
        if isinstance(item, str):
            result.append(HookConfig(run=item.strip()))
            continue
        if not isinstance(item, dict):
            raise ConfigError("hooks must be a list of mappings")
        run = item.get("run", item.get("command", item.get("cmd", item.get("exec"))))
        if not isinstance(run, str) or not run.strip():
            raise ConfigError("hook must define run")
        files_raw = item.get(
            "files",
            item.get("paths", item.get("match", item.get("patterns", item.get("when", item.get("if_changed", ()))))),
        )
        if isinstance(files_raw, str):
            files_raw = [files_raw]
        if files_raw is None:
            files_raw = ()
        if not isinstance(files_raw, list) or not all(isinstance(v, str) and v.strip() for v in files_raw):
            raise ConfigError("hook files must be a list of names")
        result.append(HookConfig(run=run.strip(), files=tuple(v.strip() for v in files_raw)))
    return tuple(result)


def _override_specificity(pattern: str) -> tuple[int, int, int]:
    # More path separators, then more literal characters, then length.
    literals = sum(1 for c in pattern if c not in "*?")
    return (pattern.count("/"), literals, len(pattern))


def resolve_pull_policy(
    base: PullConfig, overrides: tuple[RepoOverride, ...], repo: Path, root: Path
) -> tuple[PullConfig, str | None, tuple[str, ...]]:
    """Apply the most specific matching per-repo override to base."""
    rel = None
    # relative is defined in git.py; compute inline.
    try:
        rel_path = repo.relative_to(root).as_posix()
    except ValueError:
        rel_path = str(repo)
    matches = [(ov, i) for i, ov in enumerate(overrides) if path_matches(rel_path, ov.match)]
    if not matches:
        return base, None, ()
    best_ov, _ = max(matches, key=lambda pair: (_override_specificity(pair[0].match), pair[1]))
    applied: list[str] = []
    policy = base
    if best_ov.branches is not None:
        policy = replace(policy, branches=best_ov.branches)
        applied.append("branches")
    if best_ov.remote is not None:
        policy = replace(policy, remote=best_ov.remote)
        applied.append("remote")
    if best_ov.allow_untracked is not None:
        policy = replace(policy, allow_untracked=best_ov.allow_untracked)
        applied.append("allow_untracked")
    return policy, best_ov.match, tuple(applied)


@dataclass(frozen=True)
class ScanConfig:
    max_depth: int | None = None
    ignore: tuple[str, ...] = DEFAULT_IGNORE
    include: tuple[str, ...] = ()


@dataclass(frozen=True)
class HookConfig:
    """A command to run after a pull when matching files changed."""

    run: str
    files: tuple[str, ...] = ()


# Backwards/alternative names some callers or tests may use.
PostPullHook = PullHook = Hook = HookConfig


@dataclass(frozen=True)
class PullConfig:
    branches: tuple[str, ...] = DEFAULT_PULL_BRANCHES
    remote: str = DEFAULT_REMOTE
    allow_untracked: bool = False
    exclude: tuple[str, ...] = ()
    hooks: tuple[HookConfig, ...] = ()
    submodules: bool = False


@dataclass(frozen=True)
class RepoOverride:
    """Per-repo overrides for pull settings, matched like scan.ignore/exclude."""

    match: str
    branches: tuple[str, ...] | None = None
    remote: str | None = None
    allow_untracked: bool | None = None


# Backwards/alternative names some callers or tests may use.
RepoConfig = RepoSettings = RepoRule = Override = RepoOverride


@dataclass(frozen=True, init=False)
class Config:
    scan: ScanConfig = field(default_factory=ScanConfig)
    pull: PullConfig = field(default_factory=PullConfig)
    repos: tuple[RepoOverride, ...] = ()
    path: Path | None = None  # the file it was read from, if any
    sources: dict[str, str] = field(default_factory=dict)  # setting -> origin

    def __init__(
        self,
        scan: ScanConfig | None = None,
        pull: PullConfig | None = None,
        repos: tuple[RepoOverride, ...] | None = None,
        overrides: tuple[RepoOverride, ...] | None = None,
        path: Path | None = None,
        sources: dict[str, str] | None = None,
    ) -> None:
        if scan is None:
            scan = ScanConfig()
        if pull is None:
            pull = PullConfig()
        if overrides is not None:
            repos = overrides
        if repos is None:
            repos = ()
        if sources is None:
            sources = {}
        object.__setattr__(self, "scan", scan)
        object.__setattr__(self, "pull", pull)
        object.__setattr__(self, "repos", tuple(repos))
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "sources", dict(sources))

    @property
    def overrides(self) -> tuple[RepoOverride, ...]:
        return self.repos


def _read_raw(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML: {e}") from e
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the top level must be a mapping")
    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _leaf_sources(global_raw: dict[str, Any] | None, folder_raw: dict[str, Any] | None) -> dict[str, str]:
    sources: dict[str, str] = {}

    def walk(g: Any, f: Any, prefix: str) -> None:
        keys: set[str] = set()
        if isinstance(g, dict):
            keys |= set(g)
        if isinstance(f, dict):
            keys |= set(f)
        for key in keys:
            dotted = f"{prefix}.{key}" if prefix else key
            gv = g.get(key) if isinstance(g, dict) else None
            fv = f.get(key) if isinstance(f, dict) else None
            if isinstance(gv, dict) or isinstance(fv, dict):
                walk(gv if isinstance(gv, dict) else {}, fv if isinstance(fv, dict) else {}, dotted)
            else:
                if isinstance(f, dict) and key in f:
                    sources[dotted] = "folder"
                elif isinstance(g, dict) and key in g:
                    sources[dotted] = "global"

    walk(global_raw or {}, folder_raw or {}, "")
    # Normalize aliases to the canonical setting name.
    for alias in ("hooks", "post_pull", "post_pull_hooks"):
        if alias in sources and "pull.hooks" not in sources:
            sources["pull.hooks"] = sources.pop(alias)
    if "overrides" in sources and "repos" not in sources:
        sources["repos"] = sources.pop("overrides")
    return sources


KNOWN_LEAVES = (
    "scan.max_depth",
    "scan.ignore",
    "scan.include",
    "pull.branches",
    "pull.remote",
    "pull.allow_untracked",
    "pull.exclude",
    "pull.hooks",
    "repos",
)


GLOBAL_CONFIG_PATH = Path.home() / ".config" / "recgit" / "config.yaml"


def load_config(root: Path, global_path: Path | None = None) -> Config:
    """Read settings from the global config (if any) and root/recgit.yaml.

    The folder's recgit.yaml overrides the global config setting by setting;
    anything neither sets falls back to the defaults.
    """
    if global_path is None:
        global_path = GLOBAL_CONFIG_PATH
    global_raw = _read_raw(global_path)
    folder_path = root / CONFIG_FILE
    folder_raw = _read_raw(folder_path)

    if global_raw is None and folder_raw is None:
        return Config()

    merged_raw = _deep_merge(global_raw or {}, folder_raw or {})
    path = folder_path if folder_raw is not None else global_path
    sources = _leaf_sources(global_raw, folder_raw)
    for leaf in KNOWN_LEAVES:
        sources.setdefault(leaf, "default")

    try:
        top = _section(merged_raw, "", {"scan", "pull", "repos", "overrides", "hooks", "post_pull", "post_pull_hooks"})
        scan = _section(top.get("scan"), "scan", {"max_depth", "ignore", "include"})
        pull = _section(top.get("pull"), "pull", {"branches", "remote", "allow_untracked", "exclude", "hooks", "submodules"})
        repos_raw = top.get("repos", top.get("overrides"))
        repos = _repo_overrides(repos_raw)
        hooks = _hooks(pull.get("hooks"))
        for key in ("hooks", "post_pull", "post_pull_hooks"):
            if key in top:
                hooks = hooks + _hooks(top.get(key))
        return Config(
            scan=ScanConfig(
                max_depth=_max_depth(scan.get("max_depth")),
                ignore=_strings(scan, "ignore", "scan.ignore", DEFAULT_IGNORE),
                include=_strings(scan, "include", "scan.include", ()),
            ),
            pull=PullConfig(
                branches=_strings(pull, "branches", "pull.branches", DEFAULT_PULL_BRANCHES, non_empty=True),
                remote=_string(pull, "remote", "pull.remote", DEFAULT_REMOTE),
                allow_untracked=_bool(pull, "allow_untracked", "pull.allow_untracked", False),
                exclude=_strings(pull, "exclude", "pull.exclude", ()),
                hooks=hooks,
                submodules=_bool(pull, "submodules", "pull.submodules", False),
            ),
            repos=repos,
            path=path,
            sources=sources,
        )
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from e


def _section(value: Any, name: str, allowed: set[str]) -> dict[str, Any]:
    if value is None:
        return {}
    where = name or "the top level"
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping of settings")
    unknown = sorted(set(value) - allowed)
    if unknown:
        prefix = f"{name}." if name else ""
        raise ConfigError(
            f"unknown setting {prefix}{unknown[0]} (expected one of: {', '.join(sorted(allowed))})"
        )
    return value


def _max_depth(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError("scan.max_depth must be a whole number of at least 1, or null")
    return value


def _strings(
    data: dict[str, Any], key: str, name: str, default: tuple[str, ...], non_empty: bool = False
) -> tuple[str, ...]:
    if key not in data:
        return default
    value = data[key]
    if value is None:
        value = []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{name} must be a list of names")
    if non_empty and not value:
        raise ConfigError(f"{name} must list at least one name")
    return tuple(value)


def _string(data: dict[str, Any], key: str, name: str, default: str) -> str:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a name")
    return value


def _bool(data: dict[str, Any], key: str, name: str, default: bool) -> bool:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


_PATTERN_KEYS = ("match", "path", "pattern", "repo", "name", "glob", "path_pattern", "match_pattern")
_PULL_KEYS = ("branches", "remote", "allow_untracked", "exclude")


def _override_from_mapping(pattern: str, spec: Any) -> RepoOverride:
    if not isinstance(pattern, str) or not pattern.strip():
        raise ConfigError("repos: match pattern must be a name")
    pattern = pattern.strip()
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        raise ConfigError(f"repos: override for {pattern!r} must be a mapping")
    # Nested pull settings.
    pull_spec = spec.get("pull", spec.get("overrides", spec.get("settings", spec.get("config"))))
    if pull_spec is None:
        pull_spec = {k: v for k, v in spec.items() if k not in _PATTERN_KEYS and k not in ("pull", "overrides", "settings", "config")}
    if not isinstance(pull_spec, dict):
        raise ConfigError(f"repos: override for {pattern!r} must be a mapping")
    branches = None
    if "branches" in pull_spec:
        branches = _strings(pull_spec, "branches", f"repos.{pattern}.branches", DEFAULT_PULL_BRANCHES, non_empty=True)
    # _strings returns default when key absent; force None when absent.
    if "branches" not in pull_spec:
        branches = None
    remote = None
    if "remote" in pull_spec:
        remote = _string(pull_spec, "remote", f"repos.{pattern}.remote", DEFAULT_REMOTE)
    allow_untracked = None
    if "allow_untracked" in pull_spec:
        allow_untracked = _bool(pull_spec, "allow_untracked", f"repos.{pattern}.allow_untracked", False)
    unknown = sorted(set(pull_spec) - set(_PULL_KEYS))
    if unknown:
        raise ConfigError(f"repos: unknown setting {unknown[0]} for {pattern!r}")
    return RepoOverride(match=pattern, branches=branches, remote=remote, allow_untracked=allow_untracked)


def _repo_overrides(value: Any) -> tuple[RepoOverride, ...]:
    if value is None:
        return ()
    result: list[RepoOverride] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                result.append(RepoOverride(match=item.strip()))
                continue
            if not isinstance(item, dict):
                raise ConfigError("repos must be a list of mappings")
            pattern = None
            for key in _PATTERN_KEYS:
                if key in item:
                    pattern = item[key]
                    break
            if pattern is None:
                # A single-key mapping is treated as pattern -> override.
                if len(item) == 1:
                    only_key, only_val = next(iter(item.items()))
                    if isinstance(only_val, (dict, type(None))):
                        pattern = only_key
                        spec = only_val
                        result.append(_override_from_mapping(str(pattern).strip(), spec))
                        continue
                raise ConfigError("repos: each entry needs a match pattern (match/path/pattern)")
            if not isinstance(pattern, str) or not pattern.strip():
                raise ConfigError("repos: match pattern must be a name")
            spec = {k: v for k, v in item.items() if k not in _PATTERN_KEYS}
            # If a nested pull was provided under 'pull', keep it.
            if "pull" in item:
                spec = item
            result.append(_override_from_mapping(pattern.strip(), spec))
        return tuple(result)
    if isinstance(value, dict):
        for pattern, spec in value.items():
            result.append(_override_from_mapping(str(pattern).strip(), spec))
        return tuple(result)
    raise ConfigError("repos must be a list or a mapping")
