"""The one write deployment makes into `$HOME` that this repo does not own.

Every other path the deploy touches is a symlink the manager can recreate from
the checkout. `~/.config/git/config` is the exception — a real file, deliberately
not in the repo — which is why the rule that it must never be written *through* a
link is worth pinning rather than leaving to the next reader to rediscover.

Git picks that path for `git config --global` only while `~/.gitconfig` is absent,
so retiring the latter is part of the same contract. `tests/matrix/test_symlinks.py`
holds the plain file, and a link is held here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dotfiles import deploy

IDENTITY = '[user]\n\temail = someone@example.com\n'


@pytest.fixture(autouse=True)
def account(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The home these tests deploy into, with git on PATH, because the deploy asks git for the identity."""
    monkeypatch.setenv('PATH', '/usr/bin:/bin', prepend=':')
    return home


def test_a_linked_entry_point_is_replaced_rather_than_written_through(account: Path, tmp_path: Path) -> None:
    """`git config --global` follows a link when it writes. With one there, the first
    person to follow git's own "Please tell me who you are" hint commits an identity
    into the repo."""
    entry, shared = deploy.git_config_entry(), tmp_path / 'common.gitconfig'
    shared.write_text('# shared\n')
    entry.parent.mkdir(parents=True)
    entry.symlink_to(shared)

    deploy.ensure_git_config_entry()

    assert not entry.is_symlink()
    assert (entry.read_text(), shared.read_text()) == (deploy.GIT_CONFIG_STUB, '# shared\n')


def test_an_existing_entry_point_is_left_alone(account: Path) -> None:
    """The stub carries no [user], so overwriting one would drop an identity."""
    deploy.git_config_entry().parent.mkdir(parents=True)
    deploy.git_config_entry().write_text(IDENTITY)

    deploy.ensure_git_config_entry()

    assert deploy.git_config_entry().read_text() == IDENTITY


@pytest.mark.parametrize('held', [None, IDENTITY], ids=['dangling', 'an identity behind it'])
def test_a_home_gitconfig_link_is_removed_only_where_no_identity_is_behind_it(held: str | None, account: Path, tmp_path: Path) -> None:
    """A dangling link reads as absent and is still the path git writes through. One onto a
    private file is as irreplaceable as an address written into it."""
    behind = tmp_path / 'private.gitconfig'
    if held:
        behind.write_text(held)
    deploy.home_gitconfig().symlink_to(behind)

    deploy.ensure_git_config_entry()

    assert deploy.home_gitconfig().is_symlink() is bool(held)
