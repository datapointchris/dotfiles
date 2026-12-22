"""A declared pin is what installs, instead of whatever upstream calls latest.

The capability exists so a machine can hold a known-good release while upstream is broken, and
so an older distro can run an older build than the rest of the fleet. Vocabulary and the
reasoning: docs/architecture/package-management.md.

Marked e2e because it asks the repo which tags it published. The constraint is deliberately a
bare version rather than a tag: the same release is spelled v0.56.0 by lazygit and cli/v0.9.0
by the personal CLIs, and only the publisher knows which.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dotfiles import catalog
from dotfiles.providers import ghrelease


def declared(tmp_path: Path, **fields: str) -> catalog.GithubRelease:
    """One release entry, through the real loader so the pin is validated as one."""
    packages = tmp_path / 'packages.yml'
    packages.write_text(yaml.safe_dump({'github_releases': [{'name': 'lazygit', 'repo': 'jesseduffield/lazygit', **fields}]}))
    entry = catalog.load(packages).find('github_releases', 'lazygit')
    assert isinstance(entry, catalog.GithubRelease)
    return entry


@pytest.mark.e2e
def test_a_pin_resolves_to_the_tag_the_repo_publishes_for_it_and_never_to_latest(tmp_path: Path) -> None:
    """A pin that no release matches resolves to nothing, because falling through to latest is
    what a pin exists to prevent. It narrows one entry, so an unpinned one still takes latest."""
    unpublished = declared(tmp_path, version='9999.0.0')

    assert ghrelease.resolve_tag(declared(tmp_path, version='0.56.0')) == 'v0.56.0'
    assert ghrelease.resolve_tag(declared(tmp_path)) not in (None, 'v0.56.0')
    assert ghrelease.resolve_tag(unpublished) is None
    assert 'publishes no release for' in ghrelease.unresolved(unpublished, offline=False)
