"""Reading a crate's newest installable version off crates.io's sparse index."""

from __future__ import annotations

import json

import pytest
from fake_upstreams import FakeUpstreams

from dotfiles import crates_io
from dotfiles import github_release


@pytest.mark.parametrize(
    ('crate', 'path'),
    [('a', '1/a'), ('fd', '2/fd'), ('bat', '3/b/bat'), ('broot', 'br/oo/broot'), ('Fd-Find', 'fd/-f/fd-find')],
    ids=['one-letter', 'two-letters', 'three-letters', 'longer', 'mixed-case'],
)
def test_a_crate_is_asked_at_the_path_cargo_would_ask(crate: str, path: str) -> None:
    """A wrong path is a 404, which reads as an index that could not be reached on every run."""
    assert crates_io.index_url(crate) == f'https://index.crates.io/{path}'


@pytest.mark.parametrize(
    ('published', 'yanked', 'newest'),
    [
        # A patch backported to an older minor is published last and is not the newest.
        pytest.param(('1.60.0', '1.60.2', '1.59.3'), (), '1.60.2', id='backport-published-last'),
        # A `+` suffix is build metadata, so a hyphen inside it is not a pre-release.
        pytest.param(('1.60.2', '1.61.0+build-7'), (), '1.61.0+build-7', id='build-metadata'),
        # A bare `cargo binstall` matches `*`, which no pre-release satisfies.
        pytest.param(('1.61.0', '2.0.0-rc.1'), ('1.61.0',), None, id='nothing-installable'),
    ],
)
def test_the_newest_version_is_the_highest_one_a_bare_binstall_reaches(
    published: tuple[str, ...], yanked: tuple[str, ...], newest: str | None
) -> None:
    rows = [json.dumps({'name': 'broot', 'vers': version, 'yanked': version in yanked}) for version in published]

    assert crates_io.newest_in('\n'.join([*rows, '{not json']).encode()) == newest


def test_an_index_read_again_is_unchanged_until_it_cannot_be_reached(upstreams: FakeUpstreams) -> None:
    """Only an unchanged answer may restamp the cached entry, so a failure must not look like one."""
    upstreams.publish_crate('broot', '1.60.2')

    first = crates_io.newest_version('broot')
    again = crates_io.newest_version('broot', first.etag)
    upstreams.down.add('index.crates.io')
    unreachable = crates_io.newest_version('broot', first.etag)

    assert first.version == '1.60.2'
    assert again == github_release.Newest(etag=first.etag, unchanged=True)
    assert (unreachable.version, unreachable.unchanged) == (None, False)
    assert unreachable.failure
