"""`profile init` and `profile show`, held to the schema the repo publishes.

Every manifest that becomes a box's profile is converted through the real CLI and
checked against the committed `schemas/profile.schema.json`, because a profile
the loader writes and the schema refuses fails on the machine that reads it next.
"""

from __future__ import annotations

import dataclasses as dc
import json
from pathlib import Path

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from dotfiles import catalog
from dotfiles import coordinates as axes
from dotfiles import profile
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


def test_archlinux_names_the_rows_its_switches_gated(written: Path) -> None:
    ran = runner.invoke(app, ['profile', 'init', '--from-manifest', str(MANIFESTS / 'archlinux-personal-workstation.yml')])
    assert ran.exit_code == ExitCode.CONVERGED, ran.output

    declared = profile.load()
    assert declared.user_timers == ('exemplar-pull', 'indy-index', 'worker-health')
    assert declared.systemd_units == ('fleet-desk-runner.service',)
    assert declared.user_services == ('doit-next-task-nudge',)
    assert declared.tool_sets == ('personal-desk',)
    assert (declared.system_packages, declared.flatpak_apps) == (True, True)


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
        virtualization=profile.Virtualization.NONE,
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


def test_every_catalog_section_a_box_names_rows_in_has_a_profile_key() -> None:
    keys = {field.name for field in dc.fields(profile.Profile)}
    assert set(catalog.ALL_SECTIONS) - profile.UNNAMED_SECTIONS <= keys
