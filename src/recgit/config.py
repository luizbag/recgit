"""recgit.yaml: per-folder settings for scanning and pulling."""

from __future__ import annotations

from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class ScanConfig:
    max_depth: int | None = None
    ignore: tuple[str, ...] = DEFAULT_IGNORE


@dataclass(frozen=True)
class PullConfig:
    branches: tuple[str, ...] = DEFAULT_PULL_BRANCHES
    remote: str = DEFAULT_REMOTE
    allow_untracked: bool = False
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    scan: ScanConfig = field(default_factory=ScanConfig)
    pull: PullConfig = field(default_factory=PullConfig)
    path: Path | None = None  # the file it was read from, if any


def load_config(root: Path) -> Config:
    """Read root/recgit.yaml, or return the defaults if there is none."""
    path = root / CONFIG_FILE
    if not path.is_file():
        return Config()
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML: {e}") from e
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from e

    try:
        top = _section(data, "", {"scan", "pull"})
        scan = _section(top.get("scan"), "scan", {"max_depth", "ignore"})
        pull = _section(top.get("pull"), "pull", {"branches", "remote", "allow_untracked", "exclude"})
        return Config(
            scan=ScanConfig(
                max_depth=_max_depth(scan.get("max_depth")),
                ignore=_strings(scan, "ignore", "scan.ignore", DEFAULT_IGNORE),
            ),
            pull=PullConfig(
                branches=_strings(pull, "branches", "pull.branches", DEFAULT_PULL_BRANCHES, non_empty=True),
                remote=_string(pull, "remote", "pull.remote", DEFAULT_REMOTE),
                allow_untracked=_bool(pull, "allow_untracked", "pull.allow_untracked", False),
                exclude=_strings(pull, "exclude", "pull.exclude", ()),
            ),
            path=path,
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
