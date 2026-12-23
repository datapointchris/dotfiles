"""A box still set up by a manifest switches to a profile by running the step that the refusal prints.

The fixture repo has two commits. The first holds a manifest, that box's own
`config.toml` and its required-file rows. The second removes them, as base did.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from dotfiles import local_overlay
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles.main import app
from dotfiles.vocabulary import ExitCode

MANIFEST = 'machine: work-box\nplatform: wsl\nsystem_packages: workstation\nprofiles: [shell]\n'
BOX_CONFIG = '[remote]\nroot = "/srv/shared/dotfiles"\n\n[network]\nblocked = ["proxy.golang.org"]\n'
HOOK_SECRET_ROW = {
    'name': 'remote-hook-secret',
    'path': '~/.local/state/dotfiles/remote-hook-secret',
    'network_trust': 'nonfleet',
    'backed_up': False,
    'restore': "carried from the store that holds the hook's secret, never from a backup; pipe it to: dotfiles remote hook-secret set",
}
FLAGS = {
    'required_files': [
        {'name': 'local.sh', 'path': '~/.local/shell/local.sh', 'network_trust': 'nonfleet', 'restore': 'safekeep'},
        HOOK_SECRET_ROW,
        {
            'name': 'safekeep config',
            'path': '~/.config/safekeep/',
            'network_trust': 'nonfleet',
            'restore': 'write it with `safekeep config init`, then `dotfiles machines requirements --safekeep`',
        },
        {'name': 'profile', 'path': '~/.config/dotfiles/profile.yml', 'restore': 'safekeep'},
    ]
}


def git(repo: Path, *argv: str) -> str:
    identity = ('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'core.hooksPath=/dev/null')
    return subprocess.run(['git', *identity, '-C', str(repo), *argv], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / 'repo'
    files = {
        'install/manifests/work-box.yml': MANIFEST,
        f'{local_overlay.TRUST_VARIANT}/.config/dotfiles/config.toml': BOX_CONFIG,
        'install/flags.yml': yaml.safe_dump(FLAGS),
        'install/packages.yml': '{}',
        'install/tool-sets/interactive-shell.yml': '{}',
    }
    for relative, text in files.items():
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text(text)
    git(repo.parent, 'init', '-q', str(repo))
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'a manifest box')
    git(repo, 'rm', '-rq', 'install/manifests', 'configs/trust')
    git(repo, 'commit', '-qm', 'profiles replace manifests')
    return repo


def test_the_printed_step_writes_the_profile_and_the_box_s_own_overlay(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    (home / '.env').write_text('export MACHINE=work-box\n')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / '.config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(home / '.local/state'))
    monkeypatch.setenv('DOTFILES_DIR', str(repo))
    monkeypatch.setenv('COLUMNS', '400')  # Rich breaks a long temp path across lines at 80
    runner = CliRunner()

    refused = runner.invoke(app, ['plan'])
    assert refused.exit_code == ExitCode.USAGE, refused.output
    printed = re.search(r'(git -C \S+ show \S+) \| (dotfiles profile init [^.]+)\.', ' '.join(refused.output.split()))
    assert printed is not None, refused.output

    from_the_wrong_commit = runner.invoke(app, [*shlex.split(printed.group(2))[1:-1], 'HEAD'], input=MANIFEST)
    assert from_the_wrong_commit.exit_code == ExitCode.USAGE, from_the_wrong_commit.output
    assert not local_overlay.default_path().exists()

    manifest = subprocess.run(shlex.split(printed.group(1)), check=True, capture_output=True, text=True).stdout
    written = runner.invoke(app, shlex.split(printed.group(2))[1:], input=manifest)
    assert written.exit_code == ExitCode.CONVERGED, written.output

    overlay = local_overlay.default_path()
    config = (overlay / 'configs/common/.config/dotfiles/config.toml').read_text()
    assert config == f'[network]\nblocked = ["proxy.golang.org"]\n\n{local_overlay.SERVICE_NEEDED}'
    rows = yaml.safe_load((overlay / 'install/flags.yml').read_text())['required_files']
    assert [row['name'] for row in rows] == ['local.sh', 'bundle-service-secret', 'safekeep config', local_overlay.OWN_ROW_NAME]
    assert rows[1]['path'] == '~/.local/state/dotfiles/bundle-service-secret'
    assert rows[1]['restore'].endswith('pipe it to: dotfiles bundle secret set')
    assert rows[1]['backed_up'] is False
    assert all('network_trust' not in row for row in rows)
    assert 'dotfiles profile requirements --safekeep' in rows[2]['restore']
    assert Path(rows[-1]['path']).expanduser() == overlay
    declared = profiles.load()
    assert (declared.machine, declared.tool_sets) == ('work-box', ('interactive-shell',))
    assert any(Path(given).expanduser() == overlay for given in declared.overlays)

    (home / '.env').write_text('')
    backed_up = runner.invoke(app, ['profile', 'requirements', '--safekeep'])
    assert f'path = "{paths.under_home(overlay)}/"' in backed_up.output, backed_up.output
