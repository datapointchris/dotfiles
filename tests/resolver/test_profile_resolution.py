"""A profile resolved into a Machine: the tool sets it reaches, its subscriptions, flags and requirements."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from dotfiles import catalog
from dotfiles import machine as machines
from dotfiles import profile as profiles
from dotfiles.refusal import Refusal

LINUX = {'machine': 'box', 'platform': 'linux'}


def build(
    root: Path, declared: dict[str, Any], flags: dict[str, Any] | None = None, tool_sets: dict[str, dict[str, Any]] | None = None
) -> Path:
    """A synthetic base holding a flags.yml and tool sets, and a profile beside it."""
    install = root / 'install'
    install.mkdir(parents=True, exist_ok=True)
    (install / 'flags.yml').write_text(yaml.safe_dump(flags or {}, sort_keys=False))
    for name, body in (tool_sets or {}).items():
        (install / 'tool-sets').mkdir(exist_ok=True)
        (install / 'tool-sets' / f'{name}.yml').write_text(yaml.safe_dump(body, sort_keys=False))
    profile_path = root / 'profile.yml'
    profile_path.write_text(yaml.safe_dump({'schema_version': 1, **declared}, sort_keys=False))
    return profile_path


def load(
    root: Path, declared: dict[str, Any], flags: dict[str, Any] | None = None, tool_sets: dict[str, dict[str, Any]] | None = None
) -> machines.Machine:
    profile_path = build(root, declared, flags, tool_sets)
    return machines.load(profiles.load(profile_path), root, source=profile_path, home=root)


def refusal(
    root: Path, declared: dict[str, Any], flags: dict[str, Any] | None = None, tool_sets: dict[str, dict[str, Any]] | None = None
) -> str:
    with pytest.raises(Refusal) as refused:
        load(root, declared, flags, tool_sets)
    return str(refused.value) + ''.join(str(issue) for issue in getattr(refused.value, 'issues', ()))


def test_a_profile_takes_everything_its_tool_sets_reach(tmp_path: Path) -> None:
    """Nested two deep, with a name, a gate, a flag and a login in different files."""
    machine = load(
        tmp_path,
        {**LINUX, 'tool_sets': ['desk'], 'go_tools': ['own']},
        flags={'flags': [{'name': 'DOTFILES_SHELL_VI_MODE', 'default': True}]},
        tool_sets={
            'desk': {'tool_sets': ['shell'], 'go_tools': ['task'], 'logged_in_clis': ['gh']},
            'shell': {'go_tools': ['gdu'], 'tmux_plugins': True, 'nvim_plugins': True, 'flags': {'DOTFILES_SHELL_VI_MODE': False}},
        },
    )

    assert machine.tool_sets == ('desk', 'shell')
    assert machine.subscription('go_tools').names == {'own', 'task', 'gdu'}
    assert dict(machine.declarers['go_tools']) == {'own': '', 'task': 'desk', 'gdu': 'shell'}
    assert machine.declarer('tmux_plugins') == "tool set 'shell'"
    assert machine.wants('nvim_plugins')
    assert machine.flags['DOTFILES_SHELL_VI_MODE'] == 'false'
    assert machine.logged_in_clis == ('gh',)


@pytest.mark.parametrize(
    ('declared', 'tool_sets', 'said'),
    [
        ({'go_tools': ['task']}, {'shell': {'go_tools': ['task']}}, 'go_tools names task in both'),
        ({}, {'shell': {'system_packages': True}}, 'system_packages'),
        ({}, {}, 'names tool set shell, which no tree declares'),
        ({'tool_sets': ['desk']}, {'desk': {'tool_sets': ['shell']}}, 'tool set desk names tool set shell, which no tree declares'),
    ],
    ids=['a name in two files', 'a profile-only key in a tool set', 'a tool set with no file', 'a tool set naming one with no file'],
)
def test_a_tool_set_is_refused_where_it_would_copy_or_cannot_apply(tmp_path: Path, declared: dict, tool_sets: dict, said: str) -> None:
    assert said in refusal(tmp_path, {**LINUX, 'tool_sets': ['shell'], **declared}, tool_sets=tool_sets)


def test_every_catalog_section_has_a_subscription_rule() -> None:
    """A section with no rule raises a KeyError on the machine that installs it."""
    assert set(machines.SUBSCRIPTIONS) == set(catalog.SECTIONS)


def test_a_named_list_subscribes_to_exactly_those(tmp_path: Path) -> None:
    subscription = load(tmp_path, {**LINUX, 'go_tools': ['task', 'gdu']}).subscription('go_tools')

    assert subscription.coverage is machines.Coverage.NAMED
    assert subscription.names == {'task', 'gdu'}


def test_an_undeclared_wholesale_section_still_wants_everything(tmp_path: Path) -> None:
    """No profile names `macos_casks` — the catalog is its whole declaration — so reading absent as empty would drop every cask."""
    subscription = load(tmp_path, LINUX).subscription('macos_casks')

    assert subscription.coverage is machines.Coverage.ALL
    assert not subscription.declared


def test_an_undeclared_named_section_wants_nothing(tmp_path: Path) -> None:
    assert load(tmp_path, LINUX).subscription('go_tools').coverage is machines.Coverage.NONE


def test_system_packages_true_takes_the_whole_section(tmp_path: Path) -> None:
    assert load(tmp_path, {**LINUX, 'system_packages': True}).subscription('system_packages').coverage is machines.Coverage.ALL
    assert load(tmp_path, LINUX).subscription('system_packages').coverage is machines.Coverage.NONE


FLAGS = {'flags': [{'name': 'DOTFILES_SHELL_VI_MODE', 'default': True}, {'name': 'ZSHRC_DEBUG', 'default': False}]}


def test_a_flag_takes_its_default_unless_the_profile_overrides_it(tmp_path: Path) -> None:
    assert load(tmp_path, LINUX, FLAGS).flags == {'DOTFILES_SHELL_VI_MODE': 'true', 'ZSHRC_DEBUG': 'false'}
    assert load(tmp_path, {**LINUX, 'flags': {'DOTFILES_SHELL_VI_MODE': False}}, FLAGS).flags['DOTFILES_SHELL_VI_MODE'] == 'false'


def test_overriding_a_flag_that_is_not_declared_is_refused(tmp_path: Path) -> None:
    """A renamed flag leaves an override that nothing reads, discovered when the feature is noticed missing."""
    assert 'SHELL_VIM_MODE, which no flags.yml declares' in refusal(tmp_path, {**LINUX, 'flags': {'SHELL_VIM_MODE': False}}, FLAGS)


def test_a_requirement_narrows_by_machine_and_by_any_coordinate_axis(tmp_path: Path) -> None:
    """As `virtualization: wsl`, WINDOWS_USER reaches an Arch-on-WSL box that `platform: wsl` would miss."""
    elsewhere = {'required': [{'name': 'WINDOWS_USER', 'machine': 'other-box'}]}
    on_wsl = {'required': [{'name': 'WINDOWS_USER', 'virtualization': 'wsl'}]}

    assert load(tmp_path, LINUX, elsewhere).requirements == ()
    assert load(tmp_path, {'machine': 'box', 'platform': 'wsl'}, on_wsl).requirements
    assert not load(tmp_path, LINUX, on_wsl).requirements


def test_a_required_file_is_told_apart_from_a_required_value(tmp_path: Path) -> None:
    declared = {'required': [{'name': 'WINDOWS_USER'}], 'required_files': [{'name': 'local.sh', 'path': '~/.local/shell/local.sh'}]}
    loaded = load(tmp_path, LINUX, declared)

    assert [entry.name for entry in loaded.required_values] == ['WINDOWS_USER']
    assert [entry.name for entry in loaded.required_files] == ['local.sh']
