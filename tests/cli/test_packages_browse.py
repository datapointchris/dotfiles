"""Browsing the declaration: `dotfiles packages list`, `show`, `search` and `stats`.

`$DOTFILES_DIR` names a checkout holding the fixture below, and `current` names the
platform where the answer turns on it. What a source or a noun narrows to is
`tests/matrix`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from spies import executable
from typer.testing import CliRunner

from dotfiles import declaration
from dotfiles.commands.render_declared_packages import NAME_CEILING
from dotfiles.commands.render_declared_packages import format_status
from dotfiles.commands.render_declared_packages import render_matching
from dotfiles.commands.render_declared_packages import render_shown
from dotfiles.declaration import InstallStatus
from dotfiles.declaration import Platform
from dotfiles.main import app
from dotfiles.vocabulary import ExitCode

DECLARED: dict[str, Any] = {
    'uv_indexes': {'own': 'https://index.example/simple/'},
    'system_packages': [
        {'name': 'ripgrep', 'description': 'a fast grep', 'tags': ['search'], 'apt': 'ripgrep', 'brew': 'rg', 'aur': 'ripgrep-bin'}
    ],
    'runtimes': {'python': {'description': 'the interpreter'}},
    'github_releases': [
        {'name': 'lazygit', 'description': 'a terminal ui for git', 'tags': ['git', 'tui']},
        {'name': 'lazydocker', 'description': 'a terminal ui for docker', 'tags': ['tui']},
    ],
    'go_tools': [
        {
            'name': 'task',
            'description': 'a task runner',
            'package': 'github.com/go-task/task/v3/cmd/task',
            'repo': 'https://github.com/go-task/task',
            'github_repo': 'go-task/task',
        }
    ],
    'npm_globals': {'language_servers': [{'name': 'pyright', 'description': 'a Python language server', 'tags': ['lsp']}]},
    'uv_tools': {'self_published': [{'name': 'refcheck', 'description': 'a link checker', 'index': 'own', 'repo': 'owner/refcheck'}]},
    'tmux_plugins': {'tpm': {'repo': 'https://github.com/tmux-plugins/tpm'}},
    'macos_casks': [{'name': 'obsidian', 'description': 'the cask'}],
    'flatpak_apps': [{'name': 'obsidian', 'description': 'the flatpak'}],
}
MISSPELT: dict[str, Any] = {
    'github_releases': [*DECLARED['github_releases'], 'half-typed'],
    'tmux_plugins': {**DECLARED['tmux_plugins'], 'catppuccin': 'https://github.com/catppuccin/tmux'},
    'uv_tools': {**DECLARED['uv_tools'], 'not_a_list': {'name': 'numpy'}},
    'npm_globals': [{'name': 'a grouped section spelled as a list'}],
    'runtimes': [{'name': 'a keyed section spelled as a list'}],
    'cargo_packages': {'bat': {'description': 'a list section spelled as a mapping'}},
    'shell_plugins': None,
}
"""Every way a section can be spelled wrong, as in a declaration that is still being fixed."""


@pytest.fixture
def checkout(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The `packages.yml` of a checkout that `$DOTFILES_DIR` names, on a box that has `task` alone."""
    packages = tmp_path / 'repo' / 'install' / 'packages.yml'
    packages.parent.mkdir(parents=True)
    packages.write_text(yaml.safe_dump(DECLARED, sort_keys=False))
    executable(home / '.local' / 'bin', 'task', '#!/bin/sh\n')
    # /Applications is the host's whatever HOME says, so a Mac with Obsidian would read it as installed
    monkeypatch.setattr(declaration, 'find_macos_app', lambda name: None)
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path / 'repo'))
    monkeypatch.setenv('NO_COLOR', '1')
    return packages


def leaf(*argv: str) -> str:
    ran = CliRunner().invoke(app, list(argv), catch_exceptions=False)
    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    return ran.stdout


def test_a_misspelt_section_costs_the_listing_and_the_counts_that_section_alone(checkout: Path) -> None:
    """Each verb reads the file as written, because a file being fixed is when someone wants to look at it."""
    whole = json.loads(leaf('packages', 'list', '--json'))
    counted = json.loads(leaf('packages', 'stats', '--json'))
    checkout.write_text(yaml.safe_dump({**DECLARED, **MISSPELT}, sort_keys=False))
    sound = json.loads(leaf('packages', 'list', '--json'))

    assert [(row['section'], row['name']) for row in whole] == [
        ('system_packages', 'ripgrep'),
        ('runtimes', 'python'),
        ('github_releases', 'lazygit'),
        ('github_releases', 'lazydocker'),
        ('go_tools', 'task'),
        ('npm_globals', 'pyright'),
        ('uv_tools', 'refcheck'),
        ('tmux_plugins', 'tpm'),
        ('macos_casks', 'obsidian'),
        ('flatpak_apps', 'obsidian'),
    ]
    assert whole[2] == {'name': 'lazygit', 'description': 'a terminal ui for git', 'section': 'github_releases', 'tags': ['git', 'tui']}
    assert sound == [row for row in whole if row['section'] not in {'npm_globals', 'runtimes'}]
    assert (counted['total'], counted['sections']['github_releases'], len(counted['sections'])) == (10, 2, 9)
    assert list(counted['tags'].items())[0] == ('tui', 2)
    assert json.loads(leaf('packages', 'stats', '--json'))['tags'] == {'tui': 2, 'search': 1, 'git': 1}
    printed = leaf('packages', 'stats').splitlines()
    assert {('tui', '2'), ('go_tools', '1')} <= {tuple(line.split()) for line in printed}


SHOWN: dict[str, tuple[Platform, dict[str, Any], dict[str, Any], str | None, list[str]]] = {
    'task': (
        Platform.LINUX,
        {},
        {'package': 'github.com/go-task/task/v3/cmd/task', 'repo': 'https://github.com/go-task/task', 'github_repo': 'go-task/task'},
        'installed',
        ['Description', 'Section', 'Tags', 'Go package', 'Repository', 'GitHub', 'Status'],
    ),
    'refcheck': (
        Platform.LINUX,
        {},
        {'index': 'own', 'index_url': 'https://index.example/simple/', 'repo': 'owner/refcheck'},
        'not-installed',
        ['Description', 'Section', 'Tags', 'Repository', 'Index', 'Index URL', 'Status'],
    ),
    'ripgrep': (
        Platform.UNKNOWN,
        {'aur': 'ripgrep-bin', 'apt': 'ripgrep', 'brew': 'rg'},
        {},
        'not-installed',
        ['Description', 'Section', 'Tags', '  apt', '  brew', '  aur', 'Status'],
    ),
    'tpm': (
        Platform.MACOS,
        {},
        {'repo': 'https://github.com/tmux-plugins/tpm'},
        'not-installed',
        ['Description', 'Section', 'Tags', 'Repository', 'Status'],
    ),
}


@pytest.mark.parametrize('name', SHOWN)
def test_a_shown_entry_prints_each_field_it_declares_with_every_value_in_one_column(checkout: Path, home: Path, name: str) -> None:
    current, platforms, metadata, installed, labels = SHOWN[name]

    found = declaration.shown(name, current=current)

    (document,) = (entry.as_dict() for entry in found)
    assert (document['platforms'], document['metadata'], document['installed']) == (platforms, metadata, installed)
    assert document['available']
    assert document['path'] == (str(home / '.local' / 'bin' / name) if installed == 'installed' else None)
    heading, _, block = render_shown(found).partition('━' * 40)
    assert heading.split()[-1] == name
    rows = [line.partition(':') for line in block.splitlines() if line.partition(':')[2]]
    assert [label for label, _, _ in rows] == labels
    assert len({len(label) + len(value) - len(value.lstrip()) for label, _, value in rows}) == 1
    assert all(value.strip() for _, _, value in rows)


@pytest.mark.parametrize(
    ('current', 'installable', 'other'),
    [(Platform.LINUX, 'flatpak_apps', 'macos_casks'), (Platform.MACOS, 'macos_casks', 'flatpak_apps')],
    ids=['linux', 'macos'],
)
def test_a_name_declared_twice_leads_with_the_one_this_platform_installs_and_claims_nothing_of_the_other(
    checkout: Path, current: Platform, installable: str, other: str
) -> None:
    found = declaration.shown('Obsidian', current=current)

    first, second = (entry.as_dict() for entry in found)
    assert (first['section'], first['available'], first['installed']) == (installable, True, 'not-installed')
    assert (second['section'], second['available'], second['installed']) == (other, False, None)
    assert render_shown(found).count('Status:') == 1
    matched = declaration.matching('obsidian', current=current)
    assert len([line for line in render_matching('obsidian', matched).splitlines() if line.strip()]) == 5


@pytest.mark.parametrize(
    ('query', 'names'),
    [('LAZY', ['lazygit', 'lazydocker']), ('python LANGUAGE', ['pyright']), ('lsp', ['pyright']), ('declared-by-nothing', [])],
    ids=['name', 'description', 'tag', 'nothing'],
)
def test_a_search_reads_names_descriptions_and_tags_in_any_case_and_says_so_where_none_match(
    checkout: Path, query: str, names: list[str]
) -> None:
    printed = leaf('packages', 'search', query).splitlines()

    assert [line.split()[0] for line in printed if line and not line.startswith(' ')][: len(names)] == names
    assert bool(names) or 'dotfiles packages list' in printed[0]


@pytest.mark.parametrize(
    ('argv', 'offered'),
    [
        (['packages', 'show', 'lazy'], ['lazygit', 'lazydocker']),
        (['packages', 'show', 'declared-by-nothing'], ['dotfiles packages list']),
        (['toolchains', 'show', 'declared-by-nothing'], ['python']),
    ],
    ids=['a-near-miss', 'nothing-like-it', 'inside-a-noun'],
)
def test_a_name_nothing_declares_is_a_usage_error_on_stderr_that_offers_what_is_there(
    checkout: Path, argv: list[str], offered: Sequence[str]
) -> None:
    ran = CliRunner().invoke(app, argv)

    assert (ran.exit_code, ran.stdout) == (ExitCode.USAGE, '')
    assert all(name in ran.stderr for name in offered)


def test_each_platform_installs_what_its_own_manager_and_exclusive_sections_carry(tmp_path: Path) -> None:
    marker = tmp_path / 'arch-release'
    unmarked = [declaration.platform_of(system, marker) for system in ('Darwin', 'Linux', 'FreeBSD')]
    marker.touch()

    assert unmarked == [Platform.MACOS, Platform.LINUX, Platform.UNKNOWN]
    assert declaration.platform_of('Linux', marker) is Platform.ARCH
    entries = [
        *({'section': 'system_packages', manager: 'ripgrep'} for manager in ('brew', 'pacman', 'aur', 'apt')),
        *({'section': section} for section in ('macos_casks', 'mas_apps', 'flatpak_apps', 'go_tools')),
    ]
    carried = {
        current: [
            next(reversed(entry.values())) if len(entry) == 1 else next(reversed(entry))
            for entry in entries
            if declaration.is_available_on_platform(entry, current)
        ]
        for current in Platform
    }
    assert carried == {
        Platform.MACOS: ['brew', 'macos_casks', 'mas_apps', 'go_tools'],
        Platform.ARCH: ['pacman', 'aur', 'flatpak_apps', 'go_tools'],
        Platform.LINUX: ['apt', 'flatpak_apps', 'go_tools'],
        Platform.UNKNOWN: ['apt', 'flatpak_apps', 'go_tools'],
    }


EVIDENCE: dict[str, tuple[str, dict[str, str], str, InstallStatus]] = {
    'a link it declares': ('github_releases', {'binary_link': '~/releases/tool'}, 'home/releases/tool', InstallStatus.INSTALLED),
    'a path it declares': (
        'shell_plugins',
        {'installed_path': '~/.local/shell/tool.sh'},
        'home/.local/shell/tool.sh',
        InstallStatus.INSTALLED,
    ),
    'a command on PATH': ('github_releases', {'binary_link': '~/absent'}, 'bin/tool', InstallStatus.INSTALLED),
    'a command named otherwise': ('github_releases', {'command': 'other'}, 'bin/other', InstallStatus.INSTALLED),
    'a uv tool with no script': ('uv_tools', {}, 'home/.local/share/uv/tools/tool/', InstallStatus.INSTALLED),
    'a git uv tool with no script': ('git_uv_tools', {}, 'home/.local/share/uv/tools/tool/', InstallStatus.INSTALLED),
    'an app bundle and no command': ('macos_casks', {}, 'home/Applications/Tool.app/', InstallStatus.APP_ONLY),
    'a path it declares, absent': ('shell_plugins', {'installed_path': '~/absent.sh'}, 'bin/tool', InstallStatus.NOT_INSTALLED),
    'nothing for a uv tool': ('uv_tools', {}, '', InstallStatus.NOT_INSTALLED),
    'nothing for a cask': ('macos_casks', {}, '', InstallStatus.NOT_INSTALLED),
}
"""Each section's evidence: the row, the one path on the box, and what that path proves.

A library's declared path that is absent answers without asking PATH, where a program of the same name proves nothing.
"""


@pytest.mark.parametrize(('section', 'fields', 'present', 'expected'), EVIDENCE.values(), ids=EVIDENCE.keys())
def test_a_package_is_installed_on_the_evidence_its_section_allows(
    tmp_path: Path,
    home: Path,
    fake_bin: Path,
    monkeypatch: pytest.MonkeyPatch,
    section: str,
    fields: dict[str, str],
    present: str,
    expected: InstallStatus,
) -> None:
    """An empty `$UV_TOOL_DIR` is unset to uv too. Read as a path, it would name the directory the caller stands in."""
    monkeypatch.setenv('UV_TOOL_DIR', '')
    found = tmp_path / present
    if present.endswith('/'):
        found.mkdir(parents=True)
    elif present:
        found.parent.mkdir(parents=True, exist_ok=True)
        executable(found.parent, found.name, '#!/bin/sh\n')

    status, path = declaration.check_installed({'name': 'tool', 'section': section, **fields}, Platform.MACOS)

    assert status is expected
    assert path == (str(found) if expected in (InstallStatus.INSTALLED, InstallStatus.APP_ONLY) else None)


def test_a_status_names_its_path_and_takes_a_color_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A package this platform cannot install gets no status at all, because one would claim that it is missing."""
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.setenv('NO_COLOR', '1')
    plain = [format_status(status, '/bin/tool') for status in InstallStatus]
    monkeypatch.delenv('NO_COLOR')
    lit = [format_status(status, '/bin/tool') for status in InstallStatus]

    assert [text is None or '/bin/tool' in text for text in plain] == [True, True, False, True]
    assert plain[-1] is None and lit[-1] is None
    colors = [str(shade).split(str(text)) for shade, text in zip(lit, plain, strict=True) if text]
    assert len({before for before, _ in colors}) == 3
    assert all(before and after for before, after in colors)


def test_a_listing_wraps_a_long_description_and_drops_it_under_the_name_where_no_column_is_left(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name, words = 'n' * (NAME_CEILING + 5), [f'word{index}' for index in range(12)]
    checkout.write_text(yaml.safe_dump({'go_tools': [{'name': name, 'description': ' '.join(words)}, {'name': 'bare'}]}))

    for columns, opens in ((60, f'{name} word0 '), (30, f'{name}\n')):
        monkeypatch.setenv('COLUMNS', str(columns))
        printed = leaf('packages', 'list')
        assert printed.startswith(opens)
        *described, bare = printed.splitlines()
        assert ' '.join(described).split() == [name, *words]
        assert {line.index('word') for line in described[1:]} == {NAME_CEILING + 1 if columns == 60 else 2}
        assert bare == 'bare'
    checkout.write_text('{}')
    assert leaf('packages', 'list').strip()
