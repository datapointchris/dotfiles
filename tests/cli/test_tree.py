"""What the CLI refuses before it touches a machine, and the two answers it gives about itself."""

from __future__ import annotations

from pathlib import Path

import pytest
from matrix.harness import unwrapped
from typer.testing import CliRunner

import dotfiles
from dotfiles.commands import profile
from dotfiles.main import app
from dotfiles.plan import Precondition
from dotfiles.vocabulary import ExitCode


@pytest.mark.parametrize(
    ('argv', 'named'),
    [
        (['profile', 'show', '--profile', 'no-such-profile.yml'], 'no-such-profile.yml'),
        (['bundle', 'create', '--profile', 'no-such-profile.yml', '--arch', 'x86_64'], 'no-such-profile.yml'),
        (['profile', 'init', '--machine', 'a-box', '--platform', 'solaris'], 'solaris'),
        (['profile', 'init', '--platform', 'archlinux'], '--machine'),
        (['profile', 'init', '--machine', 'a-box'], '--from-manifest'),
        (['profile', 'init', '--from-manifest', '-', '--platform', 'archlinux'], '--from-manifest'),
        (['profile', 'init', '--from-manifest', 'no-such.yml'], 'no-such.yml'),
        (['logs', 'list', '--limit=-1'], '--limit'),
        (['check', '--skip', 'sytem'], 'sytem'),
        (['plan', '--skip', 'plugins/tmux'], 'plugins/tmux'),
        (['plan', '--skip', 'plugins/'], 'plugins/'),
        (['apply', '--skip', 'no-such-resource'], 'no-such-resource'),
        (['check', '-v', '-q'], '--quiet'),
        (['packages', 'apply', '-v', '-q'], '--quiet'),
    ],
)
def test_a_mistyped_command_is_named_before_a_machine_is_needed(argv: list[str], named: str, home: Path) -> None:
    """On a box with no profile, which exits 2 as well. A typo reported as "no profile"
    sends the caller to write one, so the refusal has to name what was typed wrong."""
    refused = CliRunner().invoke(app, argv)

    assert refused.exit_code == ExitCode.USAGE
    assert named in unwrapped(refused.stderr)
    assert not (home / '.config').exists()


@pytest.mark.parametrize(
    ('cargo_packages', 'exits', 'named'),
    [('[ghost-tool]', ExitCode.ISSUE, 'ghost-tool'), ('[bat]', ExitCode.USAGE, 'no-such-entry')],
    ids=['an-error', 'a-warning-alone'],
)
def test_an_apply_stops_at_an_error_in_the_declaration_and_not_at_a_warning(
    cargo_packages: str, exits: ExitCode, named: str, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warning is a crate that names its repo and no asset, which still installs the slow way.

    The entry that nothing declares ends the second run at the refusal after the gate, with nothing applied.
    """
    install = tmp_path / 'repo' / 'install'
    install.mkdir(parents=True)
    (install / 'packages.yml').write_text('cargo_packages:\n  - {name: bat, github_repo: sharkdp/bat}\n')
    declared = tmp_path / 'profile.yml'
    declared.write_text(f'schema_version: 1\nmachine: a-box\nplatform: archlinux\ncargo_packages: {cargo_packages}\n')
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path / 'repo'))

    ran = CliRunner().invoke(app, ['apply', '--profile', str(declared), '--entry', 'no-such-entry'])

    assert ran.exit_code == exits, ran.stderr
    assert named in unwrapped(ran.stderr)


def test_version_is_the_installed_distribution() -> None:
    ran = CliRunner().invoke(app, ['--version'])

    assert ran.exit_code == ExitCode.CONVERGED
    assert ran.stdout.startswith(f'dotfiles {dotfiles.__version__}')


def test_a_precondition_is_annotated_on_the_row_it_belongs_to() -> None:
    """The bracket is escaped, because Rich reads `[amd_gpu]` as a style tag and prints nothing for it."""
    assert profile.precondition_note(Precondition.AMD_GPU) == r'  \[amd_gpu]'
    assert profile.precondition_note(Precondition.NONE) == ''
