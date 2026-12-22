"""Finding a bundle archive and unpacking it, on a real filesystem.

Nothing here is stubbed, because every question this module answers is a
filesystem question: which archive a run may install from, whether staging a
second one over the first destroys what the first carried, and what a staged
bundle says about itself.

The layout under test is the bundler's: one member named `installers`, holding
the manifest every provider reads. `test_bundle_build.py` owns the other half,
that what `bundle create` writes has that shape. `tests/matrix` drives `bundle
stage`, which covers where archives are searched for and what is not a bundle.
"""

from __future__ import annotations

import json
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest
from resolved_profiles import desk

from dotfiles import catalog
from dotfiles import offline_bundle
from dotfiles import providers
from dotfiles import reconcile
from dotfiles import resolve
from dotfiles.providers import bundle
from dotfiles.providers import ghrelease
from dotfiles.vocabulary import ExitCode

OLDER = 'dotfiles-offline-v20260101T010000Z-box-linux-x86_64'
NEWER = 'dotfiles-offline-v20260810T010000Z-box-linux-x86_64'
HAND_NAMED = 'dotfiles-offline-v20260810T010000Z-handmade'
"""A name this tool did not write, so no machine can be read off it."""
A_PEER_S = 'dotfiles-offline-v20260909T010000Z-other-box-linux-x86_64'
"""Newest of all. `bundle create` for another box writes it into the cache this box searches."""

ONE_ROW = 'binary|fd|10.2.0|fd\n'


def contents(directory: Path, *, uv: str = 'uv', rows: str = ONE_ROW, document: str = '') -> Path:
    """What one bundle holds once it is unpacked."""
    (directory / 'bin').mkdir(parents=True)
    (directory / 'bin' / 'uv').write_text(uv)
    (directory / bundle.MANIFEST).write_text(rows)
    if document:
        (directory / bundle.DOCUMENT).write_text(document)
    return directory


def archive(at: Path, name: str, *, uv: str = 'uv', rows: str = ONE_ROW, document: str = '') -> Path:
    """A bundle tarball, laid out the way `bundle create` lays one out."""
    unpacked = contents(at / f'{name}-contents' / 'installers', uv=uv, rows=rows, document=document)
    tarball = at / f'{name}.tar.gz'
    with tarfile.open(tarball, 'w:gz') as packed:
        packed.add(unpacked, arcname='installers')
    return tarball


@pytest.fixture
def staging(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory staged bundles land in, deliberately not named `installers`.

    `$DOTFILES_BUNDLE` may point anywhere, and extracting the archive's `installers`
    member in place would only ever land on a directory of that name.

    The working directory is `tmp_path`, because an archive there is one a run finds.
    """
    monkeypatch.chdir(tmp_path)
    destination = tmp_path / 'elsewhere' / 'staging'
    monkeypatch.setenv('DOTFILES_BUNDLE', str(destination))
    return destination


PLANNED_FOR_BOX_A = json.dumps(
    bundle.Description(machine='laptop', completeness=bundle.Completeness.SPARSE, built_from='a-status.json', built_for='box-a').as_dict()
)
"""A sparse bundle's document. Two boxes can both be `laptop`, so the machine alone does not say whose report it was planned against."""


@pytest.mark.parametrize(('machine', 'box'), [('laptop', 'box-a'), ('', '')], ids=['the box it was built for', 'a box with no name yet'])
def test_a_bundle_stages_on_its_own_box_and_on_one_part_way_through_a_rebuild(
    tmp_path: Path, staging: Path, machine: str, box: str
) -> None:
    """Staged twice, because an interrupted run repeats it. The second replaces the first rather than landing inside it."""
    tarball = archive(tmp_path, NEWER, document=PLANNED_FOR_BOX_A)

    offline_bundle.stage(tarball, machine, box)
    landed = offline_bundle.stage(tarball, machine, box)

    assert landed == staging / NEWER
    assert {path.name for path in landed.iterdir()} == {'bin', bundle.MANIFEST, bundle.DOCUMENT}


@pytest.mark.parametrize(
    ('machine', 'box', 'named'),
    [('desk', 'box-a', ('laptop', 'desk')), ('laptop', 'box-b', ('box-a', 'box-b'))],
    ids=['another machine', 'its twin'],
)
def test_a_bundle_built_for_another_box_is_refused_naming_both_and_leaves_nothing_staged(
    tmp_path: Path, staging: Path, machine: str, box: str, named: tuple[str, str]
) -> None:
    tarball = archive(tmp_path, NEWER, document=PLANNED_FOR_BOX_A)

    with pytest.raises(offline_bundle.StagingError) as refused:
        offline_bundle.stage(tarball, machine, box)

    assert all(name in str(refused.value) for name in named)
    assert list(staging.iterdir()) == []


def test_a_box_with_no_profile_yet_has_an_empty_name_rather_than_a_refusal(home: Path) -> None:
    """The name `stage` compares with. A box part way through a rebuild most needs to unpack a bundle."""
    assert offline_bundle.target() == ''


@pytest.mark.parametrize(
    ('staged', 'found', 'machine', 'answers', 'depth'),
    [
        ([OLDER], [NEWER, A_PEER_S], 'box', NEWER, 2),
        ([], [HAND_NAMED], 'box', HAND_NAMED, 1),
        ([NEWER], [OLDER], 'box', NEWER, 1),
        ([OLDER], [A_PEER_S], '', OLDER, 1),
    ],
    ids=[
        'a newer archive stacks, past a peer s newer still',
        'an archive someone named by hand',
        'an archive older than the stack stays packed',
        'a box with no name keeps the stack it has',
    ],
)
def test_an_apply_installs_from_the_newest_bundle_that_can_be_this_machine_s(
    tmp_path: Path, staging: Path, staged: list[str], found: list[str], machine: str, answers: str, depth: int
) -> None:
    """Each bundle's `bin/uv` holds that bundle's own name, so what a provider reads says which one answered."""
    for name in staged:
        contents(staging / name, uv=name)
    for name in found:
        archive(tmp_path, name, uv=name)

    assert reconcile.stage_bundle(machine, '') is None
    assert providers.bundle_file('bin/uv').read_text() == answers
    assert len(providers.staged_bundles()) == depth


def a_peer_s_bundle_in_the_stack(staging: Path, _here: Path) -> None:
    contents(staging / A_PEER_S, document=json.dumps(bundle.Description(machine='other-box').as_dict()))


def an_archive_nothing_can_read(_staging: Path, here: Path) -> None:
    (here / f'{NEWER}.tar.gz').write_text('not a tarball')


def a_staged_directory_with_no_manifest(staging: Path, _here: Path) -> None:
    (contents(staging / OLDER) / bundle.MANIFEST).unlink()


@pytest.mark.parametrize(
    ('arrange', 'named'),
    [
        (a_peer_s_bundle_in_the_stack, ('other-box',)),
        (an_archive_nothing_can_read, (f'{NEWER}.tar.gz',)),
        (a_staged_directory_with_no_manifest, (OLDER, bundle.MANIFEST)),
    ],
    ids=['a peer s bundle in the stack', 'an archive nothing can read', 'a staged directory with no manifest'],
)
def test_an_apply_refuses_a_bundle_it_cannot_install_from_and_names_it(
    tmp_path: Path, staging: Path, capsys: pytest.CaptureFixture[str], arrange: Callable[[Path, Path], None], named: tuple[str, ...]
) -> None:
    """Refused before the walk, which would otherwise report every tool in the plan as its own mystery."""
    arrange(staging, tmp_path)

    assert reconcile.stage_bundle('box', '') is ExitCode.ISSUE

    said = capsys.readouterr().err.replace('\n', '')
    assert all(name in said for name in named)


def test_every_run_says_which_bundle_it_installs_from_and_what_that_holds(
    tmp_path: Path, staging: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bundle is what every currency verdict is decided against, on the run that unpacks it and on each one after.

    The categories are named because `2 file(s)` reads as a full bundle where one of them is a wheel.
    """
    archive(tmp_path, NEWER, rows='wheel|rich|14.0.0|rich.whl\n' + ONE_ROW)
    headlines = []
    for _run in range(2):
        assert reconcile.stage_bundle('box', '') is None
        headlines.append(' '.join(capsys.readouterr().err.split()))

    first, second = headlines
    assert f'unpacked {NEWER}.tar.gz' in first
    assert 'already staged' in second
    for said in headlines:
        assert f'2 file(s) from {NEWER}' in said
        assert 'binary 1, wheel 1' in said


def test_an_archive_newer_than_the_stack_is_named_until_it_is_staged(tmp_path: Path, staging: Path) -> None:
    """A read verb stages nothing, so a bundle downloaded a minute ago answers every version from the old one.

    A box with no name is told nothing, because a peer's archive there looks like its own.
    """
    contents(staging / OLDER)
    newer = archive(tmp_path, NEWER)

    assert reconcile.unstaged_newer(offline_bundle.describe(), 'box') == newer
    assert reconcile.unstaged_newer(offline_bundle.describe(), '') is None

    offline_bundle.stage(newer, 'box', '')
    assert reconcile.unstaged_newer(offline_bundle.describe(), 'box') is None


def test_a_staged_bundle_reads_back_everything_its_document_says(staging: Path) -> None:
    """`manifest.txt` carries rows and `bundle.json` carries the bundle, so neither is parsed for the other's facts."""
    written = bundle.Description(
        created='2026-08-13T00:51:54Z',
        machine='laptop',
        platform='linux/x86_64',
        completeness=bundle.Completeness.SPARSE,
        built_from='a-status.json',
        built_for='box-a',
        current={'binary/bat': 'v0.26.0'},
        requested=('ripgrep',),
        left_out=('packages/fd',),
        request='a-request',
        unstaged={'zk': 'no asset for this platform'},
    )
    contents(staging / NEWER, rows='# Dotfiles Offline Bundle\n' + ONE_ROW, document=json.dumps(written.as_dict()))

    described = offline_bundle.describe()

    assert described.description == written
    assert [row.name for row in described.carried] == ['fd'], 'the comment line is not a row'


@pytest.mark.parametrize('document', ['{not json', '{"completeness": "partial-ish"}'], ids=['unreadable', 'a word this version lacks'])
def test_a_document_that_does_not_say_sparse_reads_as_full(staging: Path, document: str) -> None:
    """`FULL` makes an absent entry a reported gap, and `SPARSE` passes it silently."""
    contents(staging / NEWER, document=document)

    assert offline_bundle.describe().description.completeness is bundle.Completeness.FULL


def test_coverage_counts_what_a_bundle_could_carry_and_matches_a_tool_by_either_of_its_names(staging: Path) -> None:
    """`ripgrep` installs `rg` and `git-delta` installs `delta`, and a row may carry either name.

    No bundle carries a system package, so `bash` in the gaps would be a gap nobody can act on.
    """
    contents(staging / NEWER, rows='cargo|ripgrep|15.2.0|rg.tar.gz\nbinary|delta|0.23.0|delta.tar.gz\n')

    found = offline_bundle.coverage(offline_bundle.describe(), resolve.resolve(catalog.load(), desk('wsl')))

    assert found.covered == ('git-delta', 'ripgrep')
    assert found.uncovered
    assert 'bash' not in found.uncovered
    assert found.outside > 0, 'the items a bundle never carries are counted, not dropped'


def test_a_release_reads_its_own_newest_row_past_an_older_bundle_that_carried_it_as_a_crate(staging: Path) -> None:
    """One tool can be a `cargo` row in one bundle and a `binary` row in the next, and each kind asks for its own."""
    contents(staging / OLDER, rows='cargo|git-delta|0.20.1|git-delta.tgz\nbinary|git-delta|0.19.0|delta.tar.gz\n')
    contents(staging / NEWER, rows='binary|git-delta|0.23.0|delta.tar.gz\n')

    assert ghrelease.bundle_version('git-delta', ('binary',)) == '0.23.0'
    assert ghrelease.bundle_version('git-delta', ('cargo',)) == '0.20.1'
