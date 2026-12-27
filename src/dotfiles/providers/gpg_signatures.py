"""Checking a download's detached GPG signature against pinned keys.

Its own module because both the custom installers and the toolchains verify this way, and
`custom` imports `toolchain`. One copy keeps the fail-closed rules from coming apart.
"""

from __future__ import annotations

import itertools
import shutil
from pathlib import Path

from dotfiles import downloads
from dotfiles import processes
from dotfiles.processes import Output

KEYS_DIR = Path(__file__).with_name('signing_keys')
"""Each vendor key that dotfiles ships, because the vendor serves it from no URL or from the archive's own host."""


def verify(tool: str, archive: Path, signature_url: str, keys: Path | str, pinned: tuple[str, ...], staging: Path) -> str:
    """'' when the archive's detached signature checks out, else why it does not.

    `keys` is a key file dotfiles ships, or the URL of one the vendor serves. A
    served one comes from the same bucket as the archive, so only the pinned keys
    stay in the scratch keyring. `gpg --verify` accepts a signature from any key it
    holds, and this leaves it holding no key an attacker could have added beside them.

    Fails closed on a bad signature, an unpinned key, or a signature or key file
    that does not arrive, because the host that just served the archive could as
    easily withhold its signature. A missing gpg refuses too: `gnupg` is a core
    package, so a machine without it is broken rather than one that may skip the check.
    """
    if not shutil.which('gpg'):
        return f'gpg is not installed, so the {tool} signature cannot be checked; install gnupg and apply again'

    signature = staging / f'{archive.name}.sig'
    arrived = downloads.fetch(signature_url, signature)
    if not arrived:
        return f'could not download the {tool} signature {signature_url}: {arrived.reason}'
    if isinstance(keys, str):
        served = staging / 'KEYS'
        arrived = downloads.fetch(keys, served)
        if not arrived:
            return f'could not download the {tool} signing keys {keys}: {arrived.reason}'
        keys = served

    home = staging / 'gnupg'
    home.mkdir(mode=0o700)
    environment = {'GNUPGHOME': str(home)}
    processes.run(['gpg', '--quiet', '--import', str(keys)], env=environment, output=Output.QUIET)

    listed = processes.run(['gpg', '--list-keys', '--with-colons'], env=environment, output=Output.QUIET)
    imported = primary_fingerprints(listed.stdout)
    if not imported & set(pinned):
        return f'the {tool} signing key is not one of the pinned fingerprints'

    unpinned = sorted(imported - set(pinned))
    if unpinned and not processes.run(['gpg', '--batch', '--yes', '--delete-keys', *unpinned], env=environment, output=Output.QUIET).ok:
        return f'the {tool} signing keys include an unpinned one that could not be removed'

    verified = processes.run(['gpg', '--verify', str(signature), str(archive)], env=environment, output=Output.QUIET)
    return '' if verified.ok else f'the {tool} GPG signature did not verify against a pinned key'


def primary_fingerprints(listing: str) -> set[str]:
    """Each key's own fingerprint in `--with-colons` output: the `fpr:` after a `pub:`, never one after a `sub:`."""
    return {
        after.split(':')[9]
        for before, after in itertools.pairwise(listing.splitlines())
        if before.startswith('pub:') and after.startswith('fpr:')
    }
