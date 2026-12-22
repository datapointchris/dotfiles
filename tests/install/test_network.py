"""The connectivity measurement: what one machine is probed for, how each probe asks, and what a reader is left with.

`tests/matrix/test_report_bundle_network.py` holds the verb over it.
"""

from __future__ import annotations

import dataclasses as dc
import getpass
import socket
import subprocess
from pathlib import Path

import pytest
import spies
from resolved_profiles import desk
from resolved_profiles import resolved

from dotfiles import catalog
from dotfiles import coordinates
from dotfiles import network
from dotfiles import paths
from dotfiles import plan as planning
from dotfiles import resolve
from dotfiles.providers import toolchain
from dotfiles.providers.custom import Reach

WSL = desk('wsl')


def test_a_machine_is_probed_for_what_it_installs_and_nothing_else() -> None:
    """A NO has to name something this machine would have failed to get, or nobody can act on it."""
    probes = network.derive(WSL).probes
    declared = {item.entry.name for item in resolve.resolve(catalog.load(), WSL).items if item.entry is not None}
    declares_nothing = {probe.name for probe in network.derive(resolved('linux')).probes}

    assert {probe.name for probe in probes if probe.section in {'github_release', 'custom_installer'}} <= declared
    assert 'registry.npmjs.org' in {probe.name for probe in probes}
    assert declares_nothing == {'dotfiles', 'uv release', 'go.dev', 'rustup'}
    assert {probe.reach for probe in probes if probe.section == 'git_clone'} == {Reach.CLONE}


def test_the_runtime_urls_are_the_installers_own() -> None:
    """A second copy of a runtime's home could measure a URL no install uses."""
    targets = {probe.target for probe in network.derive(WSL).probes if probe.section == 'language_manager'}

    uv = toolchain.uv_archive_url(toolchain.pinned_uv(), coordinates.target_for(WSL.coordinates))
    assert targets == {uv, toolchain.GO_VERSION_URL, toolchain.RUSTUP_URL}


def test_a_source_nothing_can_be_asked_about_is_named_rather_than_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing row reads the same as a source that was asked and answered."""
    target = coordinates.target_for(WSL.coordinates)
    plan = resolve.resolve(catalog.load(), WSL)
    item, entry = next((item, item.entry) for item in plan.items if isinstance(item.entry, catalog.CustomInstaller))
    reaches_nothing = dc.replace(item, entry=dc.replace(entry, name='homegrown'))
    (tmp_path / '.pre-commit-config.yaml').write_text('repos: []\n')
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path))

    installers, installers_unprobed = network.custom_installer_probes(planning.Plan(WSL, (reaches_nothing,)), target)
    runtimes, runtimes_unprobed = network.runtime_probes(target)

    assert (installers, installers_unprobed) == ((), ('homegrown: installs from nothing on this platform',))
    assert {probe.name for probe in runtimes} == {'go.dev', 'rustup'}
    assert [reason.split(':')[0] for reason in runtimes_unprobed] == ['uv release']


ASKED = 'https://claude.ai/install.sh'
ELSEWHERE = 'https://downloads.claude.ai/bootstrap.sh?sig=SECRET'
CURL = f"""#!/bin/sh
case "$*" in *'{network.PROBE_AGENT}'*) ;; *) exit 22 ;; esac
case "$*" in
  *--head*) printf %s "$HEAD_LANDED"; exit "$HEAD_EXIT" ;;
  *'-r 0-0'*) printf %s "$RANGE_LANDED"; exit "$RANGE_EXIT" ;;
esac
exit 2
"""
"""curl against a host that refuses an unnamed agent, as crates.io does, and prints where `-L` ended whatever the exit."""


@pytest.mark.parametrize(
    ('head', 'ranged', 'reachable', 'landed'),
    [
        pytest.param((0, ASKED), (22, ''), True, '', id='answered where it was asked'),
        pytest.param((0, ELSEWHERE), (22, ''), True, 'downloads.claude.ai', id='answered by another host'),
        pytest.param((22, ASKED), (0, ELSEWHERE), True, 'downloads.claude.ai', id='refuses HEAD'),
        pytest.param((22, ASKED), (22, ELSEWHERE), False, 'downloads.claude.ai', id='refused by another host'),
    ],
)
def test_a_download_probe_names_the_host_that_answered_or_refused(
    head: tuple[int, str], ranged: tuple[int, str], reachable: bool, landed: str, fake_bin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host alone, because the whole URL carries a signed query, and a firewall is built from the host that refused."""
    spies.executable(fake_bin, 'curl', CURL)
    for name, (exit_code, ended) in {'HEAD': head, 'RANGE': ranged}.items():
        monkeypatch.setenv(f'{name}_EXIT', str(exit_code))
        monkeypatch.setenv(f'{name}_LANDED', ended)

    measured = network.measure(network.Probe('custom_installer', 'claude-code', ASKED))

    assert (measured.reachable, measured.landed) == (reachable, landed)


def test_a_clone_is_probed_over_git_with_no_prompt_and_claims_no_landing(fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A firewall can serve github.com and block the git transport, so a GET of the page proves nothing.

    `as_shell` is the same request for a container to replay.
    """
    monkeypatch.delenv('GIT_TERMINAL_PROMPT', raising=False)
    spies.executable(fake_bin, 'curl', '#!/bin/sh\nexit 22\n')
    spies.executable(fake_bin, 'git', '#!/bin/sh\n[ "$1:$GIT_TERMINAL_PROMPT" = ls-remote:0 ] && echo https://elsewhere.example/HEAD\n')
    probe = network.Probe('git_clone', 'forgit', 'https://github.com/wfxr/forgit.git', Reach.CLONE)

    measured = network.measure(probe)

    assert (measured.reachable, measured.landed) == (True, '')
    assert subprocess.run(['sh', '-c', probe.as_shell()], capture_output=True, check=False).returncode == 0


def test_the_results_file_keeps_its_columns_and_names_the_machine_but_no_host_or_account() -> None:
    """Two runs weeks apart are compared by these columns, and the file may be shared.

    REACH is recorded because a section cannot answer it: a custom installer clones or
    downloads. The LANDED field is written only on a row that ended on another host.
    """
    cloned = network.Probe('custom_installer', 'theme', 'https://github.com/datapointchris/theme.git', Reach.CLONE)
    moved = network.Probe('language_manager', 'uv installer', 'https://astral.sh/uv/install.sh')
    blocked = network.Probe('registry', 'crates.io', 'https://crates.io/api/v1/crates/bat')
    verdicts = (
        network.ProbeResult(cloned, True),
        network.ProbeResult(moved, True, 'releases.astral.sh'),
        network.ProbeResult(blocked, False),
    )

    written = network.render(WSL, network.Measurement(verdicts, ('awscli: nothing to ask',)), when='w', system='s')

    rows = [[cell.strip() for cell in line.split('|')] for line in written.splitlines() if line.startswith(('YES', 'NO'))]
    assert rows == [
        ['YES', 'custom_installer', 'theme', cloned.target, 'clone'],
        ['YES', 'language_manager', 'uv installer', moved.target, 'download', 'releases.astral.sh'],
        ['NO', 'registry', 'crates.io', blocked.target, 'download'],
    ]
    assert 'Summary: 2 reachable, 1 blocked' in written
    assert 'awscli: nothing to ask' in written
    assert f'Machine: {WSL.name}' in written
    assert socket.gethostname() not in written
    assert getpass.getuser() not in written


def test_no_measurement_is_committed_to_this_repo() -> None:
    """A rendered measurement is one machine's answer on one day, and committed it reads as a fact about the repo.

    `--output` has no default for the same reason. Asserted on the tree, because the file
    that reappears is the one somebody wrote with `-o` while debugging.
    """
    tracked = subprocess.run(
        ['git', '-C', str(paths.repo_root()), 'ls-files', '-z', '*.txt'], capture_output=True, text=True, check=True
    ).stdout.split('\0')

    found = [name for name in tracked if name and network.RESULTS_HEADER in (paths.repo_root() / name).read_text(errors='ignore')]

    assert not found, f'a connectivity measurement is committed: {found}'
