"""Which shared libraries the dynamic loader finds on this box, read from its cache.

One reader, so each install that asks whether a library is present gets the same answer.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from dotfiles import processes
from dotfiles.coordinates import Arch
from dotfiles.coordinates import Target
from dotfiles.processes import Output

CPU_TAGS = {Arch.X86_64: 'x86-64', Arch.ARM64: 'AArch64'}
"""How `ldconfig -p` names each CPU, so a 32-bit library on a multilib box never answers for a 64-bit one."""


def libraries(target: Target) -> dict[str, Path]:
    """Each library in the loader's cache for this CPU, by soname, as `ldconfig -p` lists it.

    Debian keeps ldconfig in /usr/sbin, which a user's PATH need not name.
    """
    ldconfig = shutil.which('ldconfig', path=os.pathsep.join((os.environ.get('PATH', ''), '/usr/sbin', '/sbin')))
    if not ldconfig:
        return {}
    listed = processes.run([ldconfig, '-p'], output=Output.QUIET)
    found: dict[str, Path] = {}
    for line in listed.stdout.splitlines():
        name, _, rest = line.strip().partition(' (')
        flags, _, path = rest.partition(') => ')
        if path and CPU_TAGS[target.arch] in (flag.strip() for flag in flags.split(',')):
            found.setdefault(name, Path(path))
    return found
