"""`profile init` and `profile show`, held to the schema the repo publishes.

Every manifest that becomes a box's profile is converted through the real CLI and
checked against the committed `schemas/profile.schema.json`, because a profile
the loader writes and the schema refuses fails on the machine that reads it next.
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
MANIFESTS = REPO / 'install' / 'manifests'

KEPT = (
    'archlinux-personal-workstation',
    'macos-personal-workstation',
    'wsl-work-workstation',
    'windows-work-workstation',
    'fleet-run-image',
    'fleet-clis-pod',
)
"""The manifests that become profiles. `linux-lxc-server` leaves with the servers."""

runner = CliRunner()


@pytest.fixture
def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where `init` writes and `show` reads, in a scratch `$XDG_CONFIG_HOME`."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    return profile.default_path()


def test_the_committed_schema_is_what_the_dataclass_derives() -> None:
    assert SCHEMA_FILE.read_text() == profile.schema_text(), 'schemas/profile.schema.json is stale: run `task schemas:write`'


@pytest.mark.parametrize('name', KEPT)
def test_each_manifest_converts_to_a_profile_the_schema_validates(name: str, written: Path, tmp_path: Path) -> None:
    overlay = str(tmp_path / 'overlay')
    ran = runner.invoke(app, ['profile', 'init', '--from-manifest', str(MANIFESTS / f'{name}.yml'), '--overlay', overlay])
    assert ran.exit_code == ExitCode.CONVERGED, ran.output

    on_disk = yaml.safe_load(written.read_text())
    jsonschema.validate(on_disk, SCHEMA)
    assert on_disk['machine'] == name
    assert on_disk['overlays'] == [overlay]

    shown = runner.invoke(app, ['profile', 'show', '--json'])
    assert shown.exit_code == ExitCode.CONVERGED, shown.output
    assert json.loads(shown.stdout) == on_disk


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

    declared = profile.load()
    assert declared.user_services == profile_from_manifest.SWITCHED_ROWS['desk_nudge']['user_services']
    assert declared.systemd_units == ()
    assert (declared.flatpak_apps, declared.system_packages) == (True, True)
    assert declared.tool_sets == ('interactive-shell', 'fleet-member')
    lines = written.read_text().splitlines()
    assert lines[lines.index('# Nudges at the interval.') + 1].startswith('user_services:')


def test_a_manifest_with_fleet_trust_converts_only_naming_an_overlay(written: Path) -> None:
    ran = runner.invoke(app, ['profile', 'init', '--from-manifest', '-'], input=SWITCHED_MANIFEST)
    assert ran.exit_code == ExitCode.ISSUE, ran.output
    assert '--overlay' in ran.output
    assert not written.exists()


def test_a_key_appended_to_a_blank_profile_reads_back(written: Path) -> None:
    runner.invoke(app, ['profile', 'init', '--machine', 'my-laptop', '--platform', 'archlinux'])
    with written.open('a') as file:
        file.write('tool_sets: [personal-desk]\n')
    assert profile.load().tool_sets == ('personal-desk',)


def test_a_manifest_on_stdin_converts_as_its_file_does(written: Path, tmp_path: Path) -> None:
    """The step a box switches by pipes a manifest out of git history, so no file name supplies the machine."""
    manifest = MANIFESTS / 'windows-work-workstation.yml'
    runner.invoke(app, ['profile', 'init', '--from-manifest', str(manifest), '--profile', str(tmp_path / 'from-file.yml')])

    piped = runner.invoke(app, ['profile', 'init', '--from-manifest', '-'], input=manifest.read_text())

    assert piped.exit_code == ExitCode.CONVERGED, piped.output
    assert profile.load() == profile.load(tmp_path / 'from-file.yml')
    assert profile.load().platform == profile.PlatformAxes(
        package_manager=axes.PackageManager.WINGET,
        os_family=axes.OSFamily.WINDOWS,
        display_stack=axes.DisplayStack.NONE,
        virtualization=axes.Virtualization.NONE,
    )


def test_init_replaces_a_profile_only_with_force(written: Path) -> None:
    first = runner.invoke(app, ['profile', 'init', '--machine', 'first-box', '--platform', 'archlinux'])
    again = runner.invoke(app, ['profile', 'init', '--machine', 'second-box', '--platform', 'archlinux'])
    assert (first.exit_code, again.exit_code) == (ExitCode.CONVERGED, ExitCode.USAGE)
    assert profile.load().machine == 'first-box'

    forced = runner.invoke(app, ['profile', 'init', '--machine', 'second-box', '--platform', 'archlinux', '--force'])
    assert forced.exit_code == ExitCode.CONVERGED, forced.output
    assert profile.load().machine == 'second-box'


VALID = {'schema_version': 1, 'machine': 'a-box', 'platform': 'archlinux'}

REFUSED = {
    'an unknown key': {**VALID, 'auth': ['gh']},
    'a missing machine': {'schema_version': 1, 'platform': 'archlinux'},
    'another format version': {**VALID, 'schema_version': 2},
    'a platform no bundle names': {**VALID, 'platform': 'solaris'},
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


def test_a_bundle_and_its_four_axes_written_out_select_the_same_directories() -> None:
    bundle = profile.from_mapping({**VALID, 'platform': 'macos'}, 'a test document')
    axes = {'package_manager': 'brew', 'os_family': 'darwin', 'display_stack': 'aqua', 'virtualization': 'none'}
    assert bundle.coordinates == profile.from_mapping({**VALID, 'platform': axes}, 'a test document').coordinates


def test_a_profile_round_trips_through_its_file(tmp_path: Path) -> None:
    written = profile.from_mapping(
        {
            **VALID,
            'platform': {'package_manager': 'apt', 'os_family': 'linux', 'display_stack': 'none', 'virtualization': 'wsl'},
            'overlays': ['~/.config/dotfiles/local-overlay'],
            'github_releases': ['fzf', {'name': 'lazygit', 'max_version': '0.63.0'}],
            'flags': {'SHELL_VI_MODE': False},
            'check_schedule': False,
        },
        'a test document',
    )
    profile.write(written, tmp_path / 'profile.yml')

    jsonschema.validate(catalog.parse_yaml((tmp_path / 'profile.yml').read_text()), SCHEMA)
    assert profile.load(tmp_path / 'profile.yml') == written


PROFILE_HINT_OF_SPELLING = {
    machine.Spelling.NAMES: tuple[str | profile.PinnedRow, ...],
    machine.Spelling.GATE: bool | None,
    machine.Spelling.TIER: bool | None,
}


def test_each_catalog_section_takes_the_profile_key_its_spelling_reads() -> None:
    hints = typing.get_type_hints(profile.Profile)
    for section, (spelling, _) in machine.SUBSCRIPTIONS.items():
        if spelling in PROFILE_HINT_OF_SPELLING:
            assert hints.get(section) == PROFILE_HINT_OF_SPELLING[spelling], section
        else:
            assert section in profile.UNNAMED_SECTIONS and section not in hints, section
    assert tuple(field.name for field in dc.fields(profile.PinnedRow)) == ('name', *catalog.CONSTRAINTS)
