"""`profile init` and `profile show`, held to the schema the repo publishes.

A converted profile is checked against the committed `schemas/profile.schema.json`,
because a profile the loader writes and the schema refuses fails on the machine
that reads it next.
"""

from __future__ import annotations

import dataclasses as dc
import json
import typing
from pathlib import Path

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from dotfiles import catalog
from dotfiles import coordinates as axes
from dotfiles import machine
from dotfiles import profile
from dotfiles import profile_from_manifest
from dotfiles.main import app
from dotfiles.vocabulary import ExitCode

REPO = Path(__file__).resolve().parents[2]
SCHEMA_FILE = REPO / 'schemas' / 'profile.schema.json'
SCHEMA = json.loads(SCHEMA_FILE.read_text())
runner = CliRunner()


@pytest.fixture
def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where `init` writes and `show` reads, in a scratch `$XDG_CONFIG_HOME`."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    return profile.default_path()


def test_the_committed_schema_is_what_the_dataclass_derives() -> None:
    assert SCHEMA_FILE.read_text() == profile.schema_text(), 'schemas/profile.schema.json is stale: run `task schemas:write`'


SWITCHED_MANIFEST = """\
machine: m
platform: archlinux
system_packages: workstation
flatpak: true
profiles: [shell, fleet-shell, fleet-member]

# Nudges at the interval.
desk_nudge: true
desk_runner: false
"""


def test_a_manifest_s_switches_become_rows_and_its_tool_sets_take_new_names(written: Path, tmp_path: Path) -> None:
    overlay = str(tmp_path / 'overlay')
    ran = runner.invoke(app, ['profile', 'init', '--from-manifest', '-', '--overlay', overlay], input=SWITCHED_MANIFEST)
    assert ran.exit_code == ExitCode.CONVERGED, ran.output

    on_disk = yaml.safe_load(written.read_text())
    jsonschema.validate(on_disk, SCHEMA)
    assert (on_disk['machine'], on_disk['overlays']) == ('m', [overlay])

    declared = profile.load()
    assert declared.user_services == profile_from_manifest.SWITCHED_ROWS['desk_nudge']['user_services']
    assert declared.systemd_units == ()
    assert (declared.flatpak_apps, declared.system_packages) == (True, True)
    assert declared.tool_sets == ('interactive-shell', 'fleet-member')
    lines = written.read_text().splitlines()
    assert lines[lines.index('# Nudges at the interval.') + 1].startswith('user_services:')


UNCARRIED_MANIFEST = """\
machine: m
platform: archlinux
coordinates: {package_manager: pacman}
system_packages: core
desk_nudge: sometimes
colour_scheme: dark
"""


def test_a_manifest_that_no_profile_can_carry_is_refused_with_every_reason(written: Path) -> None:
    ran = runner.invoke(app, ['profile', 'init', '--from-manifest', '-', '--machine', 'another-box'], input=UNCARRIED_MANIFEST)

    assert ran.exit_code == ExitCode.ISSUE, ran.output
    for named in ('another-box', 'coordinates', 'core', 'desk_nudge', 'colour_scheme'):
        assert named in ran.output

    trusted = runner.invoke(app, ['profile', 'init', '--from-manifest', '-'], input=SWITCHED_MANIFEST)
    assert trusted.exit_code == ExitCode.ISSUE, trusted.output
    assert '--overlay' in trusted.output
    assert not written.exists()


WRITTEN_OUT_MANIFEST = """\
machine: windows-box
coordinates:
  package_manager: winget
  os_family: windows
  display_stack: none
  host: native
  network_trust: nonfleet
  capacity: workstation
"""


def test_a_manifest_s_written_out_coordinates_become_the_four_axes(written: Path) -> None:
    piped = runner.invoke(app, ['profile', 'init', '--from-manifest', '-'], input=WRITTEN_OUT_MANIFEST)

    assert piped.exit_code == ExitCode.CONVERGED, piped.output
    assert profile.load().platform == profile.PlatformAxes(
        package_manager=axes.PackageManager.WINGET,
        os_family=axes.OSFamily.WINDOWS,
        display_stack=axes.DisplayStack.NONE,
        virtualization=axes.Virtualization.NONE,
    )


def test_init_replaces_a_profile_only_with_force_and_writes_only_the_keys_it_was_given(written: Path) -> None:
    first = runner.invoke(app, ['profile', 'init', '--machine', 'first-box', '--platform', 'archlinux'])
    again = runner.invoke(app, ['profile', 'init', '--machine', 'second-box', '--platform', 'archlinux'])
    assert (first.exit_code, again.exit_code) == (ExitCode.CONVERGED, ExitCode.USAGE)
    assert profile.load().machine == 'first-box'

    forced = runner.invoke(app, ['profile', 'init', '--machine', 'second-box', '--platform', 'archlinux', '--force'])
    assert forced.exit_code == ExitCode.CONVERGED, forced.output
    with written.open('a') as file:
        file.write('tool_sets: [personal-desk]\n')
    assert (profile.load().machine, profile.load().tool_sets) == ('second-box', ('personal-desk',))


@pytest.mark.parametrize('inside_a_file', [False, True], ids=['a-directory-in-the-way', 'a-parent-that-is-a-file'])
def test_a_profile_that_cannot_be_written_is_refused_and_leaves_nothing_behind(tmp_path: Path, inside_a_file: bool) -> None:
    target = tmp_path / 'held' / 'profile.yml'
    if inside_a_file:
        target.parent.write_text('')
    else:
        target.mkdir(parents=True)

    with pytest.raises(profile.ProfileError):
        profile.write(profile.from_mapping(VALID, 'a test document'), target, force=True)

    assert [path for path in tmp_path.rglob('*') if path not in {target, target.parent}] == []


VALID = {'schema_version': 1, 'machine': 'a-box', 'platform': 'archlinux'}

REFUSED = {
    'an unknown key': {**VALID, 'auth': ['gh']},
    'a missing machine': {'schema_version': 1, 'platform': 'archlinux'},
    'another format version': {**VALID, 'schema_version': 2},
    'a true that stands for a number': {**VALID, 'schema_version': True},
    'a key with no value': {**VALID, 'overlays': None},
    'an axis value that no axis has': {
        **VALID,
        'platform': {'package_manager': 'apt', 'os_family': 'linux', 'display_stack': 'beos', 'virtualization': 'none'},
    },
    'a list written as one name': {**VALID, 'go_tools': 'task'},
    'a mapping written as a list': {**VALID, 'flags': ['DOTFILES_SHELL_VI_MODE']},
    'an axis with a retired name': {
        **VALID,
        'platform': {'package_manager': 'apt', 'os_family': 'linux', 'display_stack': 'none', 'host': 'wsl'},
    },
    'a relative overlay': {**VALID, 'overlays': ['code/overlay']},
    'a name listed twice': {**VALID, 'go_tools': ['bbkt', 'bbkt']},
    'an unquoted version': {**VALID, 'github_releases': [{'name': 'lazygit', 'max_version': 0.63}]},
    'a machine with a slash': {**VALID, 'machine': 'requests/a-box'},
    'a switch written as a word': {**VALID, 'system_packages': 'workstation'},
}


@pytest.mark.parametrize('document', REFUSED.values(), ids=REFUSED.keys())
def test_the_loader_refuses_what_the_schema_refuses(document: dict[str, object]) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(document, SCHEMA)
    with pytest.raises(profile.ProfileError):
        profile.from_mapping(document, 'a test document')


def test_a_profile_reads_back_as_it_was_written_and_a_file_holding_none_is_refused(tmp_path: Path) -> None:
    written = profile.from_mapping(
        {
            **VALID,
            'platform': {'package_manager': 'apt', 'os_family': 'linux', 'display_stack': 'none', 'virtualization': 'wsl'},
            'overlays': ['~/.config/dotfiles/local-overlay'],
            'github_releases': ['fzf', {'name': 'lazygit', 'max_version': '0.63.0'}],
            'flags': {'DOTFILES_SHELL_VI_MODE': False},
            'check_schedule': False,
        },
        'a test document',
    )
    path = profile.write(written, tmp_path / 'profile.yml')

    jsonschema.validate(catalog.parse_yaml(path.read_text()), SCHEMA)
    assert profile.load(path) == written

    for unreadable in (b'machine: [', b'machine: \xff'):
        path.write_bytes(unreadable)
        with pytest.raises(profile.ProfileError):
            profile.load(path)
    path.unlink()
    with pytest.raises(profile.NoProfile):
        profile.load(path)


PROFILE_HINT_OF_SPELLING = {
    machine.Spelling.NAMES: tuple[str | profile.PinnedRow, ...],
    machine.Spelling.GATE: bool | None,
}


def test_each_catalog_section_takes_the_profile_key_its_spelling_reads() -> None:
    hints = typing.get_type_hints(profile.Profile)
    for section, spelling in machine.SUBSCRIPTIONS.items():
        if spelling in PROFILE_HINT_OF_SPELLING:
            assert hints.get(section) == PROFILE_HINT_OF_SPELLING[spelling], section
        elif section in machine.OPT_IN_SECTIONS:
            assert hints.get(section) == tuple[str, ...] and section not in profile.UNNAMED_SECTIONS, section
        else:
            assert section in profile.UNNAMED_SECTIONS and section not in hints, section
    assert tuple(field.name for field in dc.fields(profile.PinnedRow)) == ('name', *catalog.CONSTRAINTS)
