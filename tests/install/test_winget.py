"""The winget declaration, and the half of the install that is filesystem.

Nothing here reaches Windows. `winget` is an executable the test put on PATH, which leaves a
package where winget would. The copy out of that directory is the step winget does not do, and
therefore the step that decides whether a row installed at all.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles import providers
from dotfiles.providers import Kind
from dotfiles.providers import winget


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The winget directory of an offline bundle, present and empty."""
    root = tmp_path / 'staged'
    bundle = root / 'dotfiles-offline-v20260814T190203Z-box-linux-x86_64'
    (bundle / winget.BUNDLE_BINARIES).mkdir(parents=True)
    (bundle / providers.MANIFEST).write_text('')
    monkeypatch.setenv('DOTFILES_BUNDLE', str(root))
    return bundle / winget.BUNDLE_BINARIES


@pytest.fixture(scope='module')
def tools() -> dict[str, catalog.WingetPackage]:
    section = catalog.load().section(catalog.WingetPackage.section)
    return {entry.name: entry for entry in section if isinstance(entry, catalog.WingetPackage)}


def test_every_row_can_be_staged_and_no_two_claim_one_binary(tools: dict[str, catalog.WingetPackage]) -> None:
    """A typo here is a broken bundle rather than an error, noticed on the machine that cannot
    reach GitHub to fix it. The bundler unpacks a zip and copies an exe, and knows no third
    shape. A stray `{tag}` would reach a download URL literally."""
    assert len({tool.filename for tool in tools.values()}) == len({tool.winget for tool in tools.values()}) == len(tools)
    for tool in tools.values():
        assert '/' in tool.repo and '.' in tool.winget, tool.name
        assert tool.asset.endswith(('.zip', '.exe')), tool.name
        assert set(re.findall(r'\{([^}]*)\}', tool.asset)) <= {'version', 'version_num'}, tool.name


@pytest.mark.parametrize(
    ('name', 'tag', 'asset'),
    [
        ('ripgrep', 'v14.1.1', 'ripgrep-v14.1.1-x86_64-pc-windows-msvc.zip'),
        ('fzf', 'v0.65.0', 'fzf-0.65.0-windows_amd64.zip'),
        ('fzf', 'fzf-0.65.0', 'fzf-0.65.0-windows_amd64.zip'),
        ('fzf', 'nightly', 'fzf-nightly-windows_amd64.zip'),
    ],
)
def test_an_asset_is_named_by_the_tag_or_by_the_tag_from_its_first_digit(
    tools: dict[str, catalog.WingetPackage], name: str, tag: str, asset: str
) -> None:
    """jq tags `jq-1.7.1`, which stripping a `v` leaves whole. A tag with no digit names an
    asset that the download then says it could not find."""
    assert winget.stage(tools[name], tag) == asset


def client(fake_bin: Path, record: Path, spelling: str, leaves: str) -> None:
    """A winget that puts ripgrep's exe at `leaves` in its version-stamped package, and exits 1.

    winget exits non-zero for "already at latest version", so its status decides nothing.
    """
    does = f"""
        import pathlib
        packages = pathlib.Path(os.environ['HOME'], {winget.PACKAGES!r})
        for package, body in (('sharkdp.fd_v9', 'ANOTHER TOOL'), ('BurntSushi.ripgrep_v14', 'WINGET')):
            left = packages / package / ({leaves!r} if body == 'WINGET' else 'rg.exe')
            left.parent.mkdir(parents=True, exist_ok=True)
            left.write_text(body)
    """
    install_spy(fake_bin, record, name=spelling, code=1, does=does)


@pytest.mark.parametrize(
    ('spelling', 'leaves', 'bundled', 'offline', 'source'),
    [
        pytest.param('winget', 'rg.exe', True, False, 'WINGET', id='winget'),
        pytest.param('winget.exe', 'inner-14/rg.exe', False, False, 'WINGET', id='nested-a-level-down'),
        pytest.param('winget', 'README', True, False, 'BUNDLE', id='winget-left-no-exe'),
        pytest.param('', '', True, False, 'BUNDLE', id='no-winget'),
        pytest.param('winget', 'rg.exe', True, True, 'BUNDLE', id='offline'),
    ],
)
def test_the_exe_comes_from_winget_and_from_the_bundle_wherever_winget_left_none(
    home: Path,
    fake_bin: Path,
    staged: Path,
    tools: dict[str, catalog.WingetPackage],
    tmp_path: Path,
    spelling: str,
    leaves: str,
    bundled: bool,
    offline: bool,
    source: str,
) -> None:
    """Reaching a network is not reaching the Store. Without the fallback every row stays
    uninstalled while a current bundle sits staged on disk."""
    asked, into = tmp_path / 'argv', tmp_path / 'into'
    if spelling:
        client(fake_bin, asked, spelling, leaves)
    if bundled:
        (staged / 'rg.exe').write_text('BUNDLE')

    result = winget.install(tools['ripgrep'], into, offline=offline)

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert (into / 'rg.exe').read_text() == source
    accepted = ['--accept-package-agreements', '--accept-source-agreements']
    assert recorded(asked) == ([['install', *accepted, 'BurntSushi.ripgrep']] if spelling and not offline else [])


@pytest.mark.parametrize(
    ('spelling', 'bundled', 'offline', 'kind', 'said'),
    [
        pytest.param('', False, True, Kind.NOT_IN_BUNDLE, 'the offline bundle at', id='offline'),
        pytest.param('', False, False, Kind.NOT_IN_BUNDLE, 'winget is not on PATH, and the offline bundle at', id='no-winget'),
        pytest.param('winget', False, False, Kind.VERIFY_FAILED, 'winget left no rg.exe under', id='winget-left-no-exe'),
        pytest.param('', True, True, Kind.WRITE_FAILED, 'could not install rg.exe', id='unwritable'),
    ],
)
def test_an_exe_neither_source_could_place_is_a_failure_naming_each_one_tried(
    home: Path,
    fake_bin: Path,
    staged: Path,
    tools: dict[str, catalog.WingetPackage],
    tmp_path: Path,
    spelling: str,
    bundled: bool,
    offline: bool,
    kind: Kind,
    said: str,
) -> None:
    """Never a refusal, which says the machine is working as designed. The bundler stages this
    category, so a bundle without it is a broken bundle."""
    into = tmp_path / 'into'
    if spelling:
        client(fake_bin, tmp_path / 'argv', spelling, 'README')
    if bundled:
        (staged / 'rg.exe').write_text('BUNDLE')
        into.write_text('a file where the directory goes')

    result = winget.install(tools['ripgrep'], into, offline=offline)

    assert (result.ok, result.kind, result.refused) == (False, kind, False)
    assert result.detail.startswith(said)
    assert bundled or result.detail.endswith('carries no rg.exe')
