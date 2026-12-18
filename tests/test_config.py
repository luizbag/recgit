from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from recgit.config import (
    CONFIG_FILE,
    TEMPLATE,
    Config,
    ConfigError,
    PullConfig,
    ScanConfig,
    load_config,
    path_matches,
)


def write(root: Path, text: str) -> None:
    (root / CONFIG_FILE).write_text(text)


def test_no_file_means_defaults(tmp_path):
    assert load_config(tmp_path) == Config()


def test_template_spells_out_exactly_the_defaults(tmp_path):
    write(tmp_path, TEMPLATE)
    config = load_config(tmp_path)
    assert (config.scan, config.pull) == (ScanConfig(), PullConfig())
    assert config.path == tmp_path / CONFIG_FILE


def test_empty_file_means_defaults(tmp_path):
    write(tmp_path, "# nothing yet\n")
    config = load_config(tmp_path)
    assert (config.scan, config.pull) == (ScanConfig(), PullConfig())


def test_reads_every_setting(tmp_path):
    write(
        tmp_path,
        """
scan:
  max_depth: 2
  ignore: [vendor, "archive/*"]
pull:
  branches: [main]
  remote: upstream
  allow_untracked: true
  exclude: [legacy-app]
""",
    )
    config = load_config(tmp_path)
    assert config.scan == ScanConfig(max_depth=2, ignore=("vendor", "archive/*"))
    assert config.pull == PullConfig(
        branches=("main",), remote="upstream", allow_untracked=True, exclude=("legacy-app",)
    )


def test_partial_settings_keep_other_defaults(tmp_path):
    write(tmp_path, "pull:\n  allow_untracked: true\n")
    config = load_config(tmp_path)
    assert config.scan == ScanConfig()
    assert config.pull == PullConfig(allow_untracked=True)


def test_empty_ignore_list_searches_everything(tmp_path):
    write(tmp_path, "scan:\n  ignore: []\n")
    assert load_config(tmp_path).scan.ignore == ()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("scna:\n  max_depth: 2\n", "unknown setting scna"),
        ("pull:\n  branch: [main]\n", "unknown setting pull.branch"),
        ("scan: [1, 2]\n", "scan must be a mapping"),
        ("- just\n- a list\n", "the top level must be a mapping"),
        ("scan:\n  max_depth: 0\n", "scan.max_depth must be a whole number"),
        ("scan:\n  max_depth: two\n", "scan.max_depth must be a whole number"),
        ("scan:\n  max_depth: true\n", "scan.max_depth must be a whole number"),
        ("scan:\n  ignore: node_modules\n", "scan.ignore must be a list"),
        ("pull:\n  branches: []\n", "pull.branches must list at least one"),
        ("pull:\n  branches: [main, 3]\n", "pull.branches must be a list"),
        ("pull:\n  remote: ''\n", "pull.remote must be a name"),
        ("pull:\n  allow_untracked: yes please\n", "pull.allow_untracked must be true or false"),
        ("scan: [unclosed\n", "not valid YAML"),
    ],
)
def test_invalid_settings_are_reported(tmp_path, text, message):
    write(tmp_path, text)
    with pytest.raises(ConfigError, match=message) as err:
        load_config(tmp_path)
    assert str(tmp_path / CONFIG_FILE) in str(err.value)


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("node_modules", "node_modules", True),
        ("a/b/node_modules", "node_modules", True),
        ("a/node_modules_old", "node_modules", False),
        ("a/old-app", "old-*", True),
        ("archive/x", "archive/*", True),
        ("team/archive/x", "archive/*", False),
        ("repo/.claude/worktrees", "**/.claude/worktrees", True),
        ("a/b/repo/.claude/worktrees", "**/.claude/worktrees", True),
        (".claude/worktrees", "**/.claude/worktrees", True),
        ("repo/.claude", "**/.claude/worktrees", False),
        ("team/legacy", "team/legacy/", True),
    ],
)
def test_path_matches(path, pattern, expected):
    assert path_matches(path, pattern) is expected


def test_template_is_valid_yaml_with_comments_for_every_setting():
    data = yaml.safe_load(TEMPLATE)
    assert set(data) == {"scan", "pull", "repos"}
    for key in ("max_depth", "ignore", "branches", "remote", "allow_untracked", "exclude"):
        assert f"  {key}:" in TEMPLATE
